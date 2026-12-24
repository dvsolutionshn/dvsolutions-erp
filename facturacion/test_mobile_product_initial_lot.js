"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "static/facturacion/mobile_product_initial_lot.js"), "utf8");
let checks = 0;
function fixture(options = {}) {
  const events = {};
  function node() { return { dataset: {}, hidden: false, disabled: false, required: false, checked: false, attrs: {}, handlers: {}, value: "", setAttribute(name, value) { this.attrs[name] = value; }, removeAttribute(name) { delete this.attrs[name]; }, addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }, fire(name) { (this.handlers[name] || []).forEach(fn => fn({ target: this })); } }; }
  const form = node(), card = node(), mode = node(), fields = node(), status = node(), type = node(), inventory = node();
  form.dataset.operationCaption = "Guardar datos originales.";
  type.value = options.service ? "servicio" : "producto";
  mode.checked = Boolean(options.selected);
  mode.disabled = Boolean(options.modeDisabled);
  inventory.checked = options.inventory !== false;
  const lot = [
    ["numero_lote", "NUEVO-LOTE", true], ["bodega", "2", true], ["cantidad", "7.25", true],
    ["fecha_vencimiento", "2028-08-31", false], ["fecha_vencimiento_rapida", "ago-28", false],
    ["proveedor", "", false], ["observacion", "Borrador lote", false], ["costo_unitario", "12.50", false],
    ["etapa_solicitud", "token-sintetico", false],
  ].map(([name, value, required]) => { const control = node(), wrapper = node(); control.name = "initial_lot-" + name; control.value = value; control.wrapper = name === "etapa_solicitud" ? null : wrapper; wrapper.dataset.initialLotRequired = required ? "1" : "0"; control.closest = () => control.wrapper; return control; });
  const legacy = [["lote_inicial", "LEGACY-LOT"], ["vencimiento_lote_inicial", "2030-01-01"], ["stock_bodega_1", "5.00"], ["stock_bodega_2", "0.00"]].map(([name, value]) => { const wrapper = node(), control = node(); wrapper.dataset.operationField = name; control.name = name; control.value = value; control.required = name === "stock_bodega_1"; wrapper.querySelectorAll = () => [control]; wrapper.control = control; return wrapper; });
  if (options.disabledFields) { lot[0].disabled = true; legacy[2].control.disabled = true; legacy[3].hidden = true; }
  const productName = { name: "nombre", value: "Borrador producto", disabled: false }, barcode = { name: "codigo", value: "0012345678905", disabled: false };
  form.querySelector = selector => ({ "[data-product-initial-lot]": options.noCard ? null : card, '[name="tipo_item"]': type, '[name="controla_inventario"]': inventory })[selector] || null;
  form.querySelectorAll = () => legacy;
  card.querySelector = selector => ({ '[name="app_initial_lot"]': mode, "[data-initial-lot-fields]": fields, "[data-initial-lot-status]": status })[selector] || null;
  card.querySelectorAll = () => lot;
  const context = vm.createContext({ document: { getElementById: () => options.noForm ? null : form }, window: { addEventListener(name, fn) { (events[name] ||= []).push(fn); } }, console });
  function run() { vm.runInContext(source, context, { filename: "mobile_product_initial_lot.js" }); }
  run();
  return { form, card, mode, fields, status, type, inventory, lot, legacy, productName, barcode, run, emit(name) { (events[name] || []).forEach(fn => fn()); }, submittedLot: () => Object.fromEntries(lot.filter(control => !control.disabled).map(control => [control.name, control.value])), submittedLegacy: () => Object.fromEntries(legacy.filter(wrapper => !wrapper.control.disabled).map(wrapper => [wrapper.control.name, wrapper.control.value])) };
}
function check(name, run) { run(); checks += 1; console.log("PASS " + name); }
check("unrelated screens and missing optional card are untouched", () => { for (const options of [{ noForm: true }, { noCard: true }]) { const f = fixture(options); assert.equal(f.lot[0].disabled, false); assert.equal(f.form.dataset.initialLotEnabled, undefined); } });
check("catalog-only starts with prefixed controls disabled without erasing drafts", () => { const f = fixture(); assert.equal(f.mode.checked, false); assert.equal(f.fields.hidden, true); assert.deepEqual(f.submittedLot(), {}); assert.ok(f.lot.every(control => !control.required)); assert.equal(f.lot[0].value, "NUEVO-LOTE"); assert.equal(f.legacy[2].control.value, "5.00"); assert.equal(Object.keys(f.submittedLegacy()).length, 4); assert.equal(f.form.dataset.operationCaption, "Guardar datos originales."); });
check("selecting first lot enables only its required fields and omits legacy stock", () => { const f = fixture(); f.mode.checked = true; f.mode.fire("change"); assert.equal(f.fields.hidden, false); assert.equal(f.form.dataset.initialLotEnabled, "1"); assert.equal(f.mode.attrs["aria-expanded"], "true"); assert.ok(f.lot.slice(0, 3).every(control => control.required && !control.disabled)); assert.ok(f.lot.slice(3).every(control => !control.required && !control.disabled)); assert.deepEqual(f.submittedLegacy(), {}); assert.ok(f.legacy.every(wrapper => wrapper.hidden)); });
check("selected bound form restores lot values and validation visibility", () => { const f = fixture({ selected: true }); assert.equal(f.fields.hidden, false); assert.equal(f.lot[0].value, "NUEVO-LOTE"); assert.equal(f.lot[2].value, "7.25"); assert.equal(f.lot[3].value, "2028-08-31"); assert.equal(f.lot[4].value, "ago-28"); assert.equal(Object.keys(f.submittedLot()).length, 9); });
check("toggling back preserves both drafts and restores original controls", () => { const f = fixture({ selected: true }); f.lot[2].value = "999.25"; f.mode.checked = false; f.mode.fire("change"); assert.equal(f.fields.hidden, true); assert.equal(f.lot[2].value, "999.25"); assert.deepEqual(f.submittedLot(), {}); assert.equal(f.submittedLegacy().stock_bodega_1, "5.00"); assert.equal(f.legacy[2].control.required, true); f.mode.checked = true; f.mode.fire("change"); assert.equal(f.lot[2].value, "999.25"); });
check("switching to service cancels lot mode and hides the card without data loss", () => { const f = fixture({ selected: true }); f.type.value = "servicio"; f.type.fire("change"); assert.equal(f.mode.checked, false); assert.equal(f.mode.disabled, true); assert.equal(f.card.hidden, true); assert.deepEqual(f.submittedLot(), {}); assert.equal(f.lot[0].value, "NUEVO-LOTE"); assert.equal(f.lot[2].value, "7.25"); assert.equal(f.barcode.value, "0012345678905"); assert.equal(f.productName.value, "Borrador producto"); });
check("returning to physical product requires explicit opt-in again and reuses the lot draft", () => { const f = fixture({ selected: true }); f.type.value = "servicio"; f.type.fire("change"); f.type.value = "producto"; f.type.fire("change"); assert.equal(f.card.hidden, false); assert.equal(f.mode.disabled, false); assert.equal(f.mode.checked, false); assert.equal(f.fields.hidden, true); f.mode.checked = true; f.mode.fire("change"); assert.equal(f.submittedLot()["initial_lot-numero_lote"], "NUEVO-LOTE"); });
check("server-bound service cannot leave first-lot native validation active", () => { const f = fixture({ selected: true, service: true }); assert.equal(f.card.hidden, true); assert.equal(f.mode.checked, false); assert.deepEqual(f.submittedLot(), {}); assert.ok(f.lot.every(control => !control.required)); });
check("inventory control is never silently enabled and its warning updates", () => { const f = fixture({ selected: true, inventory: false }); assert.equal(f.inventory.checked, false); assert.match(f.status.textContent, /Active «Controla inventario»/); f.inventory.checked = true; f.inventory.fire("change"); assert.match(f.status.textContent, /una sola vez/); });
check("hidden stage metadata follows mode but remains intact", () => { const f = fixture(); const stage = f.lot[8]; assert.equal(stage.disabled, true); assert.equal(stage.value, "token-sintetico"); f.mode.checked = true; f.mode.fire("change"); assert.equal(stage.disabled, false); assert.equal(f.submittedLot()["initial_lot-etapa_solicitud"], "token-sintetico"); });
check("original disabled controls and hidden wrappers are never granted or exposed", () => { const f = fixture({ selected: true, disabledFields: true }); assert.equal(f.lot[0].disabled, true); assert.equal(f.lot[0].required, false); f.mode.checked = false; f.mode.fire("change"); assert.equal(f.legacy[2].control.disabled, true); assert.equal(f.legacy[2].control.required, false); assert.equal(f.legacy[3].hidden, true); });
check("an unavailable mode remains disabled even if a checkbox value is injected", () => { const f = fixture({ selected: true, modeDisabled: true }); assert.equal(f.mode.disabled, true); assert.deepEqual(f.submittedLot(), {}); assert.equal(f.form.dataset.initialLotEnabled, "0"); });
check("back-forward restoration synchronizes type and preserves existing product data", () => { const f = fixture({ selected: true }); f.type.value = "servicio"; f.emit("pageshow"); assert.equal(f.card.hidden, true); assert.deepEqual(f.submittedLot(), {}); assert.equal(f.productName.value, "Borrador producto"); assert.equal(f.barcode.value, "0012345678905"); });
check("review caption is informative, reversible and never duplicated", () => { const f = fixture({ selected: true }); f.mode.fire("change"); f.emit("pageshow"); assert.equal((f.form.dataset.operationCaption.match(/primer lote/g) || []).length, 1); f.mode.checked = false; f.mode.fire("change"); assert.equal(f.form.dataset.operationCaption, "Guardar datos originales."); });
check("enhancement initializes once without network, storage or save operations", () => { const f = fixture(); const count = f.mode.handlers.change.length; f.run(); assert.equal(f.mode.handlers.change.length, count); assert.equal(f.card.dataset.initialLotReady, "1"); assert.ok(!/fetch\(|XMLHttpRequest|localStorage|sessionStorage|requestSubmit\(|\.submit\(/.test(source)); });
console.log(`${checks} initial-lot UI checks passed.`);
