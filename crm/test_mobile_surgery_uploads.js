"use strict";
const assert = require("node:assert/strict"), fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "static/crm/mobile_surgery_uploads.js"), "utf8");
const MB = 1024 * 1024, LIMIT = 500 * MB;
const settle = () => new Promise(resolve => setTimeout(resolve, 0));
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
  const context = vm.createContext({ window, document, Promise, console, setTimeout });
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

// Opt-in integration tests use the private, unchanged review listener and trusted
// button activation. All network requests are fulfilled locally; only a 1-byte
// synthetic File is allocated. Large-size cases override metadata, not buffers.
async function browserChecks() {
  const playwright = require(process.env.SURGERY_PLAYWRIGHT_MODULE || "playwright");
  const privateRoot = path.join(__dirname, "../tmp/active_mobile_surgery_uploads");
  const reviewPath = process.env.SURGERY_PREFLIGHT_TEMPLATE || path.join(privateRoot, "crm/templates/crm/_aviso_citas_dia.html");
  const review = fs.readFileSync(reviewPath, "utf8").match(/<script>([\s\S]*?)<\/script>/)[1];
  const baselinePath = process.env.SURGERY_BASELINE_JS || path.join(privateRoot, "crm/static/crm/mobile_surgery_uploads.js");
  const baseline = fs.readFileSync(baselinePath, "utf8").replace("var MAX_BYTES = 200 *", "var MAX_BYTES = 500 *").replaceAll("200 MB", "500 MB");
  let browserCases = 0;
  for (const engine of (process.env.SURGERY_BROWSER_ENGINES || "chromium,webkit").split(",")) {
    const executablePath = process.env["SURGERY_" + engine.toUpperCase() + "_EXECUTABLE"];
    const browser = await playwright[engine].launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
    async function nativeCase(name, options, test) {
      const context = await browser.newContext({ serviceWorkers: "block" });
      const uploads = [], errors = [];
      try {
        await context.route("**/*", async route => {
          const request = route.request();
          assert.equal(request.url(), "https://synthetic.invalid/upload");
          assert.equal(request.method(), "POST");
          const body = request.postDataBuffer();
          uploads.push({ bytes: body.length, type: request.headers()["content-type"], body: body.toString() });
          assert.ok(body.length < 4096, "Only the tiny synthetic multipart may be serialized");
          await route.fulfill({ status: 200, contentType: "text/plain", body: "synthetic-ok" });
        });
        const page = await context.newPage();
        page.on("pageerror", error => errors.push(error.message));
        await page.setContent('<!doctype html><iframe hidden name="synthetic-sink"></iframe><form action="https://synthetic.invalid/upload" method="post" target="synthetic-sink" enctype="multipart/form-data"><input name="confirmar_citas_dia"><input name="paciente" value="synthetic"><input name="fecha_cita" value="2030-01-01"><input name="fotos_cirugia" type="file" multiple data-surgery-upload-max-bytes="524288000" data-surgery-upload-max-files="100"><dialog id="aviso-citas-dia"><ul></ul><button data-revisar type="button">Revisar</button><button data-continuar type="button">Continuar</button></dialog><button id="save" type="submit">Guardar</button></form>');
        await page.evaluate(options => {
          window.reviewCalls = 0;
          window.reviewFileEntries = [];
          window.submitTrace = [];
          window.cancelOtherValidator = Boolean(options.validator);
          window.fetch = async (_url, request) => {
            reviewCalls++;
            reviewFileEntries.push([...request.body.values()].filter(value => value instanceof File).length);
            assertSyntheticReview(request);
            if (options.response === "pending") return new Promise(() => {});
            // A real fetch settles in a later task, not between native dispatch
            // listeners as an already-resolved in-memory promise would.
            await new Promise(resolve => setTimeout(resolve, options.fast ? 0 : 10));
            if (options.response === "reject") throw Error("Synthetic offline review");
            return { ok: options.response !== "error", redirected: false, json: async () => ({ aviso: options.warning ? { citas: ["Cita sintética"], token: "synthetic-token" } : null }) };
          };
          function assertSyntheticReview(request) {
            if (request.headers["X-Revisar-Citas"] !== "1" || reviewFileEntries.at(-1) !== 0) throw Error("Review must not send files");
          }
          window.addEventListener("submit", event => submitTrace.push({ phase: "window", trusted: event.isTrusted }), true);
        }, options);
        if (!options.noReview) await page.addScriptTag({ content: review });
        if (options.guard !== "none") await page.addScriptTag({ content: options.guard === "baseline" ? baseline : source });
        await page.evaluate(() => {
          document.querySelector("form").addEventListener("submit", event => {
            submitTrace.push({ phase: "form", trusted: event.isTrusted });
            if (cancelOtherValidator) event.preventDefault();
          });
        });
        if (!options.noFiles) await page.locator('input[type="file"]').setInputFiles({ name: options.pdf ? "synthetic.pdf" : "synthetic.jpg", mimeType: options.pdf ? "application/pdf" : "image/jpeg", buffer: Buffer.from("x") });
        if (options.metadata) await page.evaluate(metadata => {
          Object.defineProperty(document.querySelector('input[type="file"]'), "files", { configurable: true, value: Array.from({ length: metadata.count || 1 }, (_, index) => ({ name: "synthetic-" + index + ".jpg", type: "image/jpeg", size: metadata.size })) });
          document.querySelector('input[type="file"]').dispatchEvent(new Event("change", { bubbles: true }));
        }, options.metadata);
        const state = () => page.evaluate(() => ({
          reviewCalls, reviewFileEntries, submitTrace,
          sending: /Enviando/.test(document.querySelector("[data-mobile-surgery-upload-summary]")?.textContent || ""),
          selected: document.querySelector('input[type="file"]').files.length,
          warning: document.querySelector("[data-mobile-surgery-upload-error]")?.textContent || "",
        }));
        const click = async () => { await page.locator("#save").click(); await page.waitForTimeout(60); };
        await test({ page, uploads, state, click });
        assert.deepEqual(errors, []);
        browserCases++;
        console.log("PASS native " + engine + " " + name);
      } finally { await context.close(); }
    }
    try {
      await nativeCase("control: unchanged old guard reproduces review deadlock", { guard: "baseline" }, async ({ uploads, state, click }) => { await click(); const result = await state(); assert.equal(result.reviewCalls, 1); assert.equal(uploads.length, 0); assert.equal(result.sending, true); assert.equal(result.submitTrace.filter(item => item.phase === "form").length, 0); });
      await nativeCase("control: without guard a native review submits once", { guard: "none" }, async ({ uploads, state, click }) => { await click(); assert.equal(uploads.length, 1); assert.deepEqual((await state()).reviewFileEntries, [0]); });
      await nativeCase("fixed: native button and async HTTP200 review submit once", {}, async ({ uploads, state, click }) => { await click(); const result = await state(); assert.equal(uploads.length, 1); assert.equal(result.reviewCalls, 1); assert.deepEqual(result.reviewFileEntries, [0]); assert.ok(result.submitTrace.every(item => item.trusted)); assert.equal(result.selected, 1); assert.match(uploads[0].type, /^multipart\/form-data/); assert.match(uploads[0].body, /filename="synthetic.jpg"/); });
      await nativeCase("fixed: native form without private review submits once and blocks duplicate", { noReview: true }, async ({ uploads, state, click }) => { await click(); await click(); assert.equal(uploads.length, 1); assert.equal((await state()).reviewCalls, 0); });
      await nativeCase("fixed: fast asynchronous review is not blocked by an older callback", { fast: true }, async ({ uploads, click }) => { await click(); await click(); assert.equal(uploads.length, 1); });
      await nativeCase("fixed: warning stays idle until deliberate confirmation", { warning: true }, async ({ page, uploads, state, click }) => { await click(); assert.equal(await page.locator("dialog").evaluate(node => node.open), true); assert.equal((await state()).sending, false); assert.equal(uploads.length, 0); await page.locator("[data-continuar]").click(); await page.waitForTimeout(60); assert.equal(uploads.length, 1); assert.equal((await state()).selected, 1); });
      await nativeCase("fixed: canceling warning preserves selection and allows deliberate retry", { warning: true }, async ({ page, uploads, state, click }) => { await click(); await page.locator("[data-revisar]").click(); assert.equal(uploads.length, 0); assert.equal((await state()).sending, false); assert.equal((await state()).selected, 1); await click(); assert.equal((await state()).reviewCalls, 2); await page.locator("[data-continuar]").click(); await page.waitForTimeout(60); assert.equal(uploads.length, 1); });
      await nativeCase("fixed: unresolved review never shows sending or issues another review", { response: "pending" }, async ({ uploads, state, click }) => { await click(); await click(); const result = await state(); assert.equal(result.reviewCalls, 1); assert.equal(uploads.length, 0); assert.equal(result.sending, false); assert.equal(result.selected, 1); });
      await nativeCase("fixed: original HTTP error fallback permits exactly one save", { response: "error" }, async ({ uploads, click }) => { await click(); assert.equal(uploads.length, 1); });
      await nativeCase("fixed: original network rejection fallback permits exactly one save", { response: "reject" }, async ({ uploads, click }) => { await click(); assert.equal(uploads.length, 1); });
      await nativeCase("fixed: empty file selection retains original review flow", { noFiles: true }, async ({ uploads, state, click }) => { await click(); assert.equal(uploads.length, 1); assert.equal((await state()).sending, false); assert.equal((await state()).selected, 0); });
      await nativeCase("fixed: later validator cancels save and allows manual retry", { validator: true }, async ({ page, uploads, state, click }) => { await click(); assert.equal(uploads.length, 0); assert.equal((await state()).sending, false); await page.evaluate(() => { cancelOtherValidator = false; }); await click(); assert.equal(uploads.length, 1); });
      await nativeCase("fixed: authentic save blocks another native button click", {}, async ({ uploads, state, click }) => { await click(); await click(); assert.equal(uploads.length, 1); assert.equal((await state()).reviewCalls, 1); });
      await nativeCase("fixed: exact500MiB metadata uses only a1byte actual File", { metadata: { size: LIMIT } }, async ({ uploads, click }) => { await click(); assert.equal(uploads.length, 1); assert.ok(uploads[0].bytes < 4096); });
      await nativeCase("fixed:500MiBplus1byte stops before review with files retained", { metadata: { size: LIMIT + 1 } }, async ({ uploads, state, click }) => { await click(); const result = await state(); assert.equal(uploads.length, 0); assert.equal(result.reviewCalls, 0); assert.equal(result.selected, 1); assert.match(result.warning, /500 MB.*1 byte/); });
      await nativeCase("fixed: configured count101 stops before review", { metadata: { count: 101, size: 1 } }, async ({ uploads, state, click }) => { await click(); const result = await state(); assert.equal(uploads.length, 0); assert.equal(result.reviewCalls, 0); assert.equal(result.selected, 101); assert.match(result.warning, /máximo 100 archivos.*101/); });
      await nativeCase("fixed: incompatible file stops before review", { pdf: true }, async ({ uploads, state, click }) => { await click(); assert.equal(uploads.length, 0); assert.equal((await state()).reviewCalls, 0); assert.match((await state()).warning, /foto o video compatible/); });
    } finally { await browser.close(); }
  }
  console.log(`${browserCases} trusted native-button integration checks passed; no external network or clinical data.`);
}

(async () => {
  await check("unmarked forms are untouched", () => { const f = fixture({ noMarker: true }); assert.equal(f.note(), undefined); assert.equal(f.submit().defaultPrevented, false); });
  await check("unknown policy marker is not installed", () => { const f = fixture({ marker: "999999999" }); assert.equal(f.note(), undefined); });
  await check("install waits for DOM when the deferred script is loaded early", () => { const f = fixture({ loading: true }); assert.equal(f.note(), undefined); f.ready(); assert.ok(f.note()); f.ready(); assert.equal(f.form.children.length, 1); });
  await check("selection metadata never submits or starts reading file content", () => { const file = { name: "synthetic.jpg", size: MB, get arrayBuffer() { throw Error("No reads"); }, get text() { throw Error("No reads"); } }; const f = fixture({ files: [file] }); assert.match(f.summary().textContent, /1 archivo seleccionado.*1,00 MB/); assert.equal(f.stats().nativeSubmits, 0); assert.equal(f.progress().value, MB); });
  await check("500 binary MB inclusive allows the original native submit", async () => { const f = fixture({ files: [{ name: "a.mov", size: 450 * MB }, { name: "b.jpg", size: 50 * MB }] }); const event = f.submit(); await settle(); assert.equal(event.defaultPrevented, false); assert.equal(f.stats().nativeSubmits, 1); assert.equal(f.progress().value, undefined); assert.match(f.summary().textContent, /Enviando 2 archivos.*500,00 MB/); });
  await check("one byte above limit stops before original submitting locks and retains FileList", () => { const files = [{ name: "a.mov", size: LIMIT + 1 }], f = fixture({ files }); const event = f.submit(f.form, () => { f.form.dataset.submitting = "true"; }); assert.equal(event.defaultPrevented, true); assert.equal(event.stopped, true); assert.equal(f.form.dataset.submitting, undefined); assert.equal(f.input.files, files); assert.equal(f.input.disabled, false); assert.equal(f.stats().originalListeners, 0); assert.equal(f.document.activeElement, f.warning()); assert.match(f.warning().textContent, /1 byte/); });
  await check("aggregate counts other enabled file controls in the same form", () => { const f = fixture({ files: [{ name: "surgery.mov", size: 450 * MB }], extra: { files: [{ name: "other.jpg", size: 51 * MB }] } }); assert.equal(f.submit().defaultPrevented, true); assert.match(f.summary().textContent, /2 archivos seleccionados.*501,00 MB/); });
  await check("disabled and disabled-fieldset file controls are omitted", () => { for (const extra of [{ disabled: true }, { fieldsetDisabled: true }]) { const f = fixture({ files: [{ name: "ok.mov", size: LIMIT }], extra: { files: [{ name: "disabled.mov", size: LIMIT }], ...extra } }); assert.equal(f.submit().defaultPrevented, false); } });
  await check("nameless controls are omitted like native form serialization", () => { const f = fixture({ files: [{ name: "ok.jpg", size: MB }], extra: { name: "", files: [{ name: "unused.mov", size: LIMIT }] } }); assert.equal(f.submit().defaultPrevented, false); });
  await check("files outside the marked form cannot affect its policy", () => { const f = fixture({ files: [{ name: "big.mov", size: LIMIT + 1 }] }); const foreign = { elements: [{ type: "file", files: [{ name: "foreign", size: LIMIT * 4 }] }] }; assert.equal(f.submit(foreign).defaultPrevented, false); });
  await check("UI does not invent a smaller per-file limit", () => { const f = fixture({ files: [{ name: "large.mov", type: "video/quicktime", size: 499 * MB }] }); assert.equal(f.submit().defaultPrevented, false); });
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
  await check("canceled review permits a legitimate resubmit before deferred callbacks run", async () => { const files = [{ name: "a.jpg", size: 1 }], f = fixture({ files }); const review = f.submit(f.form, event => event.preventDefault()); const save = f.submit(); assert.equal(review.defaultPrevented, true); assert.equal(save.defaultPrevented, false); assert.equal(f.input.files, files); await settle(); assert.match(f.summary().textContent, /Enviando/); assert.equal(f.stats().nativeSubmits, 1); });
  await check("obsolete canceled-review callback cannot unlock a newer authentic submit", async () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); f.submit(f.form, event => event.preventDefault()); f.submit(); await settle(); assert.equal(f.submit().defaultPrevented, true); assert.equal(f.stats().nativeSubmits, 1); });
  await check("synchronous nested requestSubmit equivalent after cancel is not a duplicate", async () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); let save; f.submit(f.form, event => { event.preventDefault(); save = f.submit(); }); await settle(); assert.equal(save.defaultPrevented, false); assert.equal(f.stats().nativeSubmits, 1); assert.equal(f.submit().defaultPrevented, true); });
  await check("sending text waits for completed dispatch rather than an intervening microtask", async () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); f.submit(f.form, event => event.preventDefault()); await Promise.resolve(); assert.doesNotMatch(f.summary().textContent, /Enviando/); await settle(); assert.doesNotMatch(f.summary().textContent, /Enviando/); });
  await check("pageshow resets only this UI state and allows deliberate retry", async () => { const files = [{ name: "a.jpg", size: MB }], f = fixture({ files }); f.submit(); await settle(); f.emit("pageshow"); assert.equal(f.input.files, files); assert.equal(f.progress().value, MB); assert.doesNotMatch(f.summary().textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); });
  await check("explicit same-form save validation failure preserves files and releases only its upload guard", async () => { const files = [{ name: "kept.jpg", size: MB }], f = fixture({ files }); f.form.dataset.patientDraft = "kept"; f.submit(); await settle(); f.form.fire("clinical:submit-failed"); assert.equal(f.input.files, files); assert.equal(f.form.dataset.patientDraft, "kept"); assert.doesNotMatch(f.summary().textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); });
  await check("child form failure cannot unlock an actual parent upload", async () => { const f = fixture({ files: [{ name: "kept.jpg", size: MB }] }); f.submit(); await settle(); f.form.fire("clinical:submit-failed", {}); assert.equal(f.submit().defaultPrevented, true); assert.equal(f.stats().nativeSubmits, 1); });
  await check("old upload callback cannot unlock a newer retry after explicit failure", async () => { const f = fixture({ files: [{ name: "kept.jpg", size: MB }] }); f.submit(); f.form.fire("clinical:submit-failed"); assert.equal(f.submit().defaultPrevented, false); await settle(); assert.equal(f.submit().defaultPrevented, true); assert.equal(f.stats().nativeSubmits, 2); });
  await check("no-file appointments retain original behavior without upload progress", async () => { const f = fixture(); f.submit(); f.submit(); await settle(); assert.equal(f.stats().nativeSubmits, 2); assert.doesNotMatch(f.summary().textContent, /Enviando/); });
  await check("form reset clears only local sending state after native reset", async () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); f.submit(); await settle(); f.input.files = []; f.form.fire("reset"); await settle(); assert.match(f.summary().textContent, /Puede seleccionar/); assert.equal(f.progress().value, 0); });
  await check("pageshow before a pending callback prevents stale sending state", async () => { const f = fixture({ files: [{ name: "a.jpg", size: 1 }] }); f.submit(); f.emit("pageshow"); await settle(); assert.doesNotMatch(f.summary().textContent, /Enviando/); assert.equal(f.submit().defaultPrevented, false); });
  await check("malformed configured count is not converted into a new count restriction", () => { for (const maxFiles of ["-1", "abc", "1.5", "9007199254740992"]) { const f = fixture({ files: [{ name: "a.jpg", size: 1 }, { name: "b.jpg", size: 1 }], maxFiles }); assert.equal(f.submit().defaultPrevented, false); } });
  await check("UI consistently announces the 500 MiB aggregate policy", () => { const f = fixture(); assert.match(f.summary().textContent, /Máximo 500 MB/); f.input.files = [{ name: "a.mov", size: LIMIT + 1 }]; f.change(); assert.match(f.summary().textContent, /de 500 MB/); assert.match(f.warning().textContent, /límite total de 500 MB/); assert.ok(!/200 MB|209715200/.test(source)); });
  await check("implementation has no upload, storage, preview, file reader or retry API", () => { assert.ok(!/fetch\(|XMLHttpRequest|sendBeacon|FileReader|createObjectURL|\.arrayBuffer\(|localStorage|sessionStorage|requestSubmit\(|\.submit\(/.test(source)); });
  console.log(`${checks} surgery-upload UI checks passed.`);
  if (process.argv.includes("--browser")) await browserChecks();
})().catch(error => { console.error(error.message); process.exitCode = 1; });
