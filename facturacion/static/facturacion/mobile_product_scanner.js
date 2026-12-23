/* Clinic product presentation only. Frames stay in this page; never submit. */
(function () {
  "use strict";
  var form = document.getElementById("mobileProductForm");
  if (!form || form.dataset.productScannerReady === "1") return;
  var openButton = form.querySelector("[data-product-camera-open]");
  var panel = document.querySelector("[data-product-camera-panel]");
  var video = panel && panel.querySelector("[data-product-camera-video]");
  var closeButton = panel && panel.querySelector("[data-product-camera-close]");
  var status = form.querySelector("[data-product-camera-status]");
  var input = form.querySelector('input[name="codigo"]');
  if (!openButton || !panel || !video || !closeButton || !status || !input) return;
  form.dataset.productScannerReady = "1";

  var generation = 0;
  var active = false;
  var stream = null;
  var timer = null;
  var deadline = null;
  var libraryPromise = null;
  var previousFocus = null;
  var background = [];
  var pendingChoice = null;
  var choicePanel = null;
  var canvas = document.createElement("canvas");
  var context = null;
  var formats = ["EAN_13", "EAN_8", "UPC_A", "UPC_E", "CODE_128", "CODE_39", "ITF", "CODABAR"];

  function tell(message) { status.textContent = message; }
  function stopTracks(media) {
    if (!media) return;
    media.getTracks().forEach(function (track) {
      try { track.stop(); } catch (_) { /* Release remaining tracks too. */ }
    });
  }
  function current(ticket) {
    return active && generation === ticket && !document.hidden;
  }
  function clearChoices() {
    var hadChoices = Boolean(pendingChoice);
    pendingChoice = null;
    if (choicePanel) choicePanel.remove();
    choicePanel = null;
    return hadChoices;
  }
  function disableBackground() {
    var node = panel;
    while (node && node.parentElement) {
      Array.prototype.forEach.call(node.parentElement.children, function (sibling) {
        if (sibling === node || /^(SCRIPT|STYLE|LINK)$/.test(sibling.tagName)) return;
        background.push({ node: sibling, inert: sibling.inert, aria: sibling.getAttribute("aria-hidden") });
        if ("inert" in sibling) sibling.inert = true;
        sibling.setAttribute("aria-hidden", "true");
      });
      node = node.parentElement;
      if (node === document.body) break;
    }
  }
  function restoreBackground() {
    background.forEach(function (entry) {
      if ("inert" in entry.node) entry.node.inert = entry.inert;
      if (entry.aria === null) entry.node.removeAttribute("aria-hidden");
      else entry.node.setAttribute("aria-hidden", entry.aria);
    });
    background = [];
  }
  function stop(restoreFocus) {
    generation += 1;
    active = false;
    if (clearChoices()) tell("Lectura cancelada. Revise el código o vuelva a abrir la cámara.");
    if (timer !== null) window.clearTimeout(timer);
    if (deadline !== null) window.clearTimeout(deadline);
    timer = deadline = null;
    var previousStream = stream;
    stopTracks(previousStream);
    stream = null;
    if (video.srcObject && video.srcObject !== previousStream) stopTracks(video.srcObject);
    try { video.pause(); } catch (_) { /* A pending preview may not have started. */ }
    video.srcObject = null;
    panel.hidden = true;
    restoreBackground();
    openButton.disabled = false;
    openButton.setAttribute("aria-expanded", "false");
    if (restoreFocus && !document.hidden && previousFocus && previousFocus.isConnected !== false) {
      previousFocus.focus();
    }
    canvas.width = canvas.height = 0;
  }

  function loadDecoder() {
    if (window.ZXingBrowser && window.ZXingBrowser.BrowserMultiFormatReader) {
      return Promise.resolve(window.ZXingBrowser);
    }
    if (libraryPromise) return libraryPromise;
    libraryPromise = new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      var source;
      try {
        source = new URL(form.dataset.productScannerSrc || "", window.location.href);
        if (source.origin !== window.location.origin || !/\/zxing-browser-0\.2\.1\.min\.js$/.test(source.pathname)) {
          throw new Error("Decoder source must be the local pinned asset.");
        }
      } catch (error) { reject(error); return; }
      var settled = false;
      var timeout = window.setTimeout(function () { finish(new Error("Decoder timed out.")); }, 12000);
      function finish(error) {
        if (settled) return;
        settled = true;
        window.clearTimeout(timeout);
        script.onload = script.onerror = null;
        if (error) { script.remove(); reject(error); }
        else resolve(window.ZXingBrowser);
      }
      script.async = true;
      script.src = source.href;
      script.onload = function () {
        finish(window.ZXingBrowser && window.ZXingBrowser.BrowserMultiFormatReader ? null : new Error("Decoder unavailable."));
      };
      script.onerror = function () { finish(new Error("Decoder could not load.")); };
      document.head.appendChild(script);
    });
    libraryPromise = libraryPromise.catch(function (error) {
      libraryPromise = null;
      throw error;
    });
    return libraryPromise;
  }

  function validCode(code) {
    // Keep the decoded string (including initial zeroes), never coerce to number.
    return typeof code === "string" && code && code.length <= Math.min(input.maxLength > 0 ? input.maxLength : 50, 50) && !/[\u0000-\u001f\u007f-\u009f]/.test(code) && Boolean(code.trim());
  }
  function applyCode(code) {
    if (!validCode(code) || document.hidden) return;
    var replace = true;
    if (input.value && input.value !== code) {
      try { replace = window.confirm("El campo ya tiene un código. ¿Reemplazarlo por " + code + "?"); }
      catch (_) { replace = false; }
    }
    if (!replace) {
      tell("Se conservó el código anterior. No se ha guardado el producto.");
      if (!document.hidden) input.focus();
      return;
    }
    input.value = code;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    tell("Código leído: " + code + ". Revise los datos y guarde el producto cuando termine.");
    if (!document.hidden) input.focus();
  }
  function chooseUpcEan(code) {
    var upc = code;
    var ean = "0" + code;
    // UPC-A and EAN-13 prefixed by zero have identical bars. Preserve an
    // existing exact variant instead of silently changing the product SKU.
    if (input.value === upc || input.value === ean) {
      tell("La lectura coincide con el código actual: " + input.value + ". Se conservó sin cambios.");
      if (!document.hidden) input.focus();
      return;
    }
    var state = { generation: generation };
    pendingChoice = state;
    choicePanel = document.createElement("div");
    choicePanel.className = "mpm-barcode-options";
    choicePanel.setAttribute("data-product-barcode-choices", "");
    choicePanel.setAttribute("role", "group");
    choicePanel.setAttribute("aria-label", "Seleccione el código que aparece impreso en la etiqueta");
    [{ code: upc, format: "UPC-A" }, { code: ean, format: "EAN-13" }].forEach(function (variant) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "mi-button secondary";
      button.textContent = "Usar " + variant.code + " (" + variant.format + ")";
      button.setAttribute("data-product-barcode-choice", variant.format);
      button.addEventListener("click", function () {
        if (pendingChoice !== state || state.generation !== generation || document.hidden) return;
        clearChoices();
        applyCode(variant.code); // Recheck the CURRENT input before replacing.
      });
      choicePanel.appendChild(button);
    });
    status.parentElement.appendChild(choicePanel);
    tell("Elija el número que aparece impreso en la etiqueta. Estas barras pueden representar 12 dígitos (UPC-A) o 13 con un cero inicial (EAN-13). No se ha cambiado el código.");
    if (!document.hidden) choicePanel.firstElementChild.focus();
  }
  function accept(code, ticket, isAmbiguousUpc) {
    if (!current(ticket)) return;
    if (!validCode(code)) {
      tell("El código leído no es válido. Acerque otra etiqueta o escriba el código manualmente.");
      return false;
    }
    stop(false);
    if (isAmbiguousUpc && /^\d{12}$/.test(code)) chooseUpcEan(code);
    else applyCode(code);
    return true;
  }

  function scan(reader, ticket) {
    if (!current(ticket)) return;
    if (video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0) {
      // Bound CPU/memory and decode at most one frame per 350 ms.
      var scale = Math.min(1, 960 / video.videoWidth, 720 / video.videoHeight);
      canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
      canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
      try {
        if (!context) {
          try { context = canvas.getContext("2d", { willReadFrequently: true }); }
          catch (_) { context = canvas.getContext("2d"); }
        }
        if (!context) throw new Error("Canvas unavailable.");
        context.drawImage(video, 0, 0, canvas.width, canvas.height);
        var result = reader.decodeFromCanvas(canvas);
        var isUpc = result && typeof result.getBarcodeFormat === "function" && result.getBarcodeFormat() === window.ZXingBrowser.BarcodeFormat.UPC_A;
        if (result && accept(result.getText(), ticket, isUpc)) return;
      } catch (error) {
        // A frame with no readable barcode is normal; no alerts or network requests.
        // The pinned minified bundle renames constructors; getKind is stable.
        var name = error && (typeof error.getKind === "function" ? error.getKind() : error.name);
        if (name !== "NotFoundException" && name !== "ChecksumException" && name !== "FormatException") {
          stop(true);
          tell("No se pudo leer la cámara. Puede escribir el código manualmente e intentarlo de nuevo.");
          return;
        }
      }
    }
    if (current(ticket)) timer = window.setTimeout(function () { scan(reader, ticket); }, 350);
  }

  openButton.addEventListener("click", function () {
    if (active || document.hidden) return;
    clearChoices();
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      tell("La cámara no está disponible aquí. Abra la app con conexión segura o escriba el código manualmente.");
      return;
    }
    previousFocus = document.activeElement || openButton;
    active = true;
    var ticket = ++generation;
    openButton.disabled = true;
    openButton.setAttribute("aria-expanded", "true");
    panel.hidden = false;
    closeButton.focus();
    disableBackground();
    tell("Permita usar la cámara y coloque el código de barras dentro del recuadro. No se tomarán ni enviarán fotos.");
    deadline = window.setTimeout(function () {
      if (current(ticket)) { stop(true); tell("Se cerró la cámara por tiempo de espera. Puede reabrirla o escribir el código manualmente."); }
    }, 45000);

    // Request only video, immediately from the deliberate button click.
    var mediaPromise;
    try {
      mediaPromise = navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } } });
    } catch (error) { mediaPromise = Promise.reject(error); }
    var ownedMedia = Promise.resolve(mediaPromise).then(function (media) {
      if (!current(ticket)) { stopTracks(media); return null; }
      stream = media;
      video.srcObject = media;
      video.muted = true;
      video.playsInline = true;
      return Promise.resolve(video.play()).then(function () { return media; });
    });
    Promise.all([ownedMedia, loadDecoder()]).then(function (values) {
      if (!current(ticket) || !values[0]) return;
      var library = values[1];
      var reader = new library.BrowserMultiFormatReader();
      reader.possibleFormats = formats.map(function (format) { return library.BarcodeFormat[format]; });
      tell("Apunte al código de barras. La lectura se realiza sólo en este dispositivo.");
      scan(reader, ticket);
    }).catch(function (error) {
      if (!current(ticket)) return;
      stop(true);
      if (error && (error.name === "NotAllowedError" || error.name === "PermissionDeniedError")) {
        tell("No se autorizó la cámara. Puede habilitarla en el navegador o escribir el código manualmente.");
      } else if (error && error.name === "NotFoundError") {
        tell("No se encontró una cámara disponible. Puede escribir el código manualmente.");
      } else {
        tell("No se pudo iniciar el lector. Puede escribir el código manualmente o volver a intentarlo.");
      }
    });
  });

  closeButton.addEventListener("click", function () { stop(true); tell("Cámara cerrada. Puede seguir completando el producto sin perder los datos."); });
  panel.addEventListener("keydown", function (event) {
    if (event.key === "Escape") { event.preventDefault(); stop(true); tell("Cámara cerrada."); }
    else if (event.key === "Tab") { event.preventDefault(); closeButton.focus(); }
  });
  form.addEventListener("submit", function () { if (active || pendingChoice) { stop(false); tell("Cámara cerrada para revisar el guardado."); } });
  input.addEventListener("input", function () {
    if (clearChoices()) tell("Se conservó el código escrito manualmente. No se aplicará la lectura anterior.");
  });
  window.addEventListener("pagehide", function () { stop(false); });
  document.addEventListener("visibilitychange", function () { if (document.hidden) stop(false); });
  document.addEventListener("focusin", function (event) {
    if (active && !panel.contains(event.target)) closeButton.focus();
  });
  // Server markup is disabled until the enhancement has attached every listener.
  openButton.disabled = false;
})();
