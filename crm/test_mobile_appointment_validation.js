"use strict";
const assert = require("node:assert/strict"), fs = require("node:fs"), path = require("node:path");
const api = require("./static/crm/mobile_appointment_validation.js");
let count = 0;
function check(name, fn) { fn(); count++; console.log("PASS " + name); }
function input(name, value, type = "text", extras = {}) {
  return { name, value, type, tagName: "INPUT", disabled: false, matches() { return Boolean(this.fieldsetDisabled); }, ...extras };
}
const file = { name: "synthetic.mov", size: 500 * 1024 * 1024, type: "video/quicktime", lastModified: 1234,
  get arrayBuffer() { throw Error("Forbidden file read"); }, get text() { throw Error("Forbidden file read"); },
};
const review = extras => ({ version: 1, valid: true, errors: {}, labels: {}, aviso: null, ...extras });
const attempt = "a".repeat(32);
check("collects successful text fields without file bytes", () => {
  const value = api.snapshot({ elements: [input("patient", "synthetic"), input("fotos_cirugia", "", "file", { files: [file] })] });
  assert.deepEqual(value.pairs, [["patient", "synthetic"]]); assert.equal(value.files[0].size, 524288000);
  assert.equal(value.files[0].name, "synthetic.mov");
});
check("skips disabled, fieldset-disabled and nameless controls", () => {
  const value = api.snapshot({ elements: [input("", "secret"), input("disabled", "x", "text", { disabled: true }), input("fieldset", "x", "text", { fieldsetDisabled: true }), input("ok", "yes")] });
  assert.deepEqual(value.pairs, [["ok", "yes"]]);
});
check("skips unchecked checkboxes/radios and non-submitter buttons", () => {
  const submit = input("save", "1", "submit");
  const value = api.snapshot({ elements: [input("off", "x", "checkbox", { checked: false }), input("on", "yes", "checkbox", { checked: true }), input("radio", "x", "radio", { checked: false }), input("button", "x", "button"), submit] }, submit);
  assert.deepEqual(value.pairs, [["on", "yes"], ["save", "1"]]);
});
check("serializes select values using native successful option rules", () => {
  const select = input("service", "", "select-multiple", { tagName: "SELECT", options: [
    { selected: true, disabled: false, value: "1" }, { selected: true, disabled: true, value: "2" },
    { selected: false, disabled: false, value: "3" }, { selected: true, disabled: false, value: "4", parentElement: { tagName: "OPTGROUP", disabled: true } },
  ] });
  assert.deepEqual(api.snapshot({ elements: [select] }).pairs, [["service", "1"]]);
});
check("nonce and metadata transport controls cannot enter fingerprint", () => {
  const value = api.snapshot({ elements: [input("__mobile_appointment_attempt", attempt), input("__mobile_appointment_files", "ignored"), input("confirmar_citas_dia", "signed-token")] });
  assert.deepEqual(value.pairs, [["confirmar_citas_dia", "signed-token"]]);
});
check("all text edits including previously omitted surgery/payment fields change fingerprint", () => {
  for (const name of ["cirugia_detalle", "cirugia_hora_fin", "cirugia_periodo_fin", "pagada", "cortesia", "tipo_paciente", "detalles_agenda"]) {
    const control = input(name, "before"), form = { elements: [control] }, before = api.snapshot(form).fingerprint;
    control.value = "after"; assert.notEqual(api.snapshot(form).fingerprint, before, name);
  }
});
check("action, method and enctype changes invalidate the exact preflight fingerprint", () => {
  for (const key of ["action", "method", "enctype"]) {
    const form = { elements: [input("paciente", "1")], action: "https://synthetic.invalid/hospital_mia/dashboard/citas/app/", method: "post", enctype: "multipart/form-data" }, before = api.snapshot(form).fingerprint;
    form[key] += "changed"; assert.notEqual(api.snapshot(form).fingerprint, before, key);
  }
});
check("all file metadata edits change fingerprint without reading a file", () => {
  for (const property of ["name", "size", "type", "lastModified"]) {
    const current = { name: file.name, size: file.size, type: file.type, lastModified: file.lastModified }, control = input("fotos_cirugia", "", "file", { files: [current] }), form = { elements: [control] };
    const before = api.snapshot(form).fingerprint; current[property] = typeof current[property] === "number" ? current[property] + 1 : current[property] + "changed";
    assert.notEqual(api.snapshot(form).fingerprint, before, property);
  }
});
check("unsafe file sizes fail closed", () => {
  for (const size of [-1, NaN, Infinity, "100", Number.MAX_SAFE_INTEGER + 1]) assert.throws(() => api.snapshot({ elements: [input("fotos_cirugia", "", "file", { files: [{ name: file.name, size, type: file.type, lastModified: file.lastModified }] })] }));
});
check("valid review requires version and exact typed validation protocol", () => {
  assert.equal(api.reviewResponse(review()), true);
  for (const changed of [{ version: 2 }, { valid: "true" }, { errors: [] }, { labels: [] }, { aviso: {} }, { valid: false }]) assert.equal(api.reviewResponse(review(changed)), false);
});
check("canonical errors and signed same-day warnings are admitted", () => {
  assert.equal(api.reviewResponse(review({ valid: false, errors: { cirugia_detalle: ["Required"] }, labels: { cirugia_detalle: "Cirugía" } })), true);
  assert.equal(api.reviewResponse(review({ aviso: { token: "signed", citas: ["Synthetic appointment"] } })), true);
  assert.equal(api.reviewResponse(review({ errors: { field: ["Cannot be valid with errors"] } })), false);
});
check("empty, nontext and malformed errors are rejected", () => {
  for (const errors of [{ field: [] }, { field: [null] }, { field: "bad" }, { field: [""] }]) assert.equal(api.reviewResponse(review({ valid: false, errors })), false);
});
check("save response must correlate the exact 32hex attempt", () => {
  const saved = { version: 1, status: "saved", attempt, redirect: "/hospital_mia/agenda/app/" };
  assert.equal(api.saveResponse(saved, attempt), true);
  for (const changed of [{ attempt: "b".repeat(32) }, { version: 2 }, { status: "other" }, { redirect: null }]) assert.equal(api.saveResponse({ ...saved, ...changed }, attempt), false);
  assert.equal(api.saveResponse(saved, "not-a-nonce"), false);
});
check("iframe validation error is explicit and cannot be confused with a receipt", () => {
  const invalid = { version: 1, status: "invalid", attempt, errors: { __all__: ["Changed concurrently"] }, labels: {}, aviso: null };
  assert.equal(api.saveResponse(invalid, attempt), true);
  assert.equal(api.saveResponse({ ...invalid, errors: {} }, attempt), false);
});
check("redirect only accepts the same-origin app entry point", () => {
  const location = { href: "https://synthetic.invalid/hospital_mia/agenda/app/?vista=nueva", origin: "https://synthetic.invalid" }, action = location.href;
  assert.equal(api.safeRedirect("/hospital_mia/agenda/app/?fecha=2030-01-01#agenda-app", action, location), "https://synthetic.invalid/hospital_mia/agenda/app/?fecha=2030-01-01#agenda-app");
  for (const value of ["https://evil.invalid/", "//evil.invalid/", "/medical_spa/agenda/app/", "/hospital_mia/agenda/", "/hospital_mia/agenda/app/../", "javascript:alert(1)", "/\\evil.invalid/", "/hospital_mia/agenda/app/\n"]) assert.equal(api.safeRedirect(value, action, location), null, value);
});
check("source never reads binary, stores files or manually posts multipart file buffers", () => {
  const source = fs.readFileSync(path.join(__dirname, "static/crm/mobile_appointment_validation.js"), "utf8");
  assert.ok(!/FileReader|createObjectURL|\.arrayBuffer\(|localStorage|sessionStorage|XMLHttpRequest|sendBeacon|new FormData\(form\)|innerHTML/.test(source));
  assert.match(source, /X-Validar-Cita-App/); assert.match(source, /frame\.name/); assert.match(source, /clinical:submit-failed/);
});
console.log(`${count} appointment metadata/protocol checks passed. No large payload, network or clinical data.`);
