const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'clinica', 'specialty_baseline.js'), 'utf8');

function emitter(node = {}) {
  const handlers = new Map();
  node.addEventListener = (name, fn) => {
    if (!handlers.has(name)) handlers.set(name, []);
    handlers.get(name).push(fn);
  };
  node.emit = name => (handlers.get(name) || []).forEach(fn => fn());
  return node;
}

function card({saved = true, editable = true, checked = false, other = false, review = false} = {}) {
  const form = emitter();
  const panel = {hidden: false};
  const toggle = editable ? emitter({checked, disabled: false}) : null;
  const pattern = {name: 'capilar_patron_clinico', value: 'otro', checked: other, disabled: false};
  const detail = {hidden: false, value: 'Detalle conservado', disabled: false};
  const root = emitter({
    dataset: {baselineSaved: saved ? '1' : '0', baselinePatternName: pattern.name, baselineReview: review ? '1' : '0'},
    querySelector(selector) {
      if (selector === '[data-specialty-baseline-editor]') return panel;
      if (selector === '[data-specialty-baseline-toggle] input') return toggle;
      if (selector === '[data-specialty-pattern-other]') return detail;
      throw new Error(`Unexpected selector ${selector}`);
    },
    querySelectorAll(selector) {
      assert.equal(selector, 'input');
      return [pattern];
    },
    closest(selector) {
      assert.equal(selector, 'form');
      return form;
    },
  });
  return {root, form, panel, toggle, pattern, detail};
}

function start(...cards) {
  vm.runInNewContext(source, {document: {querySelectorAll(selector) {
    assert.equal(selector, '[data-specialty-baseline]');
    return cards.map(item => item.root);
  }}});
}

test('saved answers stay hidden until explicit editing without disabling draft inputs', () => {
  const ui = card();
  start(ui);
  assert.equal(ui.panel.hidden, true);
  ui.toggle.checked = true;
  ui.toggle.emit('change');
  assert.equal(ui.panel.hidden, false);
  ui.toggle.checked = false;
  ui.toggle.emit('change');
  assert.equal(ui.panel.hidden, true);
  assert.equal(ui.pattern.disabled, false);
  assert.equal(ui.detail.disabled, false);
  assert.equal(ui.detail.value, 'Detalle conservado');
});

test('first questionnaire remains visible and readonly saved cards cannot expose editor', () => {
  const fresh = card({saved: false, editable: false});
  const readonly = card({editable: false});
  start(fresh, readonly);
  assert.equal(fresh.panel.hidden, false);
  assert.equal(readonly.panel.hidden, true);
});

test('restoring a clinical draft restores editor and conditional pattern detail per form', () => {
  const first = card();
  const second = card({checked: true, other: true});
  start(first, second);
  first.toggle.checked = true;
  first.pattern.checked = true;
  first.form.emit('clinical:draft-restored');
  assert.equal(first.panel.hidden, false);
  assert.equal(first.detail.hidden, false);
  first.pattern.checked = false;
  first.root.emit('change');
  assert.equal(first.detail.hidden, true);
  assert.equal(first.detail.value, 'Detalle conservado');
  assert.equal(second.panel.hidden, false);
  assert.equal(second.detail.hidden, false);
});

test('initialization is idempotent when shared assets occur more than once', () => {
  const ui = card();
  start(ui);
  ui.toggle.checked = true;
  start(ui);
  ui.toggle.emit('change');
  assert.equal(ui.panel.hidden, false);
});

test('a stale first capture keeps tentative answers visible for review', () => {
  const ui = card({review: true});
  start(ui);
  assert.equal(ui.panel.hidden, false);
  assert.equal(ui.toggle.checked, false);
  assert.equal(ui.detail.value, 'Detalle conservado');
  ui.form.emit('clinical:draft-restored');
  assert.equal(ui.panel.hidden, false);
});
