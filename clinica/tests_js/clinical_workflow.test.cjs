const {test} = require('node:test');
const assert = require('node:assert/strict');
const {DraftController} = require('../static/clinica/clinical_workflow.js');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

function setup(options = {}) {
  let fields = {contenido: [''], seleccion: []};
  const requests = [], states = [], metadata = [];
  const config = {scope: 'signed-company-patient-user-form', allowed_fields: {contenido: false, seleccion: true},
    initial_fields: fields, bootstrap: {lease: 'lease-0', revision: 0, fields: {}, restored: false}, ...options};
  const adapter = {
    submission: 'submission-uuid', read: () => fields,
    hasEarlyEdits: () => Boolean(options.early),
    restore: remote => { fields = {...remote}; },
    status: (state, detail) => states.push({state, detail}),
    metadata: value => metadata.push(value),
    request: async (method, body) => {
      requests.push({method, body});
      if (adapter.respond) return adapter.respond(method, body);
      return {lease: 'lease-' + (body.revision + 1), revision: body.revision + 1, updated_at: '2026-12-02T15:25:00Z'};
    },
  };
  const controller = new DraftController(config, adapter);
  return {controller, adapter, requests, states, metadata, edit: value => {fields = {...fields, contenido: [value]}; controller.touch();}, fields: () => fields};
}

test('restores an incomplete server draft without requiring clinical validation', async () => {
  const h = setup({bootstrap: {lease: 'lease-4', revision: 4, fields: {contenido: ['Texto a medio escribir'], seleccion: ['a', 'b']}, restored: true}});
  await h.controller.start();
  assert.equal(h.fields().contenido[0], 'Texto a medio escribir');
  assert.equal(h.controller.changed(), false);
  assert.equal(h.states.at(-1).state, 'restored');
  assert.equal(h.requests.length, 0);
});

test('never restores over text entered before initialization or invalid bound POST', async () => {
  for (const options of [{early: true}, {bound: true}]) {
    const h = setup({...options, bootstrap: {lease: 'lease', revision: 3, fields: {contenido: ['Otro borrador']}, restored: true}});
    h.edit('Lo que sigo escribiendo'); await h.controller.start();
    assert.equal(h.fields().contenido[0], 'Lo que sigo escribiendo');
    assert.equal(h.controller.recoveryAvailable, true);
    await assert.rejects(h.controller.flush(), error => error.status === 409);
    assert.equal(h.requests.length, 0);
  }
});

test('record changed since draft requires an explicit version choice', async () => {
  const h = setup({bootstrap: {lease: 'lease', revision: 3, fields: {contenido: ['Anterior']}, restored: true, source_changed: true}});
  await h.controller.start();
  assert.equal(h.fields().contenido[0], '');
  assert.equal(h.states.at(-1).state, 'source-changed');
  await assert.rejects(h.controller.prepare(), error => error.status === 409);
});

test('partial drafts preserve server defaults for absent fields but honor explicit empty answers', async () => {
  const h = setup({initial_fields: {contenido: ['Valor inicial'], seleccion: ['a']}, bootstrap: {lease: 'lease', revision: 2, fields: {seleccion: []}, restored: true}});
  await h.controller.start();
  assert.equal(h.fields().contenido[0], 'Valor inicial');
  assert.deepEqual(h.fields().seleccion, []);
  assert.equal(h.controller.changed(), false);
});

test('typing in a field omitted from a remote draft is never announced as already saved', async () => {
  const h = setup({early: true, initial_fields: {contenido: [''], seleccion: []}, bootstrap: {lease: 'lease', revision: 2, fields: {seleccion: []}, restored: true}});
  h.edit('Texto escrito antes de cargar el borrador'); await h.controller.start();
  assert.equal(h.fields().contenido[0], 'Texto escrito antes de cargar el borrador');
  assert.equal(h.controller.changed(), true);
  assert.equal(h.controller.recoveryAvailable, true);
  assert.ok(!h.states.some(item => ['saved', 'restored'].includes(item.state)));
});

test('writes only after an edit and publishes only server-acknowledged revision', async () => {
  const h = setup(); await h.controller.start(); await h.controller.flush();
  assert.equal(h.requests.length, 0);
  h.edit('a'); await h.controller.flush();
  assert.deepEqual(h.requests[0].body.fields.contenido, ['a']);
  assert.equal(h.requests[0].body.revision, 0);
  assert.equal(h.metadata.at(-1).revision, 1);
  assert.equal(h.states.at(-1).state, 'saved');
});

test('serializes requests and saves changes typed while the previous request is pending', async () => {
  const h = setup(); await h.controller.start();
  let finish;
  h.adapter.respond = (_method, body) => body.revision === 0 ? new Promise(resolve => { finish = resolve; }) : Promise.resolve({lease: 'lease-2', revision: 2});
  h.edit('Primero'); const pending = h.controller.flush();
  await new Promise(resolve => setImmediate(resolve));
  h.edit('Más reciente'); finish({lease: 'lease-1', revision: 1}); await pending;
  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1].body.revision, 1);
  assert.equal(h.requests[1].body.fields.contenido[0], 'Más reciente');
  assert.equal(h.controller.changed(), false);
});

test('409 never overwrites a newer remote version', async () => {
  const h = setup(); await h.controller.start(); h.edit('Texto local');
  h.adapter.respond = () => Promise.reject({status: 409});
  await assert.rejects(h.controller.flush());
  await assert.rejects(h.controller.prepare());
  assert.equal(h.requests.length, 1);
  assert.equal(h.fields().contenido[0], 'Texto local');
  assert.equal(h.states.at(-1).state, 'conflict');
});

test('consumed draft stops all later automatic writes', async () => {
  const h = setup(); await h.controller.start(); h.edit('Texto local');
  h.adapter.respond = () => Promise.reject({status: 410});
  await assert.rejects(h.controller.flush()); h.edit('Más texto');
  await assert.rejects(h.controller.flush(), error => error.status === 410);
  assert.equal(h.requests.length, 1);
});

test('response loss reconciles committed data before retrying', async () => {
  const h = setup(); await h.controller.start(); h.edit('Se guardó sin respuesta');
  h.adapter.respond = method => method === 'POST' ? Promise.reject({status: 0}) : Promise.resolve({lease: 'lease-1', revision: 1, restored: true, fields: {contenido: ['Se guardó sin respuesta'], seleccion: []}});
  await assert.rejects(h.controller.flush()); await h.controller.retry();
  assert.deepEqual(h.requests.map(request => request.method), ['POST', 'GET']);
  assert.equal(h.controller.changed(), false);
});

test('persistent temporary failure permits authoritative full Save without announcing draft saved', async () => {
  const h = setup(); await h.controller.start(); h.edit('No perder este texto');
  h.adapter.respond = () => Promise.reject({status: 0});
  assert.equal(await h.controller.prepare(), false);
  assert.equal(h.controller.dirty, true);
  assert.equal(h.fields().contenido[0], 'No perder este texto');
  assert.equal(h.states.at(-1).state, 'manual-fallback');
  assert.ok(!h.states.some(item => item.state === 'saved'));
});

test('session/permission failures block final Save fallback', async () => {
  for (const status of [401, 403]) {
    const h = setup(); await h.controller.start(); h.edit('Confidencial');
    h.adapter.respond = () => Promise.reject({status});
    await assert.rejects(h.controller.prepare(), error => error.status === status);
    assert.equal(h.states.at(-1).state, 'forbidden');
  }
});

test('explicit conflict resolution can recover remote or preserve current text', async () => {
  const h = setup(); await h.controller.start(); h.edit('Actual'); h.controller.conflict = true;
  await h.controller.resolve({lease: 'lease-8', revision: 8, fields: {contenido: ['Remoto']}}, false);
  assert.equal(h.fields().contenido[0], 'Remoto'); assert.equal(h.requests.length, 0);
  h.edit('Conservar local'); h.controller.conflict = true;
  await h.controller.resolve({lease: 'lease-9', revision: 9, fields: {contenido: ['Más remoto']}}, true);
  assert.equal(h.requests[0].body.revision, 9);
  assert.equal(h.requests[0].body.fields.contenido[0], 'Conservar local');
});

test('independent forms never share values or leases', async () => {
  const a = setup(), b = setup({scope: 'different-form'});
  await Promise.all([a.controller.start(), b.controller.start()]); a.edit('Sólo A'); await a.controller.flush();
  assert.equal(b.fields().contenido[0], ''); assert.equal(b.controller.revision, 0); assert.equal(b.requests.length, 0);
});

test('real DOM submit handler falls back once after persistent network failure, without resubmit loop', async () => {
  class CustomEvent extends Event { constructor(name, options = {}) { super(name, options); this.detail = options.detail; } }
  class Form extends EventTarget {
    constructor() { super(); this.dataset = {}; this.elements = []; this.parentElement = null; this.attempts = 0; this.submitted = 0; }
    querySelector(selector) { return selector.startsWith('input[name="_clinical_workflow"') ? metadata : null; }
    querySelectorAll() { return []; }
    requestSubmit() { this.attempts++; const event = new Event('submit', {cancelable: true}); this.dispatchEvent(event); if (!event.defaultPrevented) this.submitted++; }
  }
  const form = new Form();
  const input = {name: 'contenido', type: 'text', tagName: 'INPUT', value: '', defaultValue: '', disabled: false};
  const metadata = {name: '_clinical_workflow', value: JSON.stringify({submission: 'nonce'})};
  form.elements = [input, metadata];
  const config = {endpoint: '/draft/', scope: 'signed', allowed_fields: {contenido: false}, initial_fields: {contenido: ['']}, bootstrap: {lease: 'valid-lease', revision: 0, fields: {}, restored: false}};
  const marker = {closest: () => form, matches: () => false, querySelector: () => ({textContent: JSON.stringify(config)})};
  const document = {readyState: 'complete', querySelectorAll: selector => selector === '[data-clinical-workflow-config]' ? [marker] : [], querySelector: () => null,
    createElement: () => ({type: 'text', value: ''})};
  let fetches = 0;
  const window = {document, location: new URL('http://localhost/form/'), setTimeout, clearTimeout, queueMicrotask, addEventListener() {},
    fetch: async () => { fetches++; throw new Error('offline'); }};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/clinica/clinical_workflow.js'), 'utf8'), {window, Event, CustomEvent, AbortController, URL, TextEncoder, Intl, setTimeout, clearTimeout});
  input.value = 'Texto que debe llegar al guardado completo';
  form.requestSubmit();
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(fetches, 2);
  assert.equal(form.attempts, 2);
  assert.equal(form.submitted, 1);
  assert.equal(JSON.parse(metadata.value).lease, 'valid-lease');
  // An extra click is blocked by the same handler before the native request.
  form.requestSubmit(); assert.equal(form.submitted, 1);
});

test('confirmation escapes the transformed ERP shell and leaves only OK interactive', () => {
  let focusCount = 0, keydown;
  const ok = {focus() { focusCount++; }};
  const shell = {children: [], inert: false};
  const body = {children: [shell], parentElement: null, append(node) {
    node.parentElement.children = node.parentElement.children.filter(child => child !== node);
    this.children.push(node); node.parentElement = this;
  }};
  shell.parentElement = body;
  const confirmation = {dataset: {}, parentElement: shell, querySelector: () => ok,
    addEventListener(name, callback) { if (name === 'keydown') keydown = callback; }};
  shell.children.push(confirmation);
  const document = {readyState: 'complete', body, querySelectorAll: () => [], querySelector: () => confirmation};
  const window = {document, location: new URL('http://localhost/success/'), addEventListener() {}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/clinica/clinical_workflow.js'), 'utf8'), {window, URL});
  assert.equal(confirmation.parentElement, body);
  assert.equal(shell.children.length, 0);
  assert.equal(shell.inert, true);
  assert.equal(focusCount, 1);
  const event = {key: 'Tab', prevented: false, preventDefault() { this.prevented = true; }};
  keydown(event); assert.equal(event.prevented, true); assert.equal(focusCount, 2);
});
