/* node clinica/tests_js/test_specialty_reminders.js -- synthetic, no network. */
'use strict';
const assert = require('node:assert/strict');
const { createClient } = require('../static/clinica/specialty_reminders.js');
const target = 'https://erp.example.invalid/hospital_mia/dashboard/clinica/pacientes/42/recordatorios-tratamiento/especialidad/capilar/';
const fragment = '<div data-specialty-reminder-content><form data-specialty-reminder-form></form></div>';
const environment = updates => ({ URL, AbortController, location: { href: target, origin: 'https://erp.example.invalid' }, ...updates });
const reply = (status = 200, payload = { ok: true, html: fragment }) => ({ status, json: async () => payload });

class Element {
  constructor(tag, doc) { this.tagName = tag.toUpperCase(); this.doc = doc; this.dataset = {}; this.attributes = {}; this.children = []; this.listeners = {}; this.disabled = false; this.open = false; this.focused = 0; }
  append(...nodes) { nodes.forEach(node => { node.parentElement = this; this.children.push(node); }); }
  replaceChildren(...nodes) { this.children.forEach(node => { node.parentElement = null; }); this.children = []; this.append(...nodes); }
  get childNodes() { return this.children; }
  set textContent(value) { this.replaceChildren(); this.text = value; }
  get textContent() { return this.text || ''; }
  set innerHTML(value) { this.replaceChildren(); this.html = value; }
  get innerHTML() { return this.html || ''; }
  get isConnected() { return this === this.doc.body || Boolean(this.parentElement?.isConnected); }
  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, event = {}) { (this.listeners[name] || []).forEach(callback => callback(event)); }
  closest(selector) { if (selector === '[data-specialty-reminders-open]' && this.dataset.specialtyRemindersOpen !== undefined) return this; if (selector === 'form' && this.tagName === 'FORM') return this; return this.parentElement?.closest(selector) || null; }
  querySelector(selector) { if (selector === '[name="csrfmiddlewaretoken"]') return this.children.find(child => child.name === 'csrfmiddlewaretoken') || null; return null; }
  querySelectorAll() { return []; }
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatch('close'); }
  focus() { this.focused += 1; }
}

async function run() {
  {
    const client = createClient(environment());
    assert.equal(client.safeURL(target + '?app=1#diagnosis'), target + '?app=1');
    for (const invalid of [
      target.replace('erp.example.invalid', 'outside.example.invalid'),
      target.replace('https://', 'https://user:password@'),
      'javascript:alert(1)', target + '?app=0', target + '?app=1&app=1',
      target + '?empresa=other', target.replace('/especialidad/capilar/', '/crear/'),
    ]) assert.throws(() => client.safeURL(invalid));
  }
  {
    const calls = [];
    const client = createClient(environment({ fetch: async (...args) => { calls.push(args); return reply(); } }));
    const result = await client.requestJSON(target);
    assert.equal(result.status, 200);
    assert.equal(calls.length, 1);
    const options = calls[0][1];
    assert.equal(options.method, 'GET'); assert.equal(options.body, undefined);
    assert.equal(options.credentials, 'same-origin'); assert.equal(options.mode, 'same-origin'); assert.equal(options.redirect, 'error');
    assert.equal(options.headers['X-CSRFToken'], undefined);
    assert.equal(options.headers.Accept, 'application/json');
  }
  {
    const calls = [];
    const data = { treatment: 'SYNTHETIC-REMINDER', noClinicalData: true };
    const client = createClient(environment({ fetch: async (...args) => { calls.push(args); return reply(201); } }));
    await client.requestJSON(target, { method: 'POST', data, csrf: 'SYNTHETIC-CSRF' });
    assert.equal(calls.length, 1); assert.equal(calls[0][1].body, data);
    assert.equal(calls[0][1].headers['X-CSRFToken'], 'SYNTHETIC-CSRF');
    assert.equal(calls[0][1].redirect, 'error');
  }
  {
    const client = createClient(environment({ fetch: async () => reply(400, { ok: false, html: fragment }) }));
    assert.equal((await client.requestJSON(target, { method: 'POST' })).status, 400);
  }
  {
    const client = createClient(environment({ fetch: async () => reply(403, { ok: false, html: fragment }) }));
    assert.equal((await client.requestJSON(target)).status, 403); // Authorized patient's blocked fragment.
    const denied = createClient(environment({ fetch: async () => reply(403, { ok: false, html: '' }) }));
    await assert.rejects(denied.requestJSON(target, { method: 'POST' }), error => !error.uncertain && !error.message.includes('SYNTHETIC'));
  }
  for (const result of [
    () => { throw Error('PRIVATE-REMOTE-DETAIL'); },
    () => reply(500),
    () => ({ status: 200, json: async () => { throw Error('PRIVATE-HTML-LOGIN'); } }),
    () => reply(201, { ok: true, html: '' }),
    () => reply(201, { ok: true, html: 'x'.repeat(2 * 1024 * 1024 + 1) }),
  ]) {
    let calls = 0;
    const client = createClient(environment({ fetch: async () => { calls += 1; return result(); } }));
    await assert.rejects(client.requestJSON(target, { method: 'POST' }), error => error.uncertain && !error.message.includes('PRIVATE'));
    assert.equal(calls, 1, 'An uncertain POST must never retry automatically.');
  }
  {
    let calls = 0;
    const client = createClient(environment({ fetch: async () => { calls += 1; return reply(); } }));
    await assert.rejects(client.requestJSON(target, { method: 'DELETE' }));
    assert.equal(calls, 0);
  }
  {
    const doc = { listeners: {}, createElement(tag) { return new Element(tag, this); }, addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); } };
    doc.body = new Element('body', doc);
    const clinical = new Element('form', doc);
    const diagnosis = new Element('textarea', doc); diagnosis.value = 'SYNTHETIC UNSAVED CLINICAL TEXT';
    const csrf = new Element('input', doc); csrf.name = 'csrfmiddlewaretoken'; csrf.value = 'SYNTHETIC-CSRF';
    const opener = new Element('button', doc); opener.dataset.specialtyRemindersOpen = ''; opener.dataset.remindersUrl = target;
    clinical.append(diagnosis, csrf, opener); doc.body.append(clinical);
    const calls = [];
    const client = createClient(environment({ document: doc,
      fetch: async (...args) => { calls.push(args); return reply(); },
      setTimeout(callback, duration) { const timer = setTimeout(callback, duration); timer.unref(); return timer; }, clearTimeout,
    }));
    client.init(); client.init();
    assert.equal(doc.listeners.click.length, 1, 'Assets included for multiple specialties bind only once.');
    doc.listeners.click[0]({ target: opener, preventDefault() {} });
    await new Promise(resolve => setImmediate(resolve));
    const dialog = doc.body.children.find(node => node.tagName === 'DIALOG');
    assert.ok(dialog && dialog.open);
    assert.equal(dialog.parentElement, doc.body);
    assert.equal(dialog.closest('form'), null, 'The reminder dialog must never live inside a clinical form.');
    assert.equal(diagnosis.value, 'SYNTHETIC UNSAVED CLINICAL TEXT'); assert.equal(diagnosis.disabled, false);
    assert.equal(clinical.listeners.submit, undefined);
    assert.equal(calls.length, 1); assert.equal(calls[0][1].method, 'GET');
    dialog.close();
    assert.equal(opener.attributes['aria-expanded'], 'false'); assert.equal(opener.focused, 1);
    assert.equal(diagnosis.value, 'SYNTHETIC UNSAVED CLINICAL TEXT');
  }
  console.log('Specialty reminder UI transport and independent-dialog checks passed.');
}
run().catch(error => { console.error(error); process.exitCode = 1; });
