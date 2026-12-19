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
  set innerHTML(value) { this.replaceChildren(); this.html = value; if (this.doc.renderFragment) this.append(...this.doc.renderFragment(value)); }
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
  reportValidity() { return true; }
}

function calendarFixture(existingDocument) {
  const doc = existingDocument || { createElement(tag) { return new Element(tag, this); } };
  if (!existingDocument) doc.body = new Element('body', doc);
  const make = (tag, dataset = {}) => { const element = doc.createElement(tag); element.dataset = dataset; return element; };
  const form = make('form', { specialtyReminderForm: '', reminderMode: 'typed', reminderBaseDate: '2026-01-31', reminderAttentionValue: '2026-01-31T14:20' });
  const rows = make('div', { reminderRows: '' });
  const row = () => {
    const fieldset = make('fieldset', { reminderRow: '' });
    fieldset.append(make('legend', { reminderRowTitle: '' }), make('button', { removeReminder: '' }));
    for (const name of ['tipo_recordatorio', 'tratamiento', 'recomendacion', 'fecha', 'hora', 'periodo', 'profesional', 'nota']) {
      const group = make('div'); group.className = 'specialty-reminder-field';
      const input = make(['hora', 'periodo', 'profesional'].includes(name) ? 'select' : name === 'nota' ? 'textarea' : 'input');
      input.name = name + '[]'; input.value = name === 'hora' ? '09:00' : name === 'periodo' ? 'AM' : '';
      if (name === 'tipo_recordatorio') input.type = 'hidden';
      if (input.tagName === 'SELECT') input.selectDefault = name === 'periodo' ? 'AM' : '';
      group.append(make('label'), input); fieldset.append(group);
    }
    return fieldset;
  };
  rows.append(row());
  const template = make('template', { reminderRowTemplate: '' }); template.content = make('fragment'); template.content.append(row());
  const botox = make('input', { reminderPreset: '', presetKey: 'builtin:0', treatment: 'Retoque de Botox', months: '4', plazoLabel: '4 meses' }); botox.type = 'checkbox';
  const fillers = make('input', { reminderPreset: '', presetKey: 'builtin:1', treatment: 'Retoque de Fillers', months: '10', plazoLabel: '10 meses' }); fillers.type = 'checkbox';
  const exilis = make('input', { reminderPreset: '', presetKey: 'builtin:15', treatment: 'Radiofrecuencia facial Exilis', days: '7', plazoLabel: '7 días' }); exilis.type = 'checkbox';
  const custom = make('input', { reminderPreset: '', presetKey: 'custom:123', treatment: 'Control sintético', months: '1', days: '15', plazoLabel: '1 mes y medio' }); custom.type = 'checkbox';
  const submit = make('button'); submit.type = 'submit';
  const count = make('span', { reminderSelectionCount: '' });
  const review = make('button', { reviewReminders: '' }); review.type = 'button';
  const reviewCount = make('span', { reminderReviewCount: '' }); review.append(reviewCount);
  form.append(botox, fillers, exilis, custom, count, review, rows, template, submit); if (!existingDocument) doc.body.append(form);
  return { doc, form, rows, botox, fillers, exilis, custom, submit, count, review, reviewCount };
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
    assert.equal(suggestedDate('2026-01-31', { months: '1', days: '15' }), '2026-03-15');
    assert.equal(suggestedDate('2028-01-31', { months: '1.5' }), '2028-03-15');
    assert.equal(suggestedDate('2026-12-31', { months: '2', days: '15' }), '2027-03-15');
    for (const invalid of ['', '2026-02-31', '01/01/2026', '0000-01-01']) assert.throws(() => suggestedDate(invalid, { months: '1' }));
    for (const months of ['-1', 'bad', '1.25', '121']) assert.throws(() => suggestedDate('2026-01-31', { months }));
  }
  {
    const { wireCalendarForm, snapshotCalendarForm, restoreCalendarForm } = createClient(environment());
    const fixture = calendarFixture();
    const { form, rows, botox, fillers, exilis, custom, submit, review, reviewCount } = fixture;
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
    assert.equal(api.control(api.rowList()[0], 'tipo_recordatorio').value, 'builtin:0');
    assert.equal(api.control(api.rowList()[0], 'recomendacion').value, '4 meses');
    assert.equal(api.control(api.rowList()[0], 'fecha').disabled, true);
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
    assert.equal(new Set(rows.querySelectorAll('input, select, textarea').filter(field => field.name).map(field => field.id)).size, 16, 'Real row control IDs remain unique.');
    click(api.rowList()[0].querySelector('[data-remove-reminder]'));
    assert.equal(fillers.checked, false); assert.equal(exilis.checked, true);
    check(custom, true);
    assert.equal(api.rowList().length, 2);
    assert.equal(api.control(api.rowList()[1], 'fecha').value, '2026-03-15');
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
    assert.equal(restored.control(restored.rowList()[0], 'fecha').value, '2026-02-07', 'Derived previews are recalculated after catalog creation or refresh.');
    assert.equal(restored.control(restored.rowList()[0], 'nota').value, 'ROW-ONE-NOTE');
    assert.equal(restored.control(restored.rowList()[1], 'tratamiento').value, 'Control sintético');
    assert.equal(restored.control(restored.rowList()[1], 'fecha').value, '2026-03-15');
    assert.equal(restored.control(restored.rowList()[1], 'nota').value, 'ROW-TWO-NOTE');
    assert.equal(restored.control(restored.rowList()[1], 'profesional').value, '456');
    assert.equal(refreshed.exilis.checked, true); assert.equal(refreshed.botox.checked, false);
    // A server response retaining only the unsaved row must select only that row's preset.
    const remaining = calendarFixture();
    const remainingType = remaining.rows.children[0].querySelectorAll('input').find(field => field.name === 'tipo_recordatorio[]');
    remainingType.value = 'builtin:1';
    wireCalendarForm(remaining.form);
    assert.equal(remaining.fillers.checked, true); assert.equal(remaining.botox.checked, false); assert.equal(remaining.exilis.checked, false);
    assert.ok(form.querySelectorAll('input, select, textarea').filter(field => field.name).every(field => field.name.endsWith('[]')));
    assert.equal(form.querySelectorAll('form').length, 0, 'Calendar rows never add nested forms.');
    assert.equal(form.listeners.submit, undefined, 'Wiring rows never submits a clinical form.');
    const changed = calendarFixture(); changed.form.dataset.reminderAttentionValue = '2026-02-10T14:20'; changed.form.dataset.reminderBaseDate = '2026-02-10';
    wireCalendarForm(changed.form); restoreCalendarForm(changed.form, snapshot);
    assert.equal(changed.form._specialtyReminderRows.control(changed.rows.children[0], 'tipo_recordatorio').value, '', 'A changed attention date discards rows from the old base.');
    const missing = calendarFixture(); missing.form.dataset.reminderAttentionValue = ''; missing.form.dataset.reminderBaseDate = '';
    wireCalendarForm(missing.form);
    assert.equal(missing.botox.disabled, true); assert.equal(missing.submit.disabled, true);
  }
  {
    const client = createClient(environment());
    assert.equal(client.safeURL(target + '?app=1#diagnosis'), target + '?app=1');
    assert.equal(new URL(client.safeURL(target + '?app=1&fecha_atencion=2026-01-31T23%3A45')).searchParams.get('fecha_atencion'), '2026-01-31T23:45');
    for (const value of ['2026-02-29T12:00', '2026-01-31T24:00', '2026-01-31T12:60', '2026-01-31T12:00Z', '2026-01-31', '0000-01-31T12:00']) assert.equal(client.attentionValue(value), '');
    assert.equal(client.attentionValue('2028-02-29T23:59:59'), '2028-02-29T23:59:59');
    for (const invalid of [
      target.replace('erp.example.invalid', 'outside.example.invalid'),
      target.replace('https://', 'https://user:password@'),
      'javascript:alert(1)', target + '?app=0', target + '?app=1&app=1',
      target + '?fecha_atencion=2026-01-31T12:00&fecha_atencion=2026-02-01T12:00', target + '?fecha_atencion=2026-02-31T12:00',
      target + '?empresa=other', target.replace('/especialidad/capilar/', '/crear/'),
    ]) assert.throws(() => client.safeURL(invalid));
  }
  {
    class Payload {
      constructor(form) { this.values = form.querySelectorAll('input, select, textarea').filter(field => field.name && !field.disabled).map(field => [field.name, field.value]); }
      delete(name) { this.values = this.values.filter(field => field[0] !== name); }
    }
    const { calendarData, wireCalendarForm } = createClient(environment({ FormData: Payload }));
    const { form } = calendarFixture(); wireCalendarForm(form);
    const api = form._specialtyReminderRows;
    const row = api.rowList()[0];
    api.control(row, 'tipo_recordatorio').value = 'custom:123';
    for (const name of ['tratamiento', 'fecha', 'recomendacion']) api.control(row, name).disabled = false; // Defense even if display widgets become enabled.
    assert.deepEqual(calendarData(form).values.map(field => field[0]), ['tipo_recordatorio[]', 'hora[]', 'periodo[]', 'profesional[]', 'nota[]']);
    form.dataset.reminderMode = 'legacy';
    assert.deepEqual(calendarData(form).values.map(field => field[0]), ['tratamiento[]', 'recomendacion[]', 'fecha[]', 'hora[]', 'periodo[]', 'profesional[]', 'nota[]']);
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
    assert.equal((await client.requestJSON(target)).status, 400);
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
    const date = new Element('input', doc); date.name = 'historia_capilar-fecha_atencion'; date.value = '2026-01-31T23:45';
    const opener = new Element('button', doc); opener.dataset.specialtyRemindersOpen = ''; opener.dataset.remindersUrl = target;
    clinical.append(diagnosis, date, csrf, opener); doc.body.append(clinical);
    const otherClinical = new Element('form', doc), otherDate = new Element('input', doc);
    otherDate.name = 'fecha_atencion'; otherDate.value = '2027-02-22T08:00'; otherClinical.append(otherDate); doc.body.append(otherClinical);
    const calls = [];
    const client = createClient(environment({ document: doc,
      fetch: async (...args) => { calls.push(args); return reply(); },
      setTimeout(callback, duration) { const timer = setTimeout(callback, duration); timer.unref(); return timer; }, clearTimeout,
    }));
    client.init(); client.init();
    assert.equal(client.attentionFrom(opener), '2026-01-31T23:45', 'Only the owning clinical form supplies the attention date.');
    const duplicateDate = new Element('input', doc); duplicateDate.name = 'fecha_atencion'; duplicateDate.value = '2029-01-01T08:00'; clinical.append(duplicateDate);
    assert.equal(client.attentionFrom(opener), '', 'Ambiguous attention fields never fall back to another date.'); duplicateDate.remove();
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
    assert.equal(new URL(calls[0][0]).searchParams.get('fecha_atencion'), '2026-01-31T23:45');
    dialog.close();
    assert.equal(opener.attributes['aria-expanded'], 'false'); assert.equal(opener.focused, 1);
    assert.equal(diagnosis.value, 'SYNTHETIC UNSAVED CLINICAL TEXT');
  }
  {
    const doc = { listeners: {}, createElement(tag) { return new Element(tag, this); }, addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); } };
    doc.body = new Element('body', doc);
    const clinical = doc.createElement('form'), opener = doc.createElement('button'), date = doc.createElement('input'), diagnosis = doc.createElement('textarea');
    opener.dataset = { specialtyRemindersOpen: '', remindersUrl: target }; date.name = 'fecha_atencion'; date.value = '2026-01-31T14:20';
    diagnosis.name = 'diagnostico'; diagnosis.value = 'UNSAVED PRIVATE CLINICAL TEXT'; clinical.append(date, diagnosis, opener); doc.body.append(clinical);
    let currentFixture, currentTypeForm, lastURL = '', failPost = false;
    doc.renderFragment = () => {
      currentFixture = calendarFixture(doc); currentFixture.form.setAttribute('action', lastURL);
      const wrap = doc.createElement('div'); wrap.dataset.specialtyReminderContent = '';
      currentTypeForm = doc.createElement('form'); currentTypeForm.dataset.specialtyReminderTypeForm = ''; currentTypeForm.setAttribute('action', lastURL);
      for (const [name, value] of [['accion', 'crear_tipo'], ['nombre', 'Tipo nuevo sintético'], ['plazo', 'm1d15'], ['fecha_atencion', date.value], ['csrfmiddlewaretoken', 'QA-CSRF']]) {
        const input = doc.createElement('input'); input.name = name; input.value = value; currentTypeForm.append(input);
      }
      const button = doc.createElement('button'); button.type = 'submit'; currentTypeForm.append(button);
      const attention = doc.createElement('input'); attention.name = 'fecha_atencion'; attention.value = date.value; currentFixture.form.append(attention);
      wrap.append(currentFixture.form, currentTypeForm); return [wrap];
    };
    class Payload {
      constructor(form) { this.values = form.querySelectorAll('input, select, textarea').filter(field => field.name && !field.disabled).map(field => [field.name, field.value]); }
      delete(name) { this.values = this.values.filter(field => field[0] !== name); }
      get(name) { return this.values.find(field => field[0] === name)?.[1] || null; }
    }
    const calls = [];
    const client = createClient(environment({ document: doc, FormData: Payload,
      fetch: async (url, options) => { lastURL = url; calls.push([url, options]); if (failPost && options.method === 'POST') throw Error('PRIVATE REMOTE'); return reply(options.method === 'POST' ? 201 : 200); },
      setTimeout(callback, duration) { const timer = setTimeout(callback, duration); timer.unref(); return timer; }, clearTimeout,
    }));
    const flush = () => new Promise(resolve => setImmediate(resolve));
    client.init(); doc.listeners.click[0]({ target: opener, preventDefault() {} }); await flush();
    const dialog = doc.body.children.find(node => node.tagName === 'DIALOG');
    currentFixture.botox.checked = true; currentFixture.form.dispatch('input', { target: currentFixture.botox }); currentFixture.form.dispatch('change', { target: currentFixture.botox });
    let api = currentFixture.form._specialtyReminderRows;
    api.control(api.rowList()[0], 'nota').value = 'PRESERVE UNSENT NOTE'; api.control(api.rowList()[0], 'profesional').value = '77'; api.control(api.rowList()[0], 'hora').value = '11:15';
    assert.equal(currentTypeForm.closest('[data-specialty-reminder-form]'), null, 'Catalog creation and scheduling are sibling forms.');
    dialog.dispatch('submit', { target: currentTypeForm, preventDefault() {} }); await flush();
    assert.equal(calls.length, 2);
    assert.deepEqual(calls[1][1].body.values.map(field => field[0]), ['accion', 'nombre', 'plazo', 'fecha_atencion', 'csrfmiddlewaretoken']);
    api = currentFixture.form._specialtyReminderRows;
    assert.equal(api.control(api.rowList()[0], 'tipo_recordatorio').value, 'builtin:0');
    assert.equal(api.control(api.rowList()[0], 'nota').value, 'PRESERVE UNSENT NOTE');
    assert.equal(api.control(api.rowList()[0], 'profesional').value, '77'); assert.equal(api.control(api.rowList()[0], 'hora').value, '11:15');
    assert.equal(currentFixture.custom.checked, false, 'Creating a type never selects or schedules it automatically.');
    failPost = true;
    dialog.dispatch('submit', { target: currentTypeForm, preventDefault() {} }); await flush();
    const typeButton = currentTypeForm.querySelector('button[type="submit"]');
    assert.equal(typeButton.disabled, true); assert.equal(currentFixture.submit.disabled, false, 'An uncertain type creation does not lock calendar scheduling.');
    const notice = dialog.children.find(node => node.className === 'specialty-reminder-notice'); assert.ok(notice.textContent.includes('tipo de recordatorio'));
    dialog.dispatch('submit', { target: currentTypeForm, preventDefault() {} }); await flush(); assert.equal(calls.length, 3, 'An uncertain catalog write is never repeated automatically.');
    dialog.dispatch('submit', { target: currentFixture.form, preventDefault() {} }); await flush();
    assert.deepEqual(calls[3][1].body.values.map(field => field[0]).sort(), ['tipo_recordatorio[]', 'hora[]', 'periodo[]', 'profesional[]', 'nota[]', 'fecha_atencion'].sort());
    assert.equal(currentFixture.submit.disabled, true);
    currentFixture.form.dispatch('input', { target: api.control(api.rowList()[0], 'nota') }); assert.equal(currentFixture.submit.disabled, true, 'Editing a row cannot clear an uncertain calendar write.');
    assert.equal(diagnosis.value, 'UNSAVED PRIVATE CLINICAL TEXT'); assert.equal(clinical.listeners.submit, undefined);
    dialog.close();
  }
  console.log('Specialty reminder UI transport, fixed catalog, attention-date, and independent-dialog checks passed.');
}
run().catch(error => { console.error(error); process.exitCode = 1; });
