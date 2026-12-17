/* node clinica/tests_js/test_specialty_reminders.js -- synthetic, no network. */
'use strict';
const assert = require('node:assert/strict');
const { createClient } = require('../static/clinica/specialty_reminders.js');
const target = 'https://erp.example.invalid/hospital_mia/dashboard/clinica/pacientes/42/recordatorios-tratamiento/especialidad/capilar/';
const fragment = '<div data-specialty-reminder-content><form data-specialty-reminder-form></form></div>';
const environment = updates => ({ URL, AbortController, location: { href: target, origin: 'https://erp.example.invalid' }, ...updates });
const reply = (status = 200, payload = { ok: true, html: fragment }) => ({ status, json: async () => payload });

class Element {
  constructor(tag, doc) {
    this.tagName = tag.toUpperCase(); this.doc = doc; this.dataset = {}; this.attributes = {}; this.children = []; this.listeners = {};
    this.disabled = false; this.open = false; this.focused = 0; this.value = ''; this.checked = false; this.className = '';
    this.classList = { remove: name => { this.className = this.className.split(/\s+/).filter(value => value !== name).join(' '); } };
  }
  append(...nodes) { nodes.forEach(node => { node.parentElement = this; this.children.push(node); }); }
  replaceChildren(...nodes) { this.children.forEach(node => { node.parentElement = null; }); this.children = []; this.append(...nodes); }
  get childNodes() { return this.children; }
  get firstElementChild() { return this.children[0] || null; }
  set textContent(value) { this.replaceChildren(); this.text = value; }
  get textContent() { return this.text || ''; }
  set innerHTML(value) { this.replaceChildren(); this.html = value; }
  get innerHTML() { return this.html || ''; }
  get isConnected() { return this === this.doc.body || Boolean(this.parentElement?.isConnected); }
  set selectedIndex(value) { this._selectedIndex = value; if (this.selectDefault !== undefined) this.value = this.selectDefault; }
  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name] ?? this[name] ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, event = {}) { (this.listeners[name] || []).forEach(callback => callback(event)); }
  matches(selector) {
    if (selector.includes(',')) return selector.split(',').some(part => this.matches(part.trim()));
    const attr = /^(\w+)?\[([^=\]]+)(?:="([^"]*)")?\]$/.exec(selector);
    if (attr) {
      const [, tag, name, expected] = attr;
      if (tag && this.tagName !== tag.toUpperCase()) return false;
      const actual = name.startsWith('data-') ? this.dataset[name.slice(5).replace(/-([a-z])/g, (_, char) => char.toUpperCase())] : this.getAttribute(name);
      return expected === undefined ? actual !== undefined && actual !== null : actual === expected;
    }
    if (selector.startsWith('.')) return this.className.split(/\s+/).includes(selector.slice(1));
    return this.tagName === selector.toUpperCase();
  }
  closest(selector) { return this.matches(selector) ? this : this.parentElement?.closest(selector) || null; }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) {
    if (selector.includes(',')) return [...new Set(selector.split(',').flatMap(part => this.querySelectorAll(part.trim())))];
    const parts = selector.split(/\s+/);
    if (parts.length > 1) return [...new Set(this.querySelectorAll(parts.shift()).flatMap(node => node.querySelectorAll(parts.join(' '))))];
    const result = [];
    const walk = node => node.children.forEach(child => { if (child.matches(selector)) result.push(child); walk(child); });
    walk(this); return result;
  }
  cloneNode(deep = false) {
    const clone = new Element(this.tagName, this.doc);
    for (const key of ['id', 'name', 'type', 'value', 'checked', 'disabled', 'className', 'selectDefault']) clone[key] = this[key];
    clone.dataset = { ...this.dataset }; clone.attributes = { ...this.attributes };
    if (deep) this.children.forEach(child => clone.append(child.cloneNode(true)));
    return clone;
  }
  remove() { if (this.parentElement) this.parentElement.children = this.parentElement.children.filter(child => child !== this); this.parentElement = null; }
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatch('close'); }
  focus() { this.focused += 1; this.doc.activeElement = this; }
  scrollIntoView() { this.scrolled = true; }
}

function calendarFixture() {
  const doc = { createElement(tag) { return new Element(tag, this); } };
  doc.body = new Element('body', doc);
  const make = (tag, dataset = {}) => { const element = doc.createElement(tag); element.dataset = dataset; return element; };
  const form = make('form', { reminderToday: '2026-01-31' });
  const rows = make('div', { reminderRows: '' });
  const row = () => {
    const fieldset = make('fieldset', { reminderRow: '' });
    fieldset.append(make('legend', { reminderRowTitle: '' }), make('button', { removeReminder: '' }));
    for (const name of ['tratamiento', 'fecha', 'hora', 'periodo', 'profesional', 'nota']) {
      const group = make('div'); group.className = 'specialty-reminder-field';
      const input = make(['hora', 'periodo', 'profesional'].includes(name) ? 'select' : name === 'nota' ? 'textarea' : 'input');
      input.name = name + '[]'; input.value = name === 'hora' ? '09:00' : name === 'periodo' ? 'AM' : '';
      if (input.tagName === 'SELECT') input.selectDefault = name === 'periodo' ? 'AM' : '';
      group.append(make('label'), input); fieldset.append(group);
    }
    return fieldset;
  };
  rows.append(row());
  const template = make('template', { reminderRowTemplate: '' }); template.content = make('fragment'); template.content.append(row());
  const botox = make('input', { reminderPreset: '', presetKey: 'botox', treatment: 'Retoque de Botox', months: '4' }); botox.type = 'checkbox';
  const fillers = make('input', { reminderPreset: '', presetKey: 'fillers', treatment: 'Retoque de Fillers', months: '10' }); fillers.type = 'checkbox';
  const exilis = make('input', { reminderPreset: '', presetKey: 'exilis', treatment: 'Radiofrecuencia facial Exilis', days: '7' }); exilis.type = 'checkbox';
  const add = make('button', { addReminder: '' }); add.type = 'button';
  const submit = make('button'); submit.type = 'submit';
  const count = make('span', { reminderSelectionCount: '' });
  const review = make('button', { reviewReminders: '' }); review.type = 'button';
  const reviewCount = make('span', { reminderReviewCount: '' }); review.append(reviewCount);
  form.append(botox, fillers, exilis, count, review, rows, template, add, submit); doc.body.append(form);
  return { doc, form, rows, botox, fillers, exilis, add, submit, count, review, reviewCount };
}

async function run() {
  {
    const { suggestedDate } = createClient(environment());
    assert.equal(suggestedDate('2026-01-31', { months: '1' }), '2026-02-28');
    assert.equal(suggestedDate('2028-01-31', { months: '1' }), '2028-02-29');
    assert.equal(suggestedDate('2026-12-31', { months: '4' }), '2027-04-30');
    assert.equal(suggestedDate('2026-12-29', { weeks: '1' }), '2027-01-05');
    assert.equal(suggestedDate('2026-12-29', { days: '7' }), '2027-01-05');
    assert.equal(suggestedDate('2026-01-31', { months: '10' }), '2026-11-30');
    for (const invalid of ['', '2026-02-31', '01/01/2026']) assert.throws(() => suggestedDate(invalid, { months: '1' }));
    for (const months of ['-1', 'bad', '1.5', '121']) assert.throws(() => suggestedDate('2026-01-31', { months }));
  }
  {
    const { wireCalendarForm, snapshotCalendarForm, restoreCalendarForm } = createClient(environment());
    const fixture = calendarFixture();
    const { form, botox, fillers, exilis, add, submit, review, reviewCount } = fixture;
    wireCalendarForm(form); wireCalendarForm(form);
    assert.equal(form.listeners.change.length, 1, 'A form binds once after rendering.');
    const api = form._specialtyReminderRows;
    const check = (preset, checked) => {
      preset.checked = checked;
      // A real user checkbox click dispatches input before change.
      form.dispatch('input', { target: preset });
      assert.equal(preset.checked, checked, 'Input must preserve the checkbox state until change creates/removes its row.');
      form.dispatch('change', { target: preset });
    };
    const click = target => form.dispatch('click', { target, preventDefault() {} });
    assert.equal(submit.disabled, true); assert.equal(review.disabled, true);
    check(botox, true);
    assert.equal(api.rowList().length, 1); assert.equal(botox.checked, true);
    assert.equal(api.control(api.rowList()[0], 'tratamiento').value, 'Retoque de Botox');
    assert.equal(api.control(api.rowList()[0], 'fecha').value, '2026-05-31');
    assert.equal(submit.disabled, false); assert.equal(review.disabled, false);
    assert.equal(api.rowList()[0].scrolled, undefined, 'Selecting a treatment keeps the catalog in view for quick multiselect.');
    check(fillers, true);
    assert.equal(api.rowList().length, 2);
    assert.equal(api.control(api.rowList()[1], 'fecha').value, '2026-11-30');
    check(exilis, true);
    assert.equal(api.control(api.rowList()[2], 'fecha').value, '2026-02-07');
    assert.equal(reviewCount.textContent, '3');
    click(review);
    assert.equal(api.rowList()[0].scrolled, true, 'Only an explicit review click scrolls to the prepared rows.');
    const professional = api.control(api.rowList()[1], 'profesional'); professional.value = '123';
    const note = api.control(api.rowList()[1], 'nota'); note.value = 'SYNTHETIC EDITED NOTE';
    check(botox, false);
    assert.equal(api.rowList().length, 2); assert.equal(fillers.checked, true);
    assert.equal(api.control(api.rowList()[0], 'profesional').value, '123');
    assert.equal(api.control(api.rowList()[0], 'nota').value, 'SYNTHETIC EDITED NOTE');
    assert.equal(new Set(form.querySelectorAll('input, select, textarea').filter(field => field.name).map(field => field.id)).size, 12, 'Real row control IDs remain unique.');
    click(api.rowList()[0].querySelector('[data-remove-reminder]'));
    assert.equal(fillers.checked, false); assert.equal(exilis.checked, true);
    click(add);
    assert.equal(api.rowList().length, 2);
    assert.equal(api.control(api.rowList()[1], 'tratamiento').focused, 1);
    const treatment = api.control(api.rowList()[1], 'tratamiento'); treatment.value = 'Manual synthetic follow-up';
    api.control(api.rowList()[1], 'fecha').value = '2026-06-15';
    form.dispatch('input', { target: treatment });
    assert.equal(exilis.checked, true); assert.equal(fillers.checked, false);
    api.control(api.rowList()[0], 'fecha').value = '2026-09-12';
    api.control(api.rowList()[0], 'nota').value = 'ROW-ONE-NOTE';
    api.control(api.rowList()[1], 'nota').value = 'ROW-TWO-NOTE';
    api.control(api.rowList()[1], 'profesional').value = '456';
    const snapshot = snapshotCalendarForm(form);
    const refreshed = calendarFixture(); wireCalendarForm(refreshed.form);
    restoreCalendarForm(refreshed.form, snapshot);
    const restored = refreshed.form._specialtyReminderRows;
    assert.equal(restored.rowList().length, 2);
    assert.equal(restored.control(restored.rowList()[0], 'tratamiento').value, 'Radiofrecuencia facial Exilis');
    assert.equal(restored.control(restored.rowList()[0], 'fecha').value, '2026-09-12');
    assert.equal(restored.control(restored.rowList()[0], 'nota').value, 'ROW-ONE-NOTE');
    assert.equal(restored.control(restored.rowList()[1], 'tratamiento').value, 'Manual synthetic follow-up');
    assert.equal(restored.control(restored.rowList()[1], 'fecha').value, '2026-06-15');
    assert.equal(restored.control(restored.rowList()[1], 'nota').value, 'ROW-TWO-NOTE');
    assert.equal(restored.control(restored.rowList()[1], 'profesional').value, '456');
    assert.equal(refreshed.exilis.checked, true); assert.equal(refreshed.botox.checked, false);
    // A server response retaining only the unsaved row must select only that row's preset.
    const remaining = calendarFixture();
    const remainingTreatment = remaining.rows.children[0].querySelectorAll('input').find(field => field.name === 'tratamiento[]');
    remainingTreatment.value = 'Retoque de Fillers';
    wireCalendarForm(remaining.form);
    assert.equal(remaining.fillers.checked, true); assert.equal(remaining.botox.checked, false); assert.equal(remaining.exilis.checked, false);
    assert.ok(form.querySelectorAll('input, select, textarea').filter(field => field.name).every(field => field.name.endsWith('[]')));
    assert.equal(form.querySelectorAll('form').length, 0, 'Calendar rows never add nested forms.');
    assert.equal(form.listeners.submit, undefined, 'Wiring rows never submits a clinical form.');
  }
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
