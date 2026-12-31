/* App-only text preflight + native multipart iframe. Never read/copy file bytes. */
(function () {
  "use strict";
  var PORTALS = ["hospital_mia", "medical_spa", "luque_aestetic", "serviciosmedicos"];
  var ATTEMPT = "__mobile_appointment_attempt", FILES = "__mobile_appointment_files";
  var REVIEW_TIMEOUT = 30000;
  var RESERVED = [ATTEMPT, FILES];

  function successful(control) {
    return Boolean(control.name && !control.disabled && !(control.matches && control.matches(":disabled")));
  }
  function snapshot(form, submitter) {
    var pairs = [], files = [];
    Array.prototype.forEach.call(form.elements, function (control) {
      if (!successful(control) || RESERVED.indexOf(control.name) !== -1) return;
      var type = String(control.type || "").toLowerCase();
      if (type === "file") {
        Array.prototype.forEach.call(control.files || [], function (file) {
          if (!Number.isSafeInteger(file.size) || file.size < 0) throw Error("invalid-file-metadata");
          files.push({ field: control.name, name: String(file.name || ""), size: file.size, type: String(file.type || ""), lastModified: Number(file.lastModified || 0) });
        });
      } else if (["button", "submit", "reset", "image"].indexOf(type) !== -1) {
        if (control === submitter && type === "submit") pairs.push([control.name, String(control.value || "")]);
      } else if (["checkbox", "radio"].indexOf(type) !== -1 && !control.checked) {
        return;
      } else if (control.tagName === "SELECT") {
        Array.prototype.forEach.call(control.options, function (option) {
          if (option.selected && !option.disabled && !(option.parentElement && option.parentElement.tagName === "OPTGROUP" && option.parentElement.disabled)) pairs.push([control.name, option.value]);
        });
      } else {
        pairs.push([control.name, String(control.value || "")]);
      }
    });
    return { pairs: pairs, files: files, fingerprint: JSON.stringify([pairs, files, String(form.action || ""), String(form.method || ""), String(form.enctype || "")]) };
  }
  function plainObject(value) { return Boolean(value && Object.getPrototypeOf(value) === Object.prototype); }
  function errorMap(value) {
    if (!plainObject(value)) return false;
    return Object.keys(value).every(function (key) {
      return Array.isArray(value[key]) && value[key].length > 0 && value[key].every(function (message) { return typeof message === "string" && message.length > 0; });
    });
  }
  function labelsMap(value) {
    return plainObject(value) && Object.keys(value).every(function (key) { return typeof value[key] === "string"; });
  }
  function dayWarning(value) {
    return value === null || (plainObject(value) && typeof value.token === "string" && value.token.length > 0 && Array.isArray(value.citas) && value.citas.every(function (item) { return typeof item === "string"; }));
  }
  function reviewResponse(value) {
    return plainObject(value) && value.version === 1 && typeof value.valid === "boolean" && errorMap(value.errors) && labelsMap(value.labels) && dayWarning(value.aviso)
      && (value.valid ? Object.keys(value.errors).length === 0 : Object.keys(value.errors).length > 0);
  }
  function saveResponse(value, attempt) {
    if (!plainObject(value) || value.version !== 1 || value.attempt !== attempt || !/^[a-f0-9]{32}$/.test(attempt)) return false;
    if (value.status === "saved") return typeof value.redirect === "string";
    return value.status === "invalid" && errorMap(value.errors) && Object.keys(value.errors).length > 0 && labelsMap(value.labels) && dayWarning(value.aviso);
  }
  function safeRedirect(value, action, location) {
    if (typeof value !== "string" || value.charAt(0) !== "/" || value.indexOf("//") === 0 || /[\\\x00-\x20]/.test(value)) return null;
    try {
      var target = new URL(value, location.href), source = new URL(action, location.href);
      // Only the same app entry point (including query/hash) is a save receipt.
      return target.origin === location.origin && target.pathname === source.pathname && /\/app\/$/.test(target.pathname) ? target.href : null;
    } catch (_) { return null; }
  }
  function nonce() {
    var bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (byte) { return byte.toString(16).padStart(2, "0"); }).join("");
  }
  function install(marker) {
    if (marker.getAttribute("data-mobile-appointment-validation") !== "1" || PORTALS.indexOf(marker.getAttribute("data-mobile-appointment-portal")) === -1 || marker.__appointmentValidation) return;
    var form = marker.closest("form");
    if (!form) return;
    var banner = marker.querySelector("[data-mobile-appointment-status]"), errors = marker.querySelector("[data-mobile-appointment-errors]"), unknown = marker.querySelector("[data-mobile-appointment-unknown]");
    var dialog = marker.querySelector("[data-mobile-appointment-day-dialog]"), retry = marker.querySelector("[data-mobile-appointment-retry]");
    var token = form.elements.namedItem("confirmar_citas_dia"), attemptInput = form.elements.namedItem(ATTEMPT);
    marker.__appointmentValidation = true;
    marker.hidden = false;
    var portal = marker.getAttribute("data-mobile-appointment-portal");
    function allowedAction() {
      try {
        var action = new URL(form.action, window.location.href);
        return action.origin === window.location.origin && action.pathname === "/" + portal + "/dashboard/citas/app/" && form.method.toLowerCase() === "post" && form.enctype.toLowerCase() === "multipart/form-data";
      } catch (_) { return false; }
    }
    function blockUnsupported() {
      if (!banner) { banner = document.createElement("p"); banner.setAttribute("role", "alert"); marker.appendChild(banner); }
      banner.textContent = "No se puede preparar un guardado seguro en este navegador. Actualice la app o el navegador antes de guardar. Sus datos y archivos siguen seleccionados.";
      banner.hidden = false;
      form.addEventListener("submit", function (event) { event.preventDefault(); event.stopImmediatePropagation(); }, true);
    }
    if (!banner || !errors || !unknown || !dialog || !retry || !token || !attemptInput || !window.fetch || !window.FormData || !form.requestSubmit || !window.crypto || !window.crypto.getRandomValues || !allowedAction()) return blockUnsupported();
    var state = { phase: "idle", generation: 0, submitter: null, approval: null, frame: null, attempt: "", buttons: [], target: null, submitting: undefined, rendered: [] };
    function status(message) { banner.textContent = message; banner.hidden = !message; }
    function signalFailure() { form.dispatchEvent(new CustomEvent("clinical:submit-failed", { bubbles: true, detail: { source: "mobile-appointment-validation" } })); }
    function clearErrors() {
      errors.hidden = true;
      errors.querySelector("ul").replaceChildren();
      state.rendered.forEach(function (item) {
        item.node.remove();
        item.controls.forEach(function (control) {
          if (control.getAttribute("aria-describedby") === item.describedBy) {
            if (item.oldDescription === null) control.removeAttribute("aria-describedby"); else control.setAttribute("aria-describedby", item.oldDescription);
          }
          if (control.getAttribute("aria-invalid") === "true") {
            if (item.oldInvalid === null) control.removeAttribute("aria-invalid"); else control.setAttribute("aria-invalid", item.oldInvalid);
          }
        });
      });
      state.rendered = [];
    }
    function fieldWrapper(name) {
      if (name === "hora_cita" || name === "periodo_cita") name = "fecha_cita";
      if (name === "cirugia_periodo_fin") name = "cirugia_hora_fin";
      return Array.prototype.find.call(form.querySelectorAll("[data-field-name]"), function (node) { return node.getAttribute("data-field-name") === name; });
    }
    function focusField(name) {
      var wrapper = fieldWrapper(name), control;
      if (name === "paciente") control = form.querySelector("#mobilePatientSearch");
      if (!control && wrapper) control = Array.prototype.find.call(wrapper.querySelectorAll("input,select,textarea,button"), function (node) {
        return node.type !== "hidden" && !node.disabled && !node.hidden && node.getClientRects().length > 0;
      });
      var target = control || wrapper || errors;
      if (!control) target.setAttribute("tabindex", "-1");
      target.focus();
      try { target.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (_) { /* Focus still identifies the error. */ }
    }
    function showErrors(result) {
      clearErrors();
      status("");
      Object.keys(result.errors).forEach(function (name, index) {
        var messages = result.errors[name], wrapper = fieldWrapper(name), row = document.createElement("li"), button = document.createElement("button");
        button.type = "button";
        button.textContent = (result.labels[name] || (name === "__all__" ? "Cita" : name)) + ": " + messages.join(" ");
        button.addEventListener("click", function () { focusField(name); });
        row.appendChild(button); errors.querySelector("ul").appendChild(row);
        if (wrapper) {
          var note = document.createElement("div"), controls = [];
          note.className = "errors"; note.id = "mobile-appointment-error-" + state.generation + "-" + index;
          note.textContent = messages.join(" ");
          wrapper.appendChild(note);
          Array.prototype.forEach.call(wrapper.querySelectorAll("input,select,textarea"), function (control) {
            var oldDescription = control.getAttribute("aria-describedby"), oldInvalid = control.getAttribute("aria-invalid");
            var describedBy = (oldDescription ? oldDescription + " " : "") + note.id;
            control.setAttribute("aria-describedby", describedBy); control.setAttribute("aria-invalid", "true");
            controls.push({ control: control, oldDescription: oldDescription, oldInvalid: oldInvalid, describedBy: describedBy });
          });
          // One saved entry per control avoids overwriting pre-existing accessibility hints.
          controls.forEach(function (entry) { state.rendered.push({ node: note, controls: [entry.control], oldDescription: entry.oldDescription, oldInvalid: entry.oldInvalid, describedBy: entry.describedBy }); });
          if (!controls.length) state.rendered.push({ node: note, controls: [] });
        }
      });
      errors.hidden = false;
      focusField(Object.keys(result.errors)[0]);
    }
    function failReview(message) {
      state.phase = "idle"; state.approval = null;
      status(message + " Sus datos y archivos siguen seleccionados. No se ha enviado la cita.");
      banner.setAttribute("tabindex", "-1"); banner.focus();
      signalFailure();
    }
    function restoreTransport() {
      if (state.target === null) form.removeAttribute("target"); else form.setAttribute("target", state.target);
      attemptInput.value = "";
      if (state.submitting === undefined) delete form.dataset.submitting; else form.dataset.submitting = state.submitting;
      state.buttons.forEach(function (item) {
        item.button.disabled = item.disabled;
        item.button.textContent = item.text;
        if (item.originalLabel === undefined) delete item.button.dataset.originalLabel; else item.button.dataset.originalLabel = item.originalLabel;
      });
      state.buttons = [];
      signalFailure();
    }
    function stopFrame() {
      var old = state.frame; state.frame = null;
      if (old) { old.remove(); }
    }
    function unknownOutcome() {
      if (state.phase !== "sending") return;
      state.phase = "unknown";
      status(""); unknown.hidden = false;
      unknown.setAttribute("tabindex", "-1"); unknown.focus();
      // Do not unlock the original submit guards until the user has checked the agenda.
    }
    function frameLoaded(frame) {
      if (frame !== state.frame || state.phase !== "sending") return;
      var payload;
      try {
        if (!frame.contentWindow || frame.contentWindow.location.href === "about:blank") return;
        var body = frame.contentDocument && frame.contentDocument.body;
        if (!body || body.textContent.length > 1024 * 1024) return unknownOutcome();
        payload = JSON.parse(body.textContent);
      } catch (_) { return unknownOutcome(); }
      if (!saveResponse(payload, state.attempt)) return unknownOutcome();
      if (payload.status === "saved") {
        var redirect = safeRedirect(payload.redirect, form.action, window.location);
        if (!redirect) return unknownOutcome();
        state.phase = "saved";
        status("Cita guardada. Abriendo la agenda…");
        window.location.assign(redirect);
        return;
      }
      state.phase = "idle"; state.approval = null;
      restoreTransport(); stopFrame();
      token.value = "";
      showErrors(payload);
    }
    function beginNative(event) {
      state.target = form.getAttribute("target");
      state.submitting = form.dataset.submitting;
      state.buttons = Array.prototype.map.call(form.querySelectorAll('button[type="submit"],input[type="submit"]'), function (button) {
        return { button: button, disabled: button.disabled, text: button.textContent, originalLabel: button.dataset.originalLabel };
      });
      state.attempt = nonce(); attemptInput.value = state.attempt;
      var frame = document.createElement("iframe");
      frame.hidden = true; frame.name = "mobile-appointment-" + state.attempt;
      frame.title = "Respuesta del guardado de la cita"; frame.setAttribute("aria-hidden", "true");
      frame.addEventListener("load", function () { frameLoaded(frame); });
      frame.addEventListener("error", unknownOutcome);
      state.frame = frame; state.phase = "sending"; state.approval = null;
      document.body.appendChild(frame);
      form.setAttribute("target", frame.name);
      status("Guardando la cita y sus archivos. No cierre esta pantalla ni repita el envío.");
      setTimeout(function () {
        if (state.phase === "sending" && state.frame === frame && event.defaultPrevented) {
          state.phase = "idle";
          restoreTransport(); stopFrame(); status("");
        }
      }, 0);
    }
    async function review(submitter) {
      var original, data, generation = ++state.generation;
      try {
        if (!allowedAction()) return failReview("La dirección del formulario cambió. Vuelva a abrir la agenda de esta empresa.");
        data = new FormData();
        original = snapshot(form, submitter);
        original.pairs.forEach(function (pair) { data.append(pair[0], pair[1]); });
        data.append(FILES, JSON.stringify(original.files));
      } catch (_) { return failReview("No se pudo revisar la selección de archivos."); }
      state.phase = "reviewing"; state.submitter = submitter; clearErrors();
      status("Revisando los datos antes de enviar los archivos…");
      var controller = window.AbortController ? new AbortController() : null, timeout;
      try {
        var timeoutPromise = new Promise(function (_resolve, reject) {
          timeout = setTimeout(function () { if (controller) controller.abort(); reject(Error("review-timeout")); }, REVIEW_TIMEOUT);
        });
        var response = await Promise.race([window.fetch(form.action, {
          method: "POST", body: data, credentials: "same-origin", mode: "same-origin", cache: "no-store", redirect: "error",
          headers: { "X-Validar-Cita-App": "1", "Accept": "application/json" }, ...(controller ? { signal: controller.signal } : {})
        }), timeoutPromise]);
        if (!response.ok || response.redirected || !/application\/json/i.test(response.headers.get("Content-Type") || "")) throw Error("review-http");
        var result = await Promise.race([response.json(), timeoutPromise]);
        if (!reviewResponse(result)) throw Error("review-protocol");
        if (generation !== state.generation || !form.isConnected) return;
        if (snapshot(form, submitter).fingerprint !== original.fingerprint) return failReview("Los datos cambiaron durante la revisión. Revise los cambios y vuelva a guardar.");
        if (!result.valid) {
          state.phase = "idle"; token.value = ""; signalFailure(); showErrors(result); return;
        }
        if (result.aviso) {
          state.phase = "warning"; status("");
          var list = dialog.querySelector("ul"); list.replaceChildren();
          result.aviso.citas.forEach(function (text) { var item = document.createElement("li"); item.textContent = text; list.appendChild(item); });
          state.warning = { token: result.aviso.token, fingerprint: original.fingerprint };
          if (!dialog.showModal) return failReview("Este navegador no puede mostrar la confirmación de citas. Actualice el navegador antes de guardar.");
          dialog.showModal(); dialog.querySelector("[data-mobile-appointment-review]").focus(); return;
        }
        state.phase = "approved"; state.approval = original.fingerprint;
        form.requestSubmit(submitter && submitter.form === form && !submitter.disabled ? submitter : undefined);
        // requestSubmit can fail native validity without dispatching submit.
        if (state.phase === "approved") { state.phase = "idle"; state.approval = null; status(""); signalFailure(); }
      } catch (_) {
        if (generation === state.generation && form.isConnected) failReview("No se pudo validar la cita con el servidor. Revise la conexión o la sesión y vuelva a intentar.");
      } finally { clearTimeout(timeout); }
    }
    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return;
      var current;
      try { current = snapshot(form, event.submitter || state.submitter); } catch (_) { current = null; }
      if (state.phase === "approved" && current && state.approval === current.fingerprint && allowedAction()) {
        try { return beginNative(event); }
        catch (_) {
          event.preventDefault(); event.stopImmediatePropagation();
          state.phase = "idle"; state.approval = null;
          stopFrame(); restoreTransport();
          return failReview("No se pudo preparar un envío seguro.");
        }
      }
      event.preventDefault(); event.stopImmediatePropagation();
      if (["reviewing", "warning", "sending", "unknown", "saved"].indexOf(state.phase) !== -1) return;
      if (!allowedAction()) return failReview("La dirección del formulario cambió. Vuelva a abrir la agenda de esta empresa.");
      if (!form.reportValidity()) return;
      token.value = "";
      review(event.submitter || null);
    }, true);
    dialog.querySelector("[data-mobile-appointment-review]").addEventListener("click", function () { dialog.close(); });
    dialog.querySelector("[data-mobile-appointment-confirm]").addEventListener("click", function () {
      if (state.phase !== "warning") return;
      var warning = state.warning;
      state.phase = "idle"; dialog.close();
      if (!warning || snapshot(form, state.submitter).fingerprint !== warning.fingerprint) return failReview("Los datos cambiaron. Revise la cita y vuelva a guardar.");
      token.value = warning.token;
      review(state.submitter);
    });
    dialog.addEventListener("close", function () {
      if (!dialog.open && state.phase === "warning") { state.phase = "idle"; token.value = ""; state.warning = null; signalFailure(); }
    });
    retry.addEventListener("click", function () {
      if (state.phase !== "unknown") return;
      var confirmed = false;
      try { confirmed = window.confirm("¿Ya verificó que la cita NO se guardó? El resultado anterior no pudo confirmarse. Repetir el envío sin revisar puede duplicarla."); } catch (_) { return; }
      if (!confirmed) return;
      ++state.generation; state.phase = "idle"; state.approval = null;
      stopFrame(); restoreTransport(); token.value = ""; unknown.hidden = true;
      status("Revise los datos y pulse Guardar sólo si confirmó que la cita no existe. Los archivos siguen seleccionados.");
    });
  }
  var api = { snapshot: snapshot, reviewResponse: reviewResponse, saveResponse: saveResponse, safeRedirect: safeRedirect };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof document === "undefined") return;
  function ready() { document.querySelectorAll("[data-mobile-appointment-validation]").forEach(install); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready); else ready();
})();
