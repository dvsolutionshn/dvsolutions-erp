/* Native multipart submission only: inspect metadata, never read/upload files here. */
(function () {
  "use strict";
  var MAX_BYTES = 500 * 1024 * 1024;
  var MB = 1024 * 1024;
  var states = [];

  function accepted(file) {
    var type = String(file.type || "").toLowerCase(), name = String(file.name || "").toLowerCase();
    // Match the original server-side image/video OR filename criteria exactly.
    return type.indexOf("image/") === 0 || type.indexOf("video/") === 0 || /\.(jpg|jpeg|png|webp|heic|mp4|mov|webm|m4v)$/.test(name);
  }

  function mb(bytes) { return (bytes / MB).toFixed(2).replace(".", ","); }
  function sizeExceeded(bytes) {
    var excess = bytes - MAX_BYTES;
    if (excess < 1024) return excess + (excess === 1 ? " byte" : " bytes");
    if (excess < MB) return Math.ceil(excess / 1024) + " KB";
    return mb(excess) + " MB";
  }
  function collect(form) {
    var count = 0, total = 0, names = [], invalid = false, unsupported = false;
    try {
      Array.prototype.forEach.call(form.elements, function (input) {
        if (input.type !== "file" || !input.name || input.disabled || (input.matches && input.matches(":disabled"))) return;
        Array.prototype.forEach.call(input.files || [], function (file) {
          if (typeof file.size !== "number" || !Number.isSafeInteger(file.size) || file.size < 0 || !Number.isSafeInteger(total + file.size)) {
            invalid = true;
            return;
          }
          count += 1;
          total += file.size;
          if (!accepted(file)) unsupported = true;
          if (names.length < 100) names.push({ name: String(file.name || "Archivo sin nombre"), size: file.size });
        });
      });
    } catch (_) { invalid = true; }
    return { count: count, total: total, names: names, invalid: invalid, unsupported: unsupported, over: total > MAX_BYTES };
  }
  function countExceeded(state, files) {
    return state.maxFiles !== null && files.count > state.maxFiles;
  }
  function errorMessage(files, state) {
    if (files.invalid) return "No se pudo comprobar el tamaño de los archivos. Revise la selección antes de guardar. No se ha enviado la cita.";
    if (countExceeded(state, files)) return "El formulario admite como máximo " + state.maxFiles + " archivos por envío según la configuración actual. Seleccionó " + files.count + ". Revise la selección antes de guardar. La cita no se ha enviado y sus datos siguen en pantalla.";
    if (!files.over && files.unsupported) return "Uno de los archivos no es una foto o video compatible. Revise la selección antes de guardar. No se ha enviado la cita y sus datos siguen en pantalla.";
    return "Los archivos seleccionados superan el límite total de 500 MB por " + sizeExceeded(files.total) + ". Seleccione menos archivos o videos más pequeños y vuelva a guardar. La cita no se ha enviado y sus datos siguen en pantalla.";
  }
  function stateFor(form) {
    return states.find(function (state) { return state.form === form; });
  }
  function render(state, files) {
    state.last = files;
    var invalid = files.invalid || files.over || files.unsupported || countExceeded(state, files);
    state.note.classList.toggle("is-error", invalid);
    if (state.pending) {
      state.progress.removeAttribute("value");
      state.progress.setAttribute("aria-label", "Envío de archivos en curso");
      state.summary.textContent = "Enviando " + files.count + (files.count === 1 ? " archivo" : " archivos") + " (" + mb(files.total) + " MB). Puede tardar; no cierre esta pantalla ni repita el envío.";
    } else {
      state.progress.value = Math.min(files.total, MAX_BYTES);
      state.progress.setAttribute("aria-label", "Peso de los archivos seleccionados; no representa el progreso de subida");
      state.summary.textContent = files.count
        ? files.count + (files.count === 1 ? " archivo seleccionado" : " archivos seleccionados") + " · " + mb(files.total) + " MB de 500 MB permitidos en total."
        : "Puede seleccionar varias fotos y videos. Máximo 500 MB en total por envío.";
    }
    state.list.replaceChildren();
    files.names.forEach(function (file) {
      var item = document.createElement("li");
      item.textContent = file.name + " · " + mb(file.size) + " MB";
      state.list.appendChild(item);
    });
    state.details.hidden = files.count === 0;
    state.more.textContent = files.count > files.names.length ? "Se muestran los primeros 100 nombres de " + files.count + " archivos seleccionados." : "";
    state.more.hidden = files.count <= files.names.length;
    state.warning.textContent = invalid ? errorMessage(files, state) : "";
    state.warning.hidden = !invalid;
  }
  function install() {
    document.querySelectorAll('input[type="file"][data-surgery-upload-max-bytes]').forEach(function (input) {
      if (input.getAttribute("data-surgery-upload-max-bytes") !== String(MAX_BYTES) || !input.form || stateFor(input.form)) return;
      var form = input.form;
      var note = document.createElement("section"), summary = document.createElement("p"), progress = document.createElement("progress");
      var details = document.createElement("details"), label = document.createElement("summary"), list = document.createElement("ul"), more = document.createElement("small"), warning = document.createElement("div");
      note.className = "mobile-surgery-upload-note";
      note.setAttribute("data-mobile-surgery-upload-note", "");
      summary.setAttribute("role", "status"); summary.setAttribute("aria-live", "polite");
      summary.setAttribute("data-mobile-surgery-upload-summary", "");
      progress.max = MAX_BYTES; progress.value = 0;
      label.textContent = "Ver archivos seleccionados";
      details.append(label, list, more); note.append(summary, progress, details);
      input.insertAdjacentElement("afterend", note);
      warning.className = "mobile-surgery-upload-error"; warning.hidden = true; warning.tabIndex = -1;
      warning.setAttribute("role", "alert"); warning.setAttribute("data-mobile-surgery-upload-error", "");
      form.insertBefore(warning, form.firstChild);
      var countAttribute = input.getAttribute("data-surgery-upload-max-files"), maxFiles = null;
      if (typeof countAttribute === "string" && /^(0|[1-9][0-9]*)$/.test(countAttribute) && Number.isSafeInteger(Number(countAttribute))) maxFiles = Number(countAttribute);
      var state = { form: form, input: input, note: note, summary: summary, progress: progress, details: details, list: list, more: more, warning: warning, pending: false, pendingEvent: null, maxFiles: maxFiles };
      states.push(state);
      // Recompute after the original service switch enables/disables inputs.
      form.addEventListener("change", function () { render(state, collect(form)); });
      form.addEventListener("input", function (event) { if (event.target && event.target.type === "file") render(state, collect(form)); });
      form.addEventListener("clinical:submit-failed", function (event) {
        if (event.target !== form) return;
        state.pending = false;
        state.pendingEvent = null;
        render(state, collect(form));
      });
      form.addEventListener("reset", function () { Promise.resolve().then(function () { state.pending = false; state.pendingEvent = null; render(state, collect(form)); }); });
      render(state, collect(form));
    });
  }

  // Window capture runs before document/form submit listeners, including the
  // original submitting lock. An oversized selection never reaches those locks.
  window.addEventListener("submit", function (event) {
    var state = stateFor(event.target);
    if (!state) return;
    if (state.pending) {
      // A review/validator may have canceled the previous native event after
      // window capture. Its deliberate requestSubmit is not a duplicate write.
      if (state.pendingEvent && state.pendingEvent.defaultPrevented) {
        state.pending = false;
        state.pendingEvent = null;
      } else {
        event.preventDefault(); event.stopImmediatePropagation();
        return;
      }
    }
    var files = collect(state.form);
    if (files.invalid || files.over || files.unsupported || countExceeded(state, files)) {
      event.preventDefault(); event.stopImmediatePropagation();
      state.pending = false;
      state.pendingEvent = null;
      render(state, files);
      state.warning.focus();
      try { state.warning.scrollIntoView({ block: "center" }); } catch (_) { /* Focus is sufficient on older engines. */ }
      return;
    }
    if (files.count === 0) {
      render(state, files);
      return;
    }
    state.pending = true;
    state.pendingEvent = event;
    // Native events can run microtasks between listeners, before form-level
    // review cancels them. Check after dispatch, and never let an older review
    // callback unlock a newer, genuine multipart submission.
    setTimeout(function () {
      if (state.pendingEvent !== event) return;
      if (event.defaultPrevented) {
        state.pending = false;
        state.pendingEvent = null;
      }
      render(state, files);
    }, 0);
  }, true);
  window.addEventListener("pageshow", function () {
    states.forEach(function (state) { state.pending = false; state.pendingEvent = null; render(state, collect(state.form)); });
  });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();
