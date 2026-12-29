/* node clinica/tests_js/test_limited_specialty_reminders.js -- no real transport. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');

// Reuse the existing, synthetic DOM fixtures without running the legacy suite.
const fixturePath = path.join(__dirname, 'test_specialty_reminders.js');
const legacy = fs.readFileSync(fixturePath, 'utf8');
const boundary = legacy.indexOf('async function run() {');
assert.ok(boundary > 0, 'The shared reminder test fixtures must be available.');
const harness = { require: createRequire(fixturePath), module: { exports: {} }, URL, AbortController };
vm.runInNewContext(legacy.slice(0, boundary) + '\nmodule.exports = {Element, calendarFixture, environment, reply, createClient, target};', harness, { filename: fixturePath });
const { Element, calendarFixture, environment, reply, createClient, target } = harness.module.exports;
const date = '2026-01-31T14:20';
const captureURL = target + '?captura=1';
const flush = () => new Promise(resolve => setImmediate(resolve));

function fixture() {
  const doc = {
    listeners: {},
    createElement(tag) { return new Element(tag, this); },
    addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); },
  };
  doc.body = new Element('body', doc);
  const clinical = doc.createElement('form');
  const inputs = ['historia_enfermedad_actual', 'diagnostico', 'plan_tratamiento'].map(name => {
    const input = doc.createElement('textarea'); input.name = name; input.value = `UNSAVED PRIVATE ${name}`; return input;
  });
  const csrf = doc.createElement('input'); csrf.name = 'csrfmiddlewaretoken'; csrf.value = 'SYNTHETIC-CSRF';
  const opener = doc.createElement('button'); opener.type = 'button';
  opener.dataset = { specialtyRemindersOpen: '', remindersUrl: captureURL, reminderAttentionValue: date };
  clinical.append(...inputs, csrf, opener); doc.body.append(clinical);
  return { doc, clinical, inputs, opener };
}

async function run() {
  {
    const { attentionFrom, safeURL } = createClient(environment());
    const { clinical, opener } = fixture();
    assert.equal(attentionFrom(opener), date, 'A three-textarea capture uses its server-provided date without an editable fourth field.');
    opener.dataset.reminderAttentionValue = '2026-02-31T14:20';
    assert.equal(attentionFrom(opener), '', 'Invalid server-date attributes never become a scheduling date.');
    opener.dataset.reminderAttentionValue = date;
    const field = new Element('input', clinical.doc); field.name = 'fecha_atencion'; field.value = '';
    clinical.append(field);
    assert.equal(attentionFrom(opener), '', 'Clearing an actual date input cannot fall back to a stale date.');
    field.value = '2027-02-22T08:00';
    assert.equal(attentionFrom(opener), field.value, 'Ordinary clinical forms keep using their own editable date.');
    const second = new Element('input', clinical.doc); second.name = 'historia_capilar-fecha_atencion'; second.value = date; clinical.append(second);
    assert.equal(attentionFrom(opener), '', 'Ambiguous date inputs never use the fallback.');
    assert.equal(safeURL(captureURL), captureURL);
    assert.equal(new URL(safeURL(captureURL + '&fecha_atencion=' + encodeURIComponent(date))).searchParams.get('fecha_atencion'), date);
    for (const invalid of [target + '?captura=0', target + '?captura=1&captura=1', captureURL + '&unknown=1', captureURL.replace('erp.example.invalid', 'other.example.invalid')]) {
      assert.throws(() => safeURL(invalid));
    }
  }
  {
    const { doc, clinical, inputs, opener } = fixture();
    const calls = [];
    let rendered, currentURL = '';
    doc.renderFragment = () => {
      rendered = calendarFixture(doc);
      rendered.form.setAttribute('action', currentURL);
      const base = doc.createElement('input'); base.name = 'fecha_atencion'; base.value = date;
      rendered.form.append(base);
      const wrap = doc.createElement('div'); wrap.dataset.specialtyReminderContent = '';
      wrap.append(rendered.form);
      return [wrap];
    };
    class Payload {
      constructor(form) { this.values = Array.from(form.querySelectorAll('input, select, textarea')).filter(field => field.name && !field.disabled).map(field => [field.name, field.value]); }
      delete(name) { this.values = this.values.filter(field => field[0] !== name); }
      get(name) { return this.values.find(field => field[0] === name)?.[1] || null; }
    }
    const client = createClient(environment({
      document: doc, FormData: Payload,
      fetch: async (url, options) => {
        currentURL = url; calls.push([url, options]);
        if (options.method === 'POST') throw Error('SYNTHETIC UNCERTAIN RESPONSE');
        return reply();
      },
      setTimeout(callback, duration) { const timer = setTimeout(callback, duration); timer.unref(); return timer; }, clearTimeout,
    }));
    client.init(); doc.listeners.click[0]({ target: opener, preventDefault() {} }); await flush();
    const dialog = doc.body.children.find(node => node.tagName === 'DIALOG');
    assert.ok(dialog?.open, 'The button opens a real independent dialog.');
    assert.equal(dialog.parentElement, doc.body);
    assert.equal(dialog.closest('form'), null, 'The reminder form never becomes nested inside the three clinical fields.');
    assert.equal(calls[0][1].method, 'GET');
    assert.equal(new URL(calls[0][0]).searchParams.get('captura'), '1');
    assert.equal(new URL(calls[0][0]).searchParams.get('fecha_atencion'), date);
    assert.equal(clinical.querySelectorAll('input').filter(field => field.name === 'fecha_atencion').length, 0);
    rendered.botox.checked = true;
    rendered.form.dispatch('input', { target: rendered.botox }); rendered.form.dispatch('change', { target: rendered.botox });
    assert.equal(rendered.submit.disabled, false);
    dialog.dispatch('submit', { target: rendered.form, preventDefault() {} }); await flush();
    assert.equal(calls.length, 2);
    const names = calls[1][1].body.values.map(field => field[0]);
    assert.deepEqual(names.sort(), ['tipo_recordatorio[]', 'hora[]', 'periodo[]', 'profesional[]', 'nota[]', 'fecha_atencion'].sort());
    for (const input of inputs) {
      assert.equal(input.value, `UNSAVED PRIVATE ${input.name}`);
      assert.equal(input.disabled, false);
      assert.ok(!names.includes(input.name));
    }
    assert.equal(clinical.listeners.submit, undefined, 'Opening or saving a reminder does not submit the clinical form.');
    assert.equal(rendered.submit.disabled, true, 'An uncertain calendar write remains locked.');
    const notice = dialog.children.find(node => node.className === 'specialty-reminder-notice');
    assert.match(notice.textContent, /doctora/i);
    assert.match(notice.textContent, /calendario/i);
    assert.doesNotMatch(notice.textContent, /revise la lista|actualice la lista/i);
    dialog.querySelector('.specialty-reminder-refresh').dispatch('click'); await flush();
    assert.equal(calls.length, 3);
    assert.equal(calls[2][1].method, 'GET');
    assert.equal(rendered.submit.disabled, true, 'Refreshing a hidden-list capture cannot confirm the earlier write or unlock it.');
    assert.match(notice.textContent, /doctora/i);
    dialog.dispatch('submit', { target: rendered.form, preventDefault() {} }); await flush();
    assert.equal(calls.length, 3, 'No automatic or user-triggered duplicate POST follows the uncertain write.');
    dialog.close();
    doc.listeners.click[0]({ target: opener, preventDefault() {} }); await flush();
    assert.equal(calls.length, 4);
    assert.equal(rendered.submit.disabled, true, 'Reopening the same capture dialog also preserves the uncertain-write lock.');
    assert.equal(opener.attributes['aria-expanded'], 'true');
    dialog.close();
    assert.equal(opener.attributes['aria-expanded'], 'false');
  }
  console.log('Limited-capture reminder date, independent-dialog, safe transport and uncertain-write checks passed.');
}

run().catch(error => { console.error(error); process.exitCode = 1; });
