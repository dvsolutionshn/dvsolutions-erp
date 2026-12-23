/* Isolated presentation/decoder checks. No server, real camera or form writes. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "static/facturacion/mobile_product_scanner.js"), "utf8");
let checks = 0;
const turn = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
function deferred() { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; }

function fixture(options = {}) {
  const timers = new Map(); let timerId = 0;
  const listeners = new Map();
  function element(tagName = "DIV") {
    return {
      tagName, dataset: {}, hidden: false, disabled: false, attrs: {}, children: [], parentElement: null,
      inert: false, isConnected: true, handlers: {}, value: "", maxLength: 50, events: [],
      getAttribute(key) { return Object.hasOwn(this.attrs, key) ? this.attrs[key] : null; },
      setAttribute(key, value) { this.attrs[key] = String(value); },
      removeAttribute(key) { delete this.attrs[key]; },
      addEventListener(name, callback) { (this.handlers[name] ||= []).push(callback); },
      fire(name, event = {}) { (this.handlers[name] || []).forEach(fn => fn({ target: this, ...event })); },
      focus() { document.activeElement = this; },
      dispatchEvent(event) { this.events.push(event.type); this.fire(event.type); },
      contains(node) { return node === this || this.children.some(child => child.contains(node)); },
      appendChild(child) { this.children.push(child); child.parentElement = this; return child; },
      get firstElementChild() { return this.children[0] || null; },
      remove() { this.removed = true; if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(child => child !== this); },
    };
  }
  const document = { hidden: false, addEventListener(name, fn) { (listeners.get(name) || listeners.set(name, []).get(name)).push(fn); } };
  const body = element("BODY"), main = element("MAIN"), nav = element("NAV");
  const form = element("FORM"), panel = element("SECTION"), button = element("BUTTON"), close = element("BUTTON"), status = element(), input = element("INPUT"), video = element("VIDEO");
  function children(parent, ...items) { parent.children.push(...items); items.forEach(item => { item.parentElement = parent; }); }
  children(body, main, nav); children(main, form, panel); children(form, button, status, input); children(panel, video, close);
  panel.hidden = true; button.disabled = true; button.setAttribute("aria-expanded", "false"); nav.setAttribute("aria-hidden", "false");
  document.body = body; document.activeElement = button;
  document.getElementById = () => options.noForm ? null : form;
  document.querySelector = selector => selector === "[data-product-camera-panel]" ? panel : null;
  // In the real template the panel is OUTSIDE the product form.
  form.querySelector = selector => ({ "[data-product-camera-open]": button, "[data-product-camera-status]": status, 'input[name="codigo"]': input })[selector] || null;
  panel.querySelector = selector => ({ "[data-product-camera-video]": video, "[data-product-camera-close]": close })[selector] || null;
  form.dataset.productScannerSrc = options.src || "/static/facturacion/vendor/zxing-browser-0.2.1.min.js";
  input.value = options.initial || "";
  const canvas = { width: 0, height: 0, getContext() { if (options.noCanvas) return null; return { drawImage() {} }; } };
  const scripts = [];
  let decodeCount = 0;
  let selectedFormats;
  class Reader {
    set possibleFormats(value) { selectedFormats = value; }
    decodeFromCanvas() {
      decodeCount += 1;
      if (options.decoderError) throw options.decoderError;
      if (options.result !== undefined) return { getText: () => options.result, getBarcodeFormat: () => library.BarcodeFormat[options.resultFormat] };
      throw { name: "e", getKind: () => "NotFoundException" }; // Actual minified error shape.
    }
  }
  const library = { BrowserMultiFormatReader: Reader, BarcodeFormat: Object.fromEntries(["EAN_13", "EAN_8", "UPC_A", "UPC_E", "CODE_128", "CODE_39", "ITF", "CODABAR"].map((name, index) => [name, index])) };
  document.createElement = tag => tag === "canvas" ? canvas : element(tag.toUpperCase());
  const window = {
    location: { href: "https://example.invalid/hospital_mia/productos/crear/?app=1", origin: "https://example.invalid" },
    setTimeout(fn, delay) { const id = ++timerId; timers.set(id, { fn, delay }); return id; },
    clearTimeout(id) { timers.delete(id); },
    addEventListener(name, fn) { (listeners.get(name) || listeners.set(name, []).get(name)).push(fn); },
    confirm() { if (options.confirmThrows) throw Error("Dialog blocked"); return options.confirm !== false; },
  };
  if (!options.lazy) window.ZXingBrowser = library;
  document.head = { appendChild(script) {
    scripts.push(script);
    if (options.libraryFailure) queueMicrotask(() => script.onerror && script.onerror());
    else if (!options.libraryPending) queueMicrotask(() => { window.ZXingBrowser = library; if (script.onload) script.onload(); });
  } };
  video.videoWidth = 1920; video.videoHeight = 1080; video.readyState = 4;
  video.play = () => options.playReject ? Promise.reject(Error("Autoplay denied")) : Promise.resolve();
  video.pause = () => {};
  let mediaCalls = 0, stops = 0;
  const media = { getTracks: () => [{ stop: () => { stops += 1; } }] };
  const navigator = options.noCamera ? {} : { mediaDevices: { getUserMedia(constraints) {
    mediaCalls += 1;
    assert.equal(constraints.audio, false);
    assert.equal(constraints.video.facingMode.ideal, "environment");
    if (options.mediaThrow) throw options.mediaThrow;
    if (options.denied) return Promise.reject({ name: "NotAllowedError" });
    return options.pending ? options.pending.promise : Promise.resolve(media);
  } } };
  const context = vm.createContext({ document, window, navigator, URL, Promise, Event: class { constructor(type) { this.type = type; } }, console });
  vm.runInContext(source, context, { filename: "mobile_product_scanner.js" });
  const emit = (name, event = {}) => (listeners.get(name) || []).forEach(fn => fn(event));
  return { form, panel, button, close, input, video, status, canvas, timers, scripts, document, nav, window, library, media,
    open: () => button.fire("click"), closeCamera: () => close.fire("click"), emit,
    stats: () => ({ mediaCalls, stops, decodeCount, selectedFormats }),
    choices: () => form.children.find(child => child.className === "mpm-barcode-options"),
    runTimer(delay) { const pair = [...timers].find(([, value]) => value.delay === delay); assert.ok(pair, `No ${delay}ms timer`); timers.delete(pair[0]); pair[1].fn(); },
  };
}

async function check(name, fn) {
  await fn(); checks += 1; console.log("PASS " + name);
}

(async () => {
  await check("no product form: no camera initialization", async () => { const f = fixture({ noForm: true }); f.open(); assert.equal(f.stats().mediaCalls, 0); });
  await check("camera and decoder are not requested on page load", async () => { const f = fixture({ lazy: true }); assert.equal(f.stats().mediaCalls, 0); assert.equal(f.scripts.length, 0); assert.equal(f.button.disabled, false); });
  await check("explicit click opens the real outside-form panel and requests rear video only", async () => { const f = fixture(); f.open(); await turn(); assert.equal(f.stats().mediaCalls, 1); assert.equal(f.panel.hidden, false); assert.equal(f.video.srcObject, f.media); assert.equal(f.form.inert, true); assert.equal(f.nav.inert, true); assert.equal(f.document.activeElement, f.close); });
  await check("bounded scan polling handles minified no-code errors without closing", async () => { const f = fixture(); f.open(); await turn(); assert.equal(f.stats().decodeCount, 1); assert.equal(f.panel.hidden, false); assert.ok(f.canvas.width <= 960 && f.canvas.height <= 720); f.runTimer(350); assert.equal(f.stats().decodeCount, 2); assert.equal(f.stats().selectedFormats.length, 8); });
  await check("a Code128 string preserves leading zeros and emits change without submission", async () => { const f = fixture({ result: "0012345678905", resultFormat: "CODE_128" }); f.open(); await turn(); assert.equal(f.input.value, "0012345678905"); assert.deepEqual(f.input.events, ["input", "change"]); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); assert.equal(f.timers.size, 0); assert.match(f.status.textContent, /guarde/); assert.equal(f.choices(), undefined); });
  await check("existing code replacement can be refused and all other data stays", async () => { const f = fixture({ result: "12345678", initial: "OLD", confirm: false }); f.form.dataset.otherDraft = "unsaved"; f.open(); await turn(); assert.equal(f.input.value, "OLD"); assert.deepEqual(f.input.events, []); assert.equal(f.form.dataset.otherDraft, "unsaved"); assert.equal(f.panel.hidden, true); });
  await check("blocked replacement confirmation fails closed", async () => { const f = fixture({ result: "12345678", initial: "OLD", confirmThrows: true }); f.open(); await turn(); assert.equal(f.input.value, "OLD"); assert.ok(f.stats().stops >= 1); });
  await check("user input changed while scanning is rechecked before replacement", async () => { const f = fixture({ confirm: false }); f.open(); await turn(); f.input.value = "MANUAL"; f.window.ZXingBrowser.BrowserMultiFormatReader.prototype.decodeFromCanvas = () => ({ getText: () => "12345678" }); f.runTimer(350); assert.equal(f.input.value, "MANUAL"); });
  await check("permission denial releases dialog and leaves manual code usable", async () => { const f = fixture({ denied: true }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.equal(f.button.disabled, false); assert.match(f.status.textContent, /No se autorizó/); assert.equal(f.form.inert, false); });
  await check("missing API leaves manual entry and never loads decoder", async () => { const f = fixture({ noCamera: true, lazy: true }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.equal(f.scripts.length, 0); assert.match(f.status.textContent, /manual/); });
  await check("synchronous camera failure does not leave the overlay stuck", async () => { const f = fixture({ mediaThrow: Error("unavailable") }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.equal(f.button.disabled, false); });
  await check("closing while permission is pending stops any late stream", async () => { const pending = deferred(), f = fixture({ pending }); f.open(); f.closeCamera(); pending.resolve(f.media); await turn(); assert.equal(f.video.srcObject, null); assert.ok(f.stats().stops >= 1); assert.equal(f.stats().decodeCount, 0); });
  await check("late stream cannot re-open or write into a subsequent session", async () => { const pending = deferred(), f = fixture({ pending, result: "12345678" }); f.open(); f.closeCamera(); f.open(); f.closeCamera(); pending.resolve(f.media); await turn(); assert.equal(f.input.value, ""); assert.equal(f.stats().decodeCount, 0); assert.equal(f.panel.hidden, true); });
  await check("pagehide releases every track and pending work", async () => { const f = fixture(); f.open(); await turn(); f.emit("pagehide"); assert.ok(f.stats().stops >= 1); assert.equal(f.timers.size, 0); assert.equal(f.video.srcObject, null); });
  await check("backgrounding stops scanner and does not restart on return", async () => { const f = fixture(); f.open(); await turn(); f.document.hidden = true; f.emit("visibilitychange"); f.document.hidden = false; f.emit("visibilitychange"); assert.ok(f.stats().stops >= 1); assert.equal(f.stats().mediaCalls, 1); assert.equal(f.panel.hidden, true); });
  await check("form review/submission closes scanner without submitting itself", async () => { const f = fixture(); f.open(); await turn(); f.form.fire("submit"); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); assert.deepEqual(f.input.events, []); });
  await check("closing restores prior inert and aria-hidden values and focus", async () => { const f = fixture(); f.open(); await turn(); f.closeCamera(); assert.equal(f.form.inert, false); assert.equal(f.nav.inert, false); assert.equal(f.nav.getAttribute("aria-hidden"), "false"); assert.equal(f.form.getAttribute("aria-hidden"), null); assert.equal(f.document.activeElement, f.button); });
  await check("Escape and Tab remain in the modal", async () => { const f = fixture(); f.open(); await turn(); let prevented = 0; f.panel.fire("keydown", { key: "Tab", preventDefault() { prevented += 1; } }); assert.equal(f.document.activeElement, f.close); f.panel.fire("keydown", { key: "Escape", preventDefault() { prevented += 1; } }); assert.equal(prevented, 2); assert.equal(f.panel.hidden, true); });
  await check("unexpected background focus returns to camera close", async () => { const f = fixture(); f.open(); await turn(); f.input.focus(); f.emit("focusin", { target: f.input }); assert.equal(f.document.activeElement, f.close); });
  await check("scanner times out after 45 seconds without an endless camera", async () => { const f = fixture(); f.open(); await turn(); f.runTimer(45000); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); assert.equal(f.timers.size, 0); });
  await check("late permission after timeout is also stopped", async () => { const pending = deferred(), f = fixture({ pending }); f.open(); f.runTimer(45000); pending.resolve(f.media); await turn(); assert.ok(f.stats().stops >= 1); assert.equal(f.video.srcObject, null); });
  await check("lazy decoder only loads the same-origin pinned asset after click", async () => { const f = fixture({ lazy: true }); f.open(); await turn(); assert.equal(f.scripts.length, 1); assert.equal(f.scripts[0].src, "https://example.invalid/static/facturacion/vendor/zxing-browser-0.2.1.min.js"); assert.equal(f.panel.hidden, false); });
  await check("immutable release-prefixed decoder URLs remain same-origin and usable", async () => { const src = "/static/facturacion/product-creation/0123456789abcdef0123456789abcdef01234567/vendor/zxing-browser-0.2.1.min.js"; const f = fixture({ lazy: true, src }); f.open(); await turn(); assert.equal(f.scripts.length, 1); assert.equal(f.scripts[0].src, "https://example.invalid" + src); assert.equal(f.panel.hidden, false); f.closeCamera(); assert.ok(f.stats().stops >= 1); });
  await check("a runtime CDN source is rejected and the camera is released", async () => { const f = fixture({ lazy: true, src: "https://cdn.invalid/zxing-browser-0.2.1.min.js" }); f.open(); await turn(); assert.equal(f.scripts.length, 0); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); });
  await check("decoder download failure stops an already granted stream", async () => { const f = fixture({ lazy: true, libraryFailure: true }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); });
  await check("decoder download timeout releases camera and does not decode later", async () => { const f = fixture({ lazy: true, libraryPending: true }); f.open(); await turn(); f.runTimer(12000); await turn(); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); assert.equal(f.scripts[0].onload, null); });
  await check("decoder failure before permission stops a later granted stream", async () => { const pending = deferred(), f = fixture({ lazy: true, libraryFailure: true, pending }); f.open(); await turn(); pending.resolve(f.media); await turn(); assert.ok(f.stats().stops >= 1); assert.equal(f.video.srcObject, null); });
  await check("failed video playback releases media and restores UI", async () => { const f = fixture({ playReject: true }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); });
  await check("invalid decoded values do not replace manual input", async () => { for (const result of ["", "\u0000SECRET", "x".repeat(51), 12345]) { const f = fixture({ result }); f.open(); await turn(); assert.equal(f.input.value, ""); assert.equal(f.panel.hidden, false); f.closeCamera(); } });
  await check("fatal decoder error closes safely rather than an infinite loop", async () => { const f = fixture({ decoderError: Error("Broken decoder") }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); });
  await check("missing canvas closes safely with manual fallback", async () => { const f = fixture({ noCanvas: true }); f.open(); await turn(); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); });
  await check("repeated taps never create parallel camera streams", async () => { const f = fixture(); f.open(); f.open(); await turn(); assert.equal(f.stats().mediaCalls, 1); });

  await check("ambiguous UPC/EAN stops camera and offers two explicit non-submit choices", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); const choices = f.choices(); assert.ok(choices); assert.equal(choices.children.length, 2); assert.equal(f.input.value, ""); assert.deepEqual(f.input.events, []); assert.equal(f.panel.hidden, true); assert.ok(f.stats().stops >= 1); assert.equal(f.timers.size, 0); assert.ok(choices.children.every(button => button.type === "button" && !button.name)); assert.match(choices.children[0].textContent, /123456789012.*UPC-A/); assert.match(choices.children[1].textContent, /0123456789012.*EAN-13/); assert.equal(f.document.activeElement, choices.children[0]); });
  await check("choosing UPC-A retains exactly 12 digits", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); f.choices().children[0].fire("click"); assert.equal(f.input.value, "123456789012"); assert.equal(f.choices(), undefined); assert.deepEqual(f.input.events, ["input", "change"]); });
  await check("choosing EAN-13 explicitly retains its leading zero", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); f.choices().children[1].fire("click"); assert.equal(f.input.value, "0123456789012"); assert.equal(f.choices(), undefined); });
  await check("an existing exact EAN-13 variant is preserved without asking or marking changed", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A", initial: "0123456789012" }); f.open(); await turn(); assert.equal(f.input.value, "0123456789012"); assert.equal(f.choices(), undefined); assert.deepEqual(f.input.events, []); assert.match(f.status.textContent, /sin cambios/); });
  await check("an existing exact UPC-A variant is also preserved", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A", initial: "123456789012" }); f.open(); await turn(); assert.equal(f.input.value, "123456789012"); assert.equal(f.choices(), undefined); assert.deepEqual(f.input.events, []); });
  await check("choosing a variant cannot overwrite an unrelated existing SKU without confirmation", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A", initial: "EXISTING", confirm: false }); f.open(); await turn(); f.choices().children[1].fire("click"); assert.equal(f.input.value, "EXISTING"); assert.equal(f.choices(), undefined); assert.deepEqual(f.input.events, []); });
  await check("manual typing cancels pending choices and stale buttons cannot rewrite it", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); const old = f.choices().children[1]; f.input.value = "MANUAL"; f.input.fire("input"); assert.equal(f.choices(), undefined); old.fire("click"); assert.equal(f.input.value, "MANUAL"); assert.deepEqual(f.input.events, []); });
  await check("fresh programmatic input is rechecked on a pending choice", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A", confirm: false }); f.open(); await turn(); f.input.value = "NEW"; f.choices().children[1].fire("click"); assert.equal(f.input.value, "NEW"); assert.deepEqual(f.input.events, []); });
  await check("reopening the scanner invalidates its old choice handlers", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); const old = f.choices().children[1]; f.open(); old.fire("click"); assert.equal(f.input.value, ""); await turn(); assert.ok(f.choices()); });
  await check("closing pending choices cancels their handlers", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); const old = f.choices().children[1]; f.closeCamera(); old.fire("click"); assert.equal(f.input.value, ""); assert.equal(f.choices(), undefined); });
  await check("submitting with pending choices never chooses or submits a barcode", async () => { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); const old = f.choices().children[1]; f.form.fire("submit"); old.fire("click"); assert.equal(f.input.value, ""); assert.equal(f.choices(), undefined); });
  await check("background and pagehide cancel pending variants", async () => { for (const type of ["pagehide", "visibilitychange"]) { const f = fixture({ result: "123456789012", resultFormat: "UPC_A" }); f.open(); await turn(); const old = f.choices().children[1]; if (type === "visibilitychange") f.document.hidden = true; f.emit(type); f.document.hidden = false; old.fire("click"); assert.equal(f.input.value, ""); assert.equal(f.choices(), undefined); } });

  await check("real eight-format optical decoding resolves ambiguous bars only through an explicit UPC/EAN choice", async () => {
    const vendor = fs.readFileSync(path.join(__dirname, "static/facturacion/vendor/zxing-browser-0.2.1.min.js"), "utf8");
    const context = vm.createContext({ window: {}, console });
    vm.runInContext(vendor, context, { filename: "pinned-local-zxing.js" });
    const lib = context.ZXingBrowser;
    const left = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"];
    const right = left.map(bits => bits.replace(/[01]/g, char => char === "0" ? "1" : "0"));
    const digits = "0123456789012"; // Valid EAN-13, first digit 0 => LLLLLL parity.
    const modules = "0".repeat(12) + "101" + [...digits.slice(1, 7)].map(n => left[+n]).join("") + "01010" + [...digits.slice(7)].map(n => right[+n]).join("") + "101" + "0".repeat(12);
    const width = modules.length * 3, height = 110, data = new Uint8ClampedArray(width * height * 4);
    for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
      const index = (y * width + x) * 4, color = modules[Math.floor(x / 3)] === "1" ? 0 : 255;
      data[index] = data[index + 1] = data[index + 2] = color; data[index + 3] = 255;
    }
    const reader = new lib.BrowserMultiFormatReader();
    reader.possibleFormats = ["EAN_13", "EAN_8", "UPC_A", "UPC_E", "CODE_128", "CODE_39", "ITF", "CODABAR"].map(name => lib.BarcodeFormat[name]);
    const result = reader.decodeFromCanvas({ width, height, getContext: () => ({ getImageData: () => ({ data }) }) });
    assert.equal(result.getText(), digits.slice(1));
    assert.equal(result.getBarcodeFormat(), lib.BarcodeFormat.UPC_A);
    for (const [index, expected] of [[0, digits.slice(1)], [1, digits]]) {
      const f = fixture({ result: result.getText(), resultFormat: "UPC_A" }); f.open(); await turn(); assert.equal(f.input.value, ""); f.choices().children[index].fire("click"); assert.equal(f.input.value, expected);
    }
    try { reader.decodeFromCanvas({ width: 2, height: 2, getContext: () => ({ getImageData: () => ({ data: new Uint8ClampedArray(16) }) }) }); assert.fail("Blank pixels should not decode"); }
    catch (error) { assert.equal(error.getKind(), "NotFoundException"); }
  });
  console.log(`${checks} scanner checks passed.`);
})().catch(error => { console.error(error && error.message || error); process.exitCode = 1; });
