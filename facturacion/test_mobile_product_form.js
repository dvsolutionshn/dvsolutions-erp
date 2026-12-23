/* Pure presentation regression checks. No browser, transport or saved data. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, 'static/facturacion/mobile_product_form.js'), 'utf8');
function target(values = {}) {
  const listeners = {};
  return Object.assign({
    addEventListener(name, callback) { (listeners[name] ||= []).push(callback); },
    emit(name) { for (const listener of listeners[name] || []) listener({target: this}); },
  }, values);
}
function fixture({kind = 'producto', unitValue = 'caja', error = false, present = true} = {}) {
  const type = target({value: kind});
  const unit = target({value: unitValue, disabled: false, required: true});
  const row = {hidden: false, querySelector: () => error ? {} : null};
  const form = {querySelector: selector => ({
    '[name="tipo_item"]': type, '[name="unidad_medida"]': unit,
    '[data-operation-field="unidad_medida"]': row,
  })[selector]};
  const win = target();
  vm.runInNewContext(source, {document: {getElementById: () => present ? form : null}, window: win});
  return {type, unit, row, win};
}
const cases = {
  'products show the original unit'() { assert.equal(fixture().row.hidden, false); },
  'services hide but submit the original required unit'() {
    const f = fixture({kind: 'servicio', unitValue: 'hora'});
    assert.equal(f.row.hidden, true); assert.equal(f.unit.value, 'hora');
    assert.equal(f.unit.disabled, false); assert.equal(f.unit.required, true);
  },
  'switching repeatedly preserves prior selection'() {
    const f = fixture();
    for (let n = 0; n < 5; n++) {
      f.type.value = 'servicio'; f.type.emit('change'); assert.equal(f.row.hidden, true);
      f.type.value = 'producto'; f.type.emit('change'); assert.equal(f.row.hidden, false);
      assert.equal(f.unit.value, 'caja'); assert.equal(f.unit.disabled, false);
    }
  },
  'server errors remain visible for correction'() {
    assert.equal(fixture({kind: 'servicio', error: true}).row.hidden, false);
  },
  'an empty required unit is never hidden'() {
    assert.equal(fixture({kind: 'servicio', unitValue: ''}).row.hidden, false);
  },
  'native validation reveals the unit until corrected'() {
    const f = fixture({kind: 'servicio'});
    f.unit.emit('invalid'); assert.equal(f.row.hidden, false);
    f.unit.emit('change'); assert.equal(f.row.hidden, true);
  },
  'back-forward cache restoration synchronizes display'() {
    const f = fixture(); f.type.value = 'servicio'; f.win.emit('pageshow');
    assert.equal(f.row.hidden, true); assert.equal(f.unit.value, 'caja');
  },
  'unrelated screens have no effects'() { fixture({present: false}); },
};
for (const [name, test] of Object.entries(cases)) { test(); console.log('PASS ' + name); }
console.log(Object.keys(cases).length + ' mobile product form checks passed.');
