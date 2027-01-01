"use strict";
const assert = require("node:assert/strict"), fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "static/clinica/mobile_annexes.js"), "utf8");
const MB = 1024 * 1024, LIMIT = 200 * MB;
let checks = 0;
function fixture(options = {}) {
  const windowEvents = {}, timers = [];
  function node(tag = "div") {
    return {tagName: tag.toUpperCase(), hidden: false, textContent: "", attrs: {}, children: [], dataset: {}, handlers: {}, style: {},
      classList: {add() {}, remove() {}, toggle() {}},
      append(...children) { children.forEach(child => this.appendChild(child)); },
      appendChild(child) { this.children.push(child); child.parentElement = this; return child; },
      replaceChildren() { this.children = []; },
      insertBefore(child) { this.children.unshift(child); child.parentElement = this; },
      insertAdjacentElement(_position, child) { this.after = child; },
      setAttribute(name, value) { this.attrs[name] = String(value); }, getAttribute(name) { return this.attrs[name] ?? null; }, removeAttribute(name) { delete this.attrs[name]; },
      addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); },
      fire(name, target = this) { for (const fn of this.handlers[name] || []) fn({target}); },
      focus() { document.activeElement = this; }, scrollIntoView() {},
    };
  }
  const form = node("form"); form.elements = []; form.firstChild = null; form.dataset.draft = "datos conservados";
  function fileInput(name, files, config = {}) {
    const input = node("input"); input.form = form; input.type = "file"; input.name = name; input.id = "id_" + name;
    input.files = files; input.multiple = options.multiple !== false; input.disabled = false;
    input.matches = () => Boolean(input.fieldsetDisabled);
    Object.assign(input, config); form.elements.push(input);
    Object.defineProperty(input, "value", {set(value) { if (value === "") this.files = []; }, get() { return ""; }});
    return input;
  }
  const input = fileInput(options.media ? "imagen" : "archivo", options.files || []);
  if (!options.noPolicy) input.setAttribute("data-mobile-annex-max-bytes", options.marker || String(LIMIT));
  if (options.maxFiles !== undefined && options.maxFiles !== null) input.setAttribute("data-mobile-annex-max-files", options.maxFiles);
  const other = options.media ? fileInput("video", options.videos || [], options.videoConfig || {})
    : options.extra ? fileInput(options.extra.name || "otro", options.extra.files, options.extra) : null;
  if (options.media && !options.noPolicy) {
    other.setAttribute("data-mobile-annex-max-bytes", options.marker || String(LIMIT));
    if (options.maxFiles !== undefined && options.maxFiles !== null) other.setAttribute("data-mobile-annex-max-files", options.maxFiles);
  }
  if (options.media && !options.inferMedia) form.setAttribute("data-mobile-annex-upload-kind", "media");
  function selectionState(id) {
    const status = node(), summary = node("p"), clear = node("button");
    status.dataset.annexFileState = id;
    status.querySelector = selector => selector === "[data-annex-file-name]" ? summary : selector === "[data-annex-clear-file]" ? clear : null;
    return {status, summary, clear};
  }
  const primaryState = selectionState(input.id), secondaryState = options.media ? selectionState(other.id) : null;
  const batchState = options.media ? selectionState("__batch") : null;
  const {status, summary} = batchState || primaryState, clear = primaryState.clear;
  const statuses = [primaryState.status, ...(secondaryState ? [secondaryState.status] : []), ...(batchState ? [batchState.status] : [])];
  form.querySelectorAll = selector => selector === "input[type=datetime-local]" ? [] : selector === "[data-annex-file-state]" ? statuses
    : selector === "input[type=file][data-mobile-annex-max-bytes]" ? (options.noPolicy ? [] : [input, ...(options.media ? [other] : [])])
      : selector === "input[type=file]" ? [input, ...(other ? [other] : [])] : [];
  const document = {body: node("body"), activeElement: null,
    querySelectorAll() { return []; }, querySelector() { return null; },
    getElementById(name) { return name === "mobileAnnexForm" && !options.noForm ? form : null; },
    createElement: tag => node(tag),
  };
  const window = {addEventListener(name, fn) { (windowEvents[name] ||= []).push(fn); }};
  const context = vm.createContext({window, document, console, setTimeout: fn => { timers.push(fn); return timers.length; }});
  vm.runInContext(source, context);
  let nativeSubmits = 0, originalListeners = 0;
  function submit(original, target = form) {
    const event = {target, defaultPrevented: false, stopped: false,
      preventDefault() { this.defaultPrevented = true; }, stopImmediatePropagation() { this.stopped = true; }};
    for (const fn of windowEvents.submit || []) if (!event.stopped) fn(event);
    if (!event.stopped) { originalListeners += 1; if (original) original(event); }
    if (!event.defaultPrevented) nativeSubmits += 1;
    return event;
  }
  return {form, input, other, document, window, status, summary, clear, submit, primaryState, secondaryState,
    warning: () => form.children.find(child => child.attrs["data-annex-upload-error"] !== undefined),
    details: () => status.after, list: () => status.after.children[1],
    change(target = input) { target.fire("change"); form.fire("change", target); }, clearFiles() { clear.fire("click"); },
    clearVideos() { secondaryState.clear.fire("click"); }, rerun() { vm.runInContext(source, context); }, listeners: () => (windowEvents.submit || []).length,
    timers() { let limit = 0; while (timers.length) { timers.shift()(); assert.ok(++limit < 50); } },
    emit(name) { for (const fn of windowEvents[name] || []) fn(); },
    stats: () => ({nativeSubmits, originalListeners}),
  };
}
function check(name, fn) { fn(); checks += 1; console.log("PASS " + name); }
check("other forms and mismatched markers are not given the new upload policy", () => { for (const config of [{noForm: true}, {noPolicy: true}, {marker: "17"}, {marker: "2097152"}]) { const f = fixture(config); assert.equal(f.warning(), undefined); assert.equal(f.submit().defaultPrevented, false); } });
check("legacy evolution/individual upload display is unchanged without policy", () => { const f = fixture({noPolicy: true, files: [{name: "evolution.jpg", size: 1}]}); f.input.fire("change"); assert.match(f.summary.textContent, /evolution.jpg/); assert.equal(f.details(), undefined); });
check("multiple document selection displays only metadata", () => { const files = [{name: "one.pdf", size: MB}, {name: "two.docx", size: MB}]; const f = fixture({files}); assert.equal(f.input.multiple, true); assert.match(f.summary.textContent, /2 documentos seleccionados.*2[.,]00 MB/); assert.equal(f.list().children.length, 2); assert.equal(f.stats().nativeSubmits, 0); });
check("200 binary MB inclusive passes the original multipart submit as a five-file batch", () => { const files = Array.from({length: 5}, (_, index) => ({name: `document-${index}.pdf`, size: 40 * MB})); const f = fixture({files}); assert.match(f.summary.textContent, /200[.,]00 MB de 200 MB/); assert.equal(f.submit().defaultPrevented, false); f.timers(); assert.match(f.summary.textContent, /Enviando 5 documentos/); assert.equal(f.stats().nativeSubmits, 1); });
check("one byte above the 200 MB batch stops before original locks without clearing files", () => { const files = Array.from({length: 5}, (_, index) => ({name: `document-${index}.pdf`, size: 40 * MB + (index === 4 ? 1 : 0)})), f = fixture({files}); assert.equal(f.submit(() => { f.form.dataset.submitting = "true"; }).defaultPrevented, true); assert.equal(f.stats().originalListeners, 0); assert.equal(f.form.dataset.submitting, undefined); assert.equal(f.form.dataset.draft, "datos conservados"); assert.equal(f.input.files, files); assert.equal(f.input.disabled, false); assert.equal(f.document.activeElement, f.warning()); assert.match(f.warning().textContent, /máximo de 200 MB.*1 byte/); });
check("aggregate includes other enabled named file controls at the 200 MB boundary", () => { const files = Array.from({length: 4}, (_, index) => ({name: `document-${index}.pdf`, size: 40 * MB})); const f = fixture({files, extra: {files: [{name: "other.pdf", size: 40 * MB + 1}]}}); assert.equal(f.submit().defaultPrevented, true); assert.match(f.summary.textContent, /5 documentos/); });
check("twenty ten-MB consent-size documents fit the same 200 MB aggregate", () => { const files = Array.from({length: 20}, (_, index) => ({name: `consent-${index}.pdf`, size: 10 * MB})), f = fixture({files}); assert.equal(f.submit().defaultPrevented, false); assert.match(f.summary.textContent, /20 documentos seleccionados.*200[.,]00 MB de 200 MB/); });
check("disabled, disabled-fieldset and nameless controls are omitted", () => { for (const config of [{disabled: true}, {fieldsetDisabled: true}, {name: ""}]) { const f = fixture({files: [{name: "a.pdf", size: MB}], extra: {files: [{name: "ignored.pdf", size: LIMIT}], ...config}}); assert.equal(f.submit().defaultPrevented, false); } });
check("configured file count is preserved and zero is meaningful", () => { for (const [maxFiles, count, blocked] of [[2, 2, false], [2, 3, true], [0, 1, true]]) { const files = Array.from({length: count}, (_, i) => ({name: i + ".pdf", size: 1})), f = fixture({files, maxFiles}); assert.equal(f.submit().defaultPrevented, blocked); assert.equal(f.input.files, files); if (blocked) assert.match(f.warning().textContent, new RegExp("máximo " + maxFiles)); } });
check("None does not invent a count limit; display list is bounded only visually", () => { const f = fixture({files: Array.from({length: 102}, (_, i) => ({name: i + ".pdf", size: 1})), maxFiles: null}); assert.equal(f.submit().defaultPrevented, false); assert.equal(f.list().children.length, 101); assert.match(f.list().children[100].textContent, /primeros 100/); });
check("PDF, images and Word remain the canonical form's type decision", () => { for (const name of ["a.pdf", "b.jpg", "c.docx", "d.doc"]) assert.equal(fixture({files: [{name, size: 1}]}).submit().defaultPrevented, false); });
check("unsafe names are only text, not inserted HTML", () => { const name = '<img src=x onerror="bad()">.pdf', f = fixture({files: [{name, size: 1}]}); assert.match(f.list().children[0].textContent, /<img/); assert.equal(f.list().children[0].children.length, 0); });
check("unknown and invalid sizes fail closed without reading file bytes", () => { for (const size of [-1, NaN, Infinity, "10", Number.MAX_SAFE_INTEGER + 1]) { const f = fixture({files: [{name: "bad.pdf", size, get arrayBuffer() { throw Error("No content reads"); }}]}); assert.equal(f.submit().defaultPrevented, true); assert.match(f.warning().textContent, /No se pudo comprobar/); } });
check("cancelled prior review allows its legitimate next submit even before timers run", () => { const f = fixture({files: [{name: "a.pdf", size: 1}]}); const review = f.submit(event => event.preventDefault()); assert.equal(review.defaultPrevented, true); const save = f.submit(); assert.equal(save.defaultPrevented, false); f.timers(); assert.equal(f.stats().nativeSubmits, 1); assert.match(f.summary.textContent, /Enviando/); });
check("native-style cancellation after window callback does not leave sending state", () => { const f = fixture({files: [{name: "a.pdf", size: 1}]}); f.submit(event => event.preventDefault()); f.timers(); assert.doesNotMatch(f.summary.textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); });
check("real in-flight submit blocks duplicates without changing its event", () => { const f = fixture({files: [{name: "a.pdf", size: 1}]}); const first = f.submit(), duplicate = f.submit(); assert.equal(first.defaultPrevented, false); assert.equal(duplicate.defaultPrevented, true); assert.equal(f.stats().nativeSubmits, 1); });
check("editing selection never unlocks an actual in-flight send", () => { const f = fixture({files: [{name: "a.pdf", size: 1}]}); f.submit(); f.input.files = [{name: "b.pdf", size: 2}]; f.change(); assert.equal(f.submit().defaultPrevented, true); });
check("a validation error clears with a corrected selection, preserving draft", () => { const f = fixture({files: [{name: "a.pdf", size: LIMIT + 1}]}); f.submit(); f.input.files = [{name: "b.pdf", size: 1}]; f.change(); assert.equal(f.warning().hidden, true); assert.equal(f.form.dataset.draft, "datos conservados"); assert.equal(f.submit().defaultPrevented, false); });
check("explicit clear action removes selection but leaves form data", () => { const f = fixture({files: [{name: "a.pdf", size: 1}]}); f.clearFiles(); assert.equal(f.input.files.length, 0); assert.equal(f.form.dataset.draft, "datos conservados"); assert.match(f.summary.textContent, /Puede seleccionar varios documentos/); });
check("pageshow and explicit submit failure release only local lock", () => { for (const kind of ["pageshow", "clinical:submit-failed"]) { const files = [{name: "a.pdf", size: 1}], f = fixture({files}); f.submit(); f.timers(); if (kind === "pageshow") f.emit(kind); else f.form.fire(kind); assert.equal(f.input.files, files); assert.doesNotMatch(f.summary.textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); } });
check("other forms are not captured and no-file submits retain original behavior", () => { const f = fixture(); assert.equal(f.submit().defaultPrevented, false); assert.equal(f.submit().defaultPrevented, false); assert.equal(f.submit(null, {}).defaultPrevented, false); });
check("two multiple media pickers keep local counts and exactly one combined summary and guard", () => {
  const images = [{name: "one.jpg", size: 5 * MB}, {name: "two.jpg", size: 5 * MB}], videos = [{name: "one.mp4", size: 80 * MB}, {name: "two.mov", size: 100 * MB}];
  const f = fixture({media: true, files: images, videos});
  assert.equal(f.input.multiple, true); assert.equal(f.other.multiple, true); assert.equal(f.listeners(), 1);
  assert.match(f.primaryState.summary.textContent, /2 fotos seleccionadas/); assert.match(f.secondaryState.summary.textContent, /2 videos seleccionados/);
  assert.match(f.summary.textContent, /4 archivos seleccionados.*190[.,]00 MB/); assert.equal(f.list().children.length, 4);
  assert.equal(f.input.files, images); assert.equal(f.other.files, videos); assert.equal(f.submit().defaultPrevented, false);
});
check("media kind can be inferred from the original imagen and video controls", () => {
  const f = fixture({media: true, inferMedia: true, files: [{name: "one.jpg", size: 1}], videos: [{name: "two.mov", size: 1}]});
  assert.match(f.summary.textContent, /2 archivos seleccionados/); assert.match(f.details().children[0].textContent, /fotos y videos/); assert.equal(f.listeners(), 1);
});
check("mixed media exact200 passes and one extra byte is blocked across both pickers", () => {
  const images = Array.from({length: 8}, (_, index) => ({name: index + ".jpg", size: 10 * MB}));
  const videos = [{name: "one.mp4", size: 60 * MB}, {name: "two.mov", size: 60 * MB}];
  const exact = fixture({media: true, files: images, videos}); assert.equal(exact.submit().defaultPrevented, false); assert.match(exact.summary.textContent, /10 archivos.*200[.,]00 MB/);
  const exceededVideos = [{...videos[0]}, {...videos[1], size: 60 * MB + 1}], exceeded = fixture({media: true, files: images, videos: exceededVideos});
  assert.equal(exceeded.submit().defaultPrevented, true); assert.equal(exceeded.stats().originalListeners, 0);
  assert.equal(exceeded.input.files, images); assert.equal(exceeded.other.files, exceededVideos); assert.equal(exceeded.form.dataset.draft, "datos conservados");
  assert.match(exceeded.warning().textContent, /200 MB.*1 byte/);
});
check("clearing one picker preserves the other selection and updates the single aggregate", () => {
  const images = [{name: "one.jpg", size: 5 * MB}, {name: "two.jpg", size: 5 * MB}], videos = [{name: "one.mov", size: 100 * MB}];
  const f = fixture({media: true, files: images, videos}); f.clearFiles();
  assert.equal(f.input.files.length, 0); assert.equal(f.other.files, videos); assert.equal(f.primaryState.status.hidden, true);
  assert.match(f.secondaryState.summary.textContent, /one.mov/); assert.match(f.summary.textContent, /1 archivo seleccionado.*100[.,]00 MB/); assert.equal(f.list().children.length, 1);
  f.clearVideos(); assert.equal(f.other.files.length, 0); assert.equal(f.secondaryState.status.hidden, true); assert.match(f.summary.textContent, /Máximo 200 MB entre ambos selectores/); assert.equal(f.form.dataset.draft, "datos conservados");
});
check("Django count is enforced once across image and video controls, not separately", () => {
  const images = [{name: "one.jpg", size: 1}, {name: "two.jpg", size: 1}], videos = [{name: "one.mp4", size: 1}, {name: "two.mov", size: 1}];
  const f = fixture({media: true, files: images, videos, maxFiles: 3}); assert.equal(f.submit().defaultPrevented, true); assert.match(f.warning().textContent, /máximo 3 archivos.*Seleccionó 4/); assert.equal(f.listeners(), 1);
  assert.equal(f.input.files, images); assert.equal(f.other.files, videos);
});
check("unknown video size fails closed and retains both native FileLists", () => {
  const images = [{name: "one.jpg", size: 1}], videos = [{name: "video.mov", size: NaN, get arrayBuffer() { throw Error("Forbidden read"); }}];
  const f = fixture({media: true, files: images, videos}); assert.equal(f.submit().defaultPrevented, true);
  assert.match(f.warning().textContent, /No se pudo comprobar.*archivos/); assert.equal(f.input.files, images); assert.equal(f.other.files, videos);
});
check("media cancelled preflight uses macrotask reset and does not double-install the guard", () => {
  const f = fixture({media: true, files: [{name: "one.jpg", size: 1}], videos: [{name: "two.mov", size: 1}]});
  f.rerun(); assert.equal(f.listeners(), 1); assert.equal(f.submit(event => event.preventDefault()).defaultPrevented, true);
  assert.equal(f.submit().defaultPrevented, false); f.timers(); assert.equal(f.stats().nativeSubmits, 1); assert.match(f.summary.textContent, /Enviando 2 archivos/);
  assert.equal(f.submit().defaultPrevented, true);
});
check("media form reset clears local and combined summaries after the native reset", () => {
  const f = fixture({media: true, files: [{name: "one.jpg", size: 1}], videos: [{name: "two.mov", size: 1}]});
  f.submit(); f.input.files = []; f.other.files = []; f.form.fire("reset"); f.timers();
  assert.equal(f.primaryState.status.hidden, true); assert.equal(f.secondaryState.status.hidden, true); assert.match(f.summary.textContent, /Máximo 200 MB entre ambos selectores/);
  assert.equal(f.submit().defaultPrevented, false); assert.equal(f.form.dataset.draft, "datos conservados");
});
check("guard has no AJAX, file reader, storage, retry or automatic submit", () => { const guard = source.slice(source.indexOf("  const maxBytes =")); assert.ok(!/fetch\(|XMLHttpRequest|FileReader|createObjectURL|\.arrayBuffer\(|localStorage|sessionStorage|requestSubmit\(|\.submit\(|Promise\.resolve/.test(guard)); });
console.log(`${checks} annex-upload UI checks passed.`);
