"use strict";
const assert = require("node:assert/strict"), fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "static/crm/mobile_surgery_uploads.js"), "utf8");
const MB = 1024 * 1024, LIMIT = 200 * MB;
const settle = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };
let checks = 0;
function fixture(options = {}) {
  const windowEvents = {}, documentEvents = {};
  function node(tag = "div") { return { tagName: tag.toUpperCase(), children: [], attrs: {}, hidden: false, textContent: "", handlers: {}, value: 0,
    classList: { classes: new Set(), toggle(name, on) { if (on) this.classes.add(name); else this.classes.delete(name); } },
    setAttribute(name, value) { this.attrs[name] = String(value); }, getAttribute(name) { return this.attrs[name] ?? null; }, removeAttribute(name) { delete this.attrs[name]; if (name === "value") this.value = undefined; },
    append(...children) { children.forEach(child => this.appendChild(child)); }, appendChild(child) { this.children.push(child); child.parentElement = this; return child; },
    insertBefore(child) { this.children.unshift(child); child.parentElement = this; }, replaceChildren() { this.children = []; },
    addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }, fire(name, target = this) { (this.handlers[name] || []).forEach(fn => fn({ target })); },
    focus() { document.activeElement = this; }, scrollIntoView() { this.scrolled = true; }, insertAdjacentElement(_where, child) { this.after = child; },
  }; }
  const form = node("form"); form.dataset = {}; form.elements = []; form.firstChild = null;
  function fileInput(name, files, config = {}) { const input = node("input"); Object.assign(input, { type: "file", name, files, form, disabled: false }, config); input.matches = () => Boolean(input.fieldsetDisabled); form.elements.push(input); return input; }
  const input = fileInput("fotos_cirugia", options.files || []); input.setAttribute("data-surgery-upload-max-bytes", options.marker || String(LIMIT));
  if (options.maxFiles !== undefined && options.maxFiles !== null) input.setAttribute("data-surgery-upload-max-files", options.maxFiles);
  const other = options.extra ? fileInput("otra_imagen", options.extra.files, options.extra) : null;
  const document = { readyState: options.loading ? "loading" : "complete", activeElement: null, querySelectorAll() { return options.noMarker ? [] : [input]; }, createElement: tag => node(tag), addEventListener(name, fn) { (documentEvents[name] ||= []).push(fn); } };
  const window = { addEventListener(name, fn) { (windowEvents[name] ||= []).push(fn); } };
  const context = vm.createContext({ window, document, Promise, console });
  vm.runInContext(source, context);
  let nativeSubmits = 0, originalListeners = 0;
  function submit(target = form, original) {
    const event = { target, defaultPrevented: false, stopped: false, preventDefault() { this.defaultPrevented = true; }, stopImmediatePropagation() { this.stopped = true; } };
    (windowEvents.submit || []).forEach(fn => { if (!event.stopped) fn(event); });
    if (!event.stopped) { originalListeners += 1; if (original) original(event); }
    if (!event.defaultPrevented) nativeSubmits += 1;
    return event;
  }
  return { form, input, other, window, document, submit, fileInput,
    note: () => input.after, warning: () => form.children.find(child => child.attrs["data-mobile-surgery-upload-error"] !== undefined),
    summary: () => input.after.children[0], progress: () => input.after.children[1], list: () => input.after.children[2].children[1],
    change() { form.fire("change", input); }, emit(name) { (windowEvents[name] || []).forEach(fn => fn()); }, ready() { (documentEvents.DOMContentLoaded || []).forEach(fn => fn()); },
    stats: () => ({ nativeSubmits, originalListeners }),
  };
}
async function check(name, fn) { await fn(); checks += 1; console.log("PASS " + name); }
(async () => {
  await check("unmarked forms are untouched", () => { const f = fixture({ noMarker: true }); assert.equal(f.note(), undefined); assert.equal(f.submit().defaultPrevented, false); });
  await check("unknown policy marker is not installed", () => { const f = fixture({ marker: "999999999" }); assert.equal(f.note(), undefined); });
  await check("install waits for DOM when the deferred script is loaded early", () => { const f = fixture({ loading: true }); assert.equal(f.note(), undefined); f.ready(); assert.ok(f.note()); f.ready(); assert.equal(f.form.children.length, 1); });
  await check("selection metadata never submits or starts reading file content", () => { const file = { name: "synthetic.jpg", size: MB, get arrayBuffer() { throw Error("No reads"); }, get text() { throw Error("No reads"); } }; const f = fixture({ files: [file] }); assert.match(f.summary().textContent, /1 archivo seleccionado.*1,00 MB/); assert.equal(f.stats().nativeSubmits, 0); assert.equal(f.progress().value, MB); });
  await check("200 binary MB inclusive allows the original native submit", async () => { const f = fixture({ files: [{ name: "a.mov", size: 150 * MB }, { name: "b.jpg", size: 50 * MB }] }); const event = f.submit(); await settle(); assert.equal(event.defaultPrevented, false); assert.equal(f.stats().nativeSubmits, 1); assert.equal(f.progress().value, undefined); assert.match(f.summary().textContent, /Enviando 2 archivos.*200,00 MB/); });
  await check("one byte above limit stops before original submitting locks and retains FileList", () => { const files = [{ name: "a.mov", size: LIMIT + 1 }], f = fixture({ files }); const event = f.submit(f.form, () => { f.form.dataset.submitting = "true"; }); assert.equal(event.defaultPrevented, true); assert.equal(event.stopped, true); assert.equal(f.form.dataset.submitting, undefined); assert.equal(f.input.files, files); assert.equal(f.input.disabled, false); assert.equal(f.stats().originalListeners, 0); assert.equal(f.document.activeElement, f.warning()); assert.match(f.warning().textContent, /1 byte/); });
  await check("aggregate counts other enabled file controls in the same form", () => { const f = fixture({ files: [{ name: "surgery.mov", size: 150 * MB }], extra: { files: [{ name: "other.jpg", size: 51 * MB }] } }); assert.equal(f.submit().defaultPrevented, true); assert.match(f.summary().textContent, /2 archivos seleccionados.*201,00 MB/); });
  await check("disabled and disabled-fieldset file controls are omitted", () => { for (const extra of [{ disabled: true }, { fieldsetDisabled: true }]) { const f = fixture({ files: [{ name: "ok.mov", size: LIMIT }], extra: { files: [{ name: "disabled.mov", size: LIMIT }], ...extra } }); assert.equal(f.submit().defaultPrevented, false); } });
  await check("nameless controls are omitted like native form serialization", () => { const f = fixture({ files: [{ name: "ok.jpg", size: MB }], extra: { name: "", files: [{ name: "unused.mov", size: LIMIT }] } }); assert.equal(f.submit().defaultPrevented, false); });
  await check("files outside the marked form cannot affect its policy", () => { const f = fixture({ files: [{ name: "big.mov", size: LIMIT + 1 }] }); const foreign = { elements: [{ type: "file", files: [{ name: "foreign", size: LIMIT * 4 }] }] }; assert.equal(f.submit(foreign).defaultPrevented, false); });
  await check("UI does not invent a smaller per-file limit", () => { const f = fixture({ files: [{ name: "large.mov", type: "video/quicktime", size: 199 * MB }] }); assert.equal(f.submit().defaultPrevented, false); });
  await check("HEIC and MOV with missing MIME use the original extension fallback", () => { for (const name of ["IOS-PHOTO.HEIC", "IOS-VIDEO.MOV", "camera.jpeg", "clip.m4v", "a.webp"]) { const f = fixture({ files: [{ name, type: "", size: 1 }] }); assert.equal(f.submit().defaultPrevented, false); } });
  await check("unsupported PDF is blocked without discarding its selection", () => { const files = [{ name: "document.pdf", type: "application/pdf", size: 1 }], f = fixture({ files }); assert.equal(f.submit().defaultPrevented, true); assert.equal(f.input.files, files); assert.match(f.warning().textContent, /foto o video compatible/); assert.equal(f.stats().originalListeners, 0); });
  await check("MIME acceptance retains the same OR behavior as the original backend", () => { for (const type of ["IMAGE/JPEG", "video/mp4", "image/svg+xml"]) { const f = fixture({ files: [{ name: "unknown.bin", type, size: 1 }] }); assert.equal(f.submit().defaultPrevented, false); } });
  await check("unsupported files in another enabled control are also rejected", () => { const f = fixture({ files: [{ name: "ok.jpg", size: 1 }], extra: { files: [{ name: "unsupported.pdf", type: "application/pdf", size: 1 }] } }); assert.equal(f.submit().defaultPrevented, true); });
  await check("list view caps names not selected file count", () => { const f = fixture({ files: Array.from({ length: 101 }, (_, i) => ({ name: "file" + i + ".jpg", size: 1 })) }); assert.equal(f.list().children.length, 100); assert.match(f.summary().textContent, /101 archivos/); assert.equal(f.submit().defaultPrevented, false); });
  await check("existing configured count limit allows 100 but blocks 101 before original locks", () => { for (const [count, blocked] of [[100, false], [101, true]]) { const files = Array.from({ length: count }, (_, i) => ({ name: "photo" + i + ".jpg", size: 1 })), f = fixture({ files, maxFiles: 100 }); assert.equal(f.submit().defaultPrevented, blocked); assert.equal(f.input.files, files); if (blocked) { assert.equal(f.stats().originalListeners, 0); assert.match(f.warning().textContent, /máximo 100 archivos.*101/); } } });
  await check("configured zero maximum rejects one file without inventing a fallback 100", () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }], maxFiles: 0 }); assert.equal(f.submit().defaultPrevented, true); assert.match(f.warning().textContent, /máximo 0 archivos/); assert.equal(f.input.files.length, 1); });
  await check("missing count attribute means no UI count restriction", () => { const f = fixture({ files: Array.from({ length: 102 }, (_, i) => ({ name: "image" + i + ".jpg", size: 1 })), maxFiles: null }); assert.equal(f.submit().defaultPrevented, false); assert.equal(f.list().children.length, 100); });
  await check("unsafe file names are rendered only as text", () => { const f = fixture({ files: [{ name: '<img src=x onerror="fail()">.jpg', size: 1 }] }); assert.match(f.list().children[0].textContent, /<img/); assert.equal(f.list().children[0].children.length, 0); });
  await check("invalid sizes fail closed without reading or clearing files", () => { for (const size of [NaN, Infinity, -1, "100", Number.MAX_SAFE_INTEGER + 1]) { const f = fixture({ files: [{ name: "bad.jpg", size }] }); assert.equal(f.submit().defaultPrevented, true); assert.equal(f.input.files.length, 1); assert.match(f.warning().textContent, /No se pudo comprobar/); } });
  await check("changed selection clears error but preserves original fields", () => { const f = fixture({ files: [{ name: "big.mov", size: LIMIT + 1 }] }); f.form.dataset.patientDraft = "kept"; f.submit(); f.input.files = [{ name: "small.jpg", size: 1 }]; f.change(); assert.equal(f.warning().hidden, true); assert.equal(f.form.dataset.patientDraft, "kept"); assert.equal(f.submit().defaultPrevented, false); });
  await check("clearing selection returns to idle without touching other data", () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); f.input.files = []; f.change(); assert.match(f.summary().textContent, /Puede seleccionar varias/); assert.equal(f.progress().value, 0); });
  await check("valid native submit is guarded against an immediate duplicate", async () => { const f = fixture({ files: [{ name: "a.jpg", size: MB }] }); const first = f.submit(), second = f.submit(); await settle(); assert.equal(first.defaultPrevented, false); assert.equal(second.defaultPrevented, true); assert.equal(f.stats().nativeSubmits, 1); assert.equal(f.stats().originalListeners, 1); });
  await check("later over-limit selection cannot unlock an ongoing submit", async () => { const f = fixture({ files: [{ name: "a.jpg", size: MB }] }); f.submit(); await settle(); f.input.files = [{ name: "big.mov", size: LIMIT + 1 }]; assert.equal(f.submit().defaultPrevented, true); f.input.files = [{ name: "small.jpg", size: 1 }]; assert.equal(f.submit().defaultPrevented, true); assert.equal(f.stats().nativeSubmits, 1); });
  await check("another original validator can cancel without leaving sending state stuck", async () => { const f = fixture({ files: [{ name: "a.jpg", size: MB }] }); f.submit(f.form, event => event.preventDefault()); await settle(); assert.doesNotMatch(f.summary().textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); });
  await check("pageshow resets only this UI state and allows deliberate retry", async () => { const files = [{ name: "a.jpg", size: MB }], f = fixture({ files }); f.submit(); await settle(); f.emit("pageshow"); assert.equal(f.input.files, files); assert.equal(f.progress().value, MB); assert.doesNotMatch(f.summary().textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); });
  await check("no-file appointments retain original behavior without upload progress", async () => { const f = fixture(); f.submit(); f.submit(); await settle(); assert.equal(f.stats().nativeSubmits, 2); assert.doesNotMatch(f.summary().textContent, /Enviando/); });
  await check("form reset clears only local sending state after native reset", async () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); f.submit(); await settle(); f.input.files = []; f.form.fire("reset"); await settle(); assert.match(f.summary().textContent, /Puede seleccionar/); assert.equal(f.progress().value, 0); });
  await check("implementation has no upload, storage, preview, file reader or retry API", () => { assert.ok(!/fetch\(|XMLHttpRequest|sendBeacon|FileReader|createObjectURL|\.arrayBuffer\(|localStorage|sessionStorage|requestSubmit\(|\.submit\(/.test(source)); });
  console.log(`${checks} surgery-upload UI checks passed.`);
})().catch(error => { console.error(error.message); process.exitCode = 1; });
