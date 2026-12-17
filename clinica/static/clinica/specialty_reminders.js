/* Reminders stay in an independent dialog; clinical drafts and saves own their forms. */
(function (root, factory) {
  'use strict';
  const api = root.SpecialtyReminderUI || factory(root);
  if (typeof module === 'object' && module.exports) module.exports = { ...api, createClient: factory };
  if (root.document) { root.SpecialtyReminderUI = api; api.init(); }
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';
  const OPEN = '[data-specialty-reminders-open]';
  const FORM = '[data-specialty-reminder-form]';
  const POST_UNCERTAIN = 'No se pudo confirmar si el recordatorio se guardó. Actualice la lista y revísela antes de programarlo nuevamente.';
  const GET_FAILED = 'No se pudieron cargar los recordatorios. Puede volver a consultar sin salir de la atención.';
  let initialized = false;
  let dialog, body, notice, closeButton, finishButton, refreshButton;
  let opener = null, currentURL = '', fallbackCSRF = '', generation = 0, controller = null, posting = false;
  const uncertain = new Set();

  class RequestError extends Error {
    constructor(message, uncertainResult = false) { super(message); this.name = 'ReminderRequestError'; this.uncertain = uncertainResult; }
  }

  function safeURL(value) {
    const url = new root.URL(value, root.location.href);
    if (
      url.origin !== root.location.origin || !['https:', 'http:'].includes(url.protocol)
      || url.username || url.password
      || !/\/pacientes\/\d+\/recordatorios-tratamiento\/especialidad\/[a-z_]+\/$/.test(url.pathname)
      || [...url.searchParams.keys()].some(key => key !== 'app')
      || (url.searchParams.has('app') && (url.searchParams.getAll('app').length !== 1 || url.searchParams.get('app') !== '1'))
    ) throw new RequestError('Este acceso a recordatorios no está disponible. Actualice la pantalla e inténtelo nuevamente.');
    url.hash = '';
    return url.href;
  }

  async function requestJSON(url, { method = 'GET', data, csrf = '', signal } = {}) {
    if (!['GET', 'POST'].includes(method)) throw new RequestError(GET_FAILED);
    const target = safeURL(url);
    const headers = { Accept: 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
    if (method === 'POST') headers['X-CSRFToken'] = csrf;
    try {
      const response = await root.fetch(target, { method, headers, credentials: 'same-origin', mode: 'same-origin', redirect: 'error', signal, ...(method === 'POST' ? { body: data } : {}) });
      if (response.status === 401) throw new RequestError('La sesión venció. Guarde su atención antes de volver a ingresar al sistema.');
      const allowed = method === 'GET' ? [200, 403] : [200, 201, 400, 403];
      if (!allowed.includes(response.status)) throw new RequestError(method === 'POST' ? POST_UNCERTAIN : GET_FAILED, method === 'POST');
      let payload;
      try { payload = await response.json(); } catch (_) { throw new RequestError(method === 'POST' ? POST_UNCERTAIN : GET_FAILED, method === 'POST'); }
      if (response.status === 403 && (!payload || !payload.html)) throw new RequestError('No tiene permiso para programar recordatorios desde este acceso o la sesión venció.');
      if (
        !payload || typeof payload.ok !== 'boolean' || typeof payload.html !== 'string'
        || payload.html.length > 2 * 1024 * 1024 || !payload.html.includes('data-specialty-reminder-content')
      ) throw new RequestError(method === 'POST' ? POST_UNCERTAIN : GET_FAILED, method === 'POST');
      return { ...payload, status: response.status };
    } catch (error) {
      if (error instanceof RequestError) throw error;
      throw new RequestError(method === 'POST' ? POST_UNCERTAIN : GET_FAILED, method === 'POST');
    }
  }

  function suggestedDate(baseISO, interval = {}) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(baseISO || '');
    if (!match) throw new RequestError('No se pudo leer la fecha de referencia. Actualice los recordatorios.');
    const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
    if (date.toISOString().slice(0, 10) !== baseISO) throw new RequestError(GET_FAILED);
    const months = Number(interval.months || 0), weeks = Number(interval.weeks || 0), days = Number(interval.days || 0);
    if (![months, weeks, days].every(value => Number.isInteger(value) && value >= 0 && value <= 120)) throw new RequestError(GET_FAILED);
    if (months) {
      // Same month-end clamp as the existing patient reminder panel.
      const day = date.getUTCDate();
      date.setUTCMonth(date.getUTCMonth() + months);
      if (date.getUTCDate() !== day) date.setUTCDate(0);
    } else if (weeks || days) date.setUTCDate(date.getUTCDate() + (weeks ? weeks * 7 : days));
    return date.toISOString().slice(0, 10);
  }

  function intervalLabel(preset) {
    if (Number(preset.dataset.months)) return `${Number(preset.dataset.months)} mes(es)`;
    if (Number(preset.dataset.weeks)) return `${Number(preset.dataset.weeks)} semana(s)`;
    if (Number(preset.dataset.days)) return `${Number(preset.dataset.days)} día(s)`;
    return 'fecha sugerida';
  }

  function wireCalendarForm(form, feedback = () => {}) {
    if (!form || form.dataset.reminderWired) return;
    const rows = form.querySelector('[data-reminder-rows]');
    const template = form.querySelector('[data-reminder-row-template]');
    if (!rows || !template) return;
    form.dataset.reminderWired = 'true';
    const presets = [...form.querySelectorAll('[data-reminder-preset]')];
    const saveButton = form.querySelector('button[type="submit"]');
    const count = form.querySelector('[data-reminder-selection-count]');
    const review = form.querySelector('[data-review-reminders]');
    const reviewCount = form.querySelector('[data-reminder-review-count]');
    const rowList = () => [...rows.querySelectorAll('[data-reminder-row]')];
    const control = (row, name) => [...(row?.querySelectorAll('input, select, textarea') || [])].find(field => field.name === name + '[]');
    const emptyRow = row => !control(row, 'tratamiento')?.value.trim() && !control(row, 'fecha')?.value;
    const maxRows = Number(form.dataset.reminderMaxRows || 40);

    function renumber() {
      rowList().forEach((row, index) => {
        const title = row.querySelector('[data-reminder-row-title]');
        if (title) title.textContent = `Seguimiento ${index + 1}`;
        row.querySelector('[data-remove-reminder]')?.setAttribute('aria-label', `Quitar seguimiento ${index + 1}`);
        row.querySelectorAll('input, select, textarea').forEach(field => {
          if (!field.name) return;
          const id = `specialty-reminder-row-${index}-${field.name.replace(/\[\]$/, '')}`;
          field.id = id;
          const group = field.closest('.specialty-reminder-field');
          group?.querySelector('label')?.setAttribute('for', id);
          const described = [];
          const help = group?.querySelector('small');
          if (help) { help.id = id + '_helptext'; described.push(help.id); }
          group?.querySelectorAll('.specialty-reminder-field-error').forEach((error, errorIndex) => {
            error.id = id + '_error_' + errorIndex; described.push(error.id);
          });
          if (described.length) field.setAttribute('aria-describedby', described.join(' '));
          else field.removeAttribute('aria-describedby');
        });
      });
    }

    function syncPresets() {
      const active = rowList();
      presets.forEach(preset => { preset.checked = active.some(row => row.dataset.presetKey === preset.dataset.presetKey); });
    }

    function inferPresets() {
      const occupied = new Set();
      rowList().forEach(row => {
        const treatment = control(row, 'tratamiento')?.value.trim();
        const preset = presets.find(item => item.dataset.treatment === treatment && !occupied.has(item.dataset.presetKey));
        if (preset) { row.dataset.presetKey = preset.dataset.presetKey; occupied.add(preset.dataset.presetKey); }
        else delete row.dataset.presetKey;
      });
      syncPresets();
    }

    function update() {
      const active = rowList();
      const prepared = active.filter(row => control(row, 'tratamiento')?.value.trim());
      if (saveButton) saveButton.disabled = !prepared.some(row => control(row, 'fecha')?.value && control(row, 'hora')?.value && control(row, 'periodo')?.value);
      if (review) review.disabled = prepared.length === 0;
      if (reviewCount) reviewCount.textContent = String(prepared.length);
      if (count) count.textContent = prepared.length ? `${prepared.length} seguimiento${prepared.length === 1 ? '' : 's'} preparado${prepared.length === 1 ? '' : 's'}` : 'Seleccione un tratamiento o agregue un seguimiento';
      syncPresets();
    }

    function resetRow(row) {
      delete row.dataset.presetKey;
      row.querySelectorAll('input, textarea').forEach(field => { field.value = ''; field.removeAttribute('aria-invalid'); });
      row.querySelectorAll('select').forEach(field => { field.selectedIndex = 0; field.removeAttribute('aria-invalid'); });
      const hour = control(row, 'hora'), period = control(row, 'periodo');
      if (hour) hour.value = '09:00';
      if (period) period.value = 'AM';
      row.querySelectorAll('.specialty-reminder-field-error, .specialty-reminder-feedback').forEach(error => error.remove());
      row.querySelectorAll('.has-error').forEach(field => field.classList.remove('has-error'));
    }

    function addRow() {
      if (rowList().length >= maxRows) { feedback(`Puede preparar hasta ${maxRows} seguimientos a la vez.`); return null; }
      const row = template.content.firstElementChild?.cloneNode(true);
      if (!row) return null;
      rows.append(row);
      renumber();
      return row;
    }

    form.addEventListener('click', event => {
      if (event.target.closest('[data-review-reminders]')) {
        event.preventDefault();
        const first = rowList().find(row => control(row, 'tratamiento')?.value.trim());
        if (first) { first.setAttribute('tabindex', '-1'); first.focus({ preventScroll: true }); first.scrollIntoView({ behavior: 'smooth', block: 'start' }); }
        return;
      }
      const add = event.target.closest('[data-add-reminder]');
      if (add) {
        event.preventDefault();
        const row = rowList().length === 1 && emptyRow(rowList()[0]) && !control(rowList()[0], 'nota')?.value.trim() && !control(rowList()[0], 'profesional')?.value ? rowList()[0] : addRow();
        control(row, 'tratamiento')?.focus();
        update();
        return;
      }
      const remove = event.target.closest('[data-remove-reminder]');
      if (remove) {
        event.preventDefault();
        const row = remove.closest('[data-reminder-row]');
        if (!row) return;
        if (rowList().length === 1) resetRow(row); else row.remove();
        renumber(); update();
      }
    });
    form.addEventListener('change', event => {
      const preset = event.target.closest('[data-reminder-preset]');
      if (!preset) { inferPresets(); update(); return; }
      const existing = rowList().find(row => row.dataset.presetKey === preset.dataset.presetKey);
      if (!preset.checked) {
        if (existing) { if (rowList().length === 1) resetRow(existing); else existing.remove(); }
        renumber(); update();
        return;
      }
      let date;
      try { date = suggestedDate(form.dataset.reminderToday, preset.dataset); }
      catch (error) { preset.checked = false; feedback(error.message); return; }
      const row = existing || rowList().find(candidate => candidate.dataset.presetKey === undefined && emptyRow(candidate)) || addRow();
      if (!row) { preset.checked = false; return; }
      row.dataset.presetKey = preset.dataset.presetKey;
      control(row, 'tratamiento').value = preset.dataset.treatment || '';
      control(row, 'fecha').value = date;
      const note = control(row, 'nota');
      if (note && !note.value.trim()) note.value = `Retoque automatico sugerido a ${intervalLabel(preset)}.`;
      renumber(); update();
    });
    form.addEventListener('input', event => {
      // Native checkboxes emit input before change; leave the pending selection intact.
      if (event.target.closest('[data-reminder-preset]')) return;
      if (event.target.name === 'tratamiento[]') inferPresets();
      update();
    });
    form._specialtyReminderRows = { rowList, addRow, resetRow, inferPresets, renumber, update, control };
    renumber(); inferPresets(); update();
  }

  function setNotice(text = '') {
    notice.textContent = text;
    notice.hidden = !text;
  }

  function csrfFrom(button) {
    return button.closest('form')?.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
  }

  function snapshotCalendarForm(form) {
    if (!form) return null;
    return [...form.querySelectorAll('[data-reminder-rows] [data-reminder-row]')].map(row => ({
      presetKey: row.dataset.presetKey,
      fields: [...row.querySelectorAll('input, select, textarea')].filter(control => control.name)
        .map(control => ({ name: control.name, value: control.value })),
    }));
  }

  function restoreCalendarForm(form, snapshot) {
    const api = form?._specialtyReminderRows;
    if (!api || !snapshot?.length) return;
    while (api.rowList().length < snapshot.length) { if (!api.addRow()) break; }
    while (api.rowList().length > snapshot.length) api.rowList().at(-1).remove();
    snapshot.forEach((saved, index) => {
      const row = api.rowList()[index];
      if (!row) return;
      saved.fields.forEach(field => {
        const target = api.control(row, field.name.replace(/\[\]$/, ''));
        if (target) target.value = field.value;
      });
      if (saved.presetKey !== undefined) row.dataset.presetKey = saved.presetKey;
    });
    api.renumber(); api.inferPresets(); api.update();
  }

  function snapshotForm() { return snapshotCalendarForm(body.querySelector(FORM)); }
  function restoreSnapshot(snapshot) { restoreCalendarForm(body.querySelector(FORM), snapshot); }

  function controlsBusy(busy) {
    closeButton.disabled = busy;
    finishButton.disabled = busy;
    refreshButton.disabled = busy;
  }

  function lockUncertainSave() {
    if (!uncertain.has(currentURL)) return;
    body.querySelectorAll(`${FORM} button[type="submit"]`).forEach(button => { button.disabled = true; });
  }

  function render(payload) {
    // Only the authenticated same-origin endpoint's Django-escaped fragment is inserted.
    body.innerHTML = payload.html;
    wireCalendarForm(body.querySelector(FORM), setNotice);
    lockUncertainSave();
  }

  function close() {
    if (!posting && dialog.open) dialog.close();
  }

  function createDialog() {
    if (dialog) return;
    const doc = root.document;
    dialog = doc.createElement('dialog');
    dialog.className = 'specialty-reminder-dialog';
    dialog.dataset.specialtyRemindersDialog = '';
    dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', 'specialtyRemindersDialogTitle');
    const head = doc.createElement('header'); head.className = 'specialty-reminder-dialog-head';
    const title = doc.createElement('h2'); title.id = 'specialtyRemindersDialogTitle'; title.textContent = 'Recordatorios al calendario';
    closeButton = doc.createElement('button'); closeButton.type = 'button'; closeButton.className = 'specialty-reminder-close'; closeButton.textContent = '×'; closeButton.setAttribute('aria-label', 'Cerrar recordatorios'); closeButton.addEventListener('click', close);
    head.append(title, closeButton);
    notice = doc.createElement('div'); notice.className = 'specialty-reminder-notice'; notice.hidden = true; notice.setAttribute('role', 'alert');
    body = doc.createElement('div'); body.className = 'specialty-reminder-dialog-body'; body.dataset.specialtyRemindersBody = ''; body.setAttribute('aria-live', 'polite'); body.setAttribute('aria-busy', 'false');
    const footer = doc.createElement('footer'); footer.className = 'specialty-reminder-dialog-footer';
    refreshButton = doc.createElement('button'); refreshButton.type = 'button'; refreshButton.className = 'specialty-reminder-refresh'; refreshButton.textContent = 'Actualizar recordatorios'; refreshButton.addEventListener('click', () => load(true));
    finishButton = doc.createElement('button'); finishButton.type = 'button'; finishButton.className = 'specialty-reminder-finish'; finishButton.textContent = 'Cerrar'; finishButton.addEventListener('click', close);
    footer.append(refreshButton, finishButton);
    dialog.append(head, notice, body, footer);
    // Keep the new form outside every clinical form and the ERP's transformed shell.
    doc.body.append(dialog);
    dialog.addEventListener('cancel', event => { if (posting) event.preventDefault(); });
    dialog.addEventListener('close', () => {
      generation += 1;
      controller?.abort(); controller = null;
      if (opener) { opener.setAttribute('aria-expanded', 'false'); if (opener.isConnected) opener.focus({ preventScroll: true }); }
    });
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const bounds = dialog.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close();
    });
    dialog.addEventListener('submit', event => {
      if (!event.target.matches(FORM)) return;
      event.preventDefault();
      if (!posting && !uncertain.has(currentURL) && event.target.reportValidity()) save(event.target);
    });
  }

  async function load(preserve = false) {
    if (posting) return;
    const requestId = ++generation;
    controller?.abort(); controller = new root.AbortController();
    const activeController = controller;
    const previous = preserve ? snapshotForm() : [];
    const previousNodes = preserve ? [...body.childNodes] : [];
    const checking = uncertain.has(currentURL);
    setNotice(checking ? POST_UNCERTAIN : '');
    body.textContent = '';
    const loading = root.document.createElement('p'); loading.className = 'specialty-reminder-loading'; loading.textContent = 'Cargando recordatorios…'; body.append(loading);
    body.setAttribute('aria-busy', 'true'); refreshButton.disabled = true;
    const timeout = root.setTimeout(() => activeController.abort(), 15000);
    try {
      const payload = await requestJSON(currentURL, { signal: activeController.signal });
      if (requestId !== generation || !dialog.open) return;
      uncertain.delete(currentURL);
      render(payload);
      restoreSnapshot(previous);
      if (checking) setNotice('La programación anterior no se pudo confirmar. Revise la lista antes de programar el mismo recordatorio otra vez.');
    } catch (error) {
      if (requestId === generation && dialog.open) {
        body.replaceChildren(...previousNodes);
        lockUncertainSave();
        setNotice(checking ? POST_UNCERTAIN : error.message);
      }
    } finally {
      root.clearTimeout(timeout);
      if (requestId === generation) { body.setAttribute('aria-busy', 'false'); refreshButton.disabled = false; controller = null; }
    }
  }

  async function save(form) {
    if (posting || uncertain.has(currentURL)) return;
    let target;
    try {
      target = safeURL(form.getAttribute('action') || currentURL);
      if (target !== currentURL) throw new RequestError(GET_FAILED);
    } catch (error) { setNotice(error.message); return; }
    const data = new root.FormData(form);
    const csrf = form.querySelector('[name="csrfmiddlewaretoken"]')?.value || fallbackCSRF;
    const disabled = [...form.elements].map(control => [control, control.disabled]);
    const saveButton = form.querySelector('button[type="submit"]');
    const oldLabel = saveButton?.textContent;
    posting = true; controlsBusy(true); setNotice('');
    disabled.forEach(([control]) => { control.disabled = true; });
    if (saveButton) saveButton.textContent = 'Enviando al calendario…';
    const activeController = new root.AbortController();
    const timeout = root.setTimeout(() => activeController.abort(), 20000);
    try {
      const payload = await requestJSON(target, { method: 'POST', data, csrf, signal: activeController.signal });
      render(payload);
      if (payload.ok) body.scrollTop = 0;
      const focusTarget = body.querySelector('[aria-invalid="true"]') || body.querySelector('[data-reminder-saved]');
      if (focusTarget) { focusTarget.setAttribute('tabindex', '-1'); focusTarget.focus({ preventScroll: Boolean(payload.ok) }); }
    } catch (error) {
      if (error.uncertain) uncertain.add(currentURL);
      setNotice(error.message);
    } finally {
      root.clearTimeout(timeout);
      posting = false; controlsBusy(false);
      disabled.forEach(([control, wasDisabled]) => { if (control.isConnected) control.disabled = wasDisabled; });
      if (saveButton?.isConnected) saveButton.textContent = oldLabel;
      lockUncertainSave();
    }
  }

  function open(button) {
    if (posting) return;
    let url;
    try { url = safeURL(button.dataset.remindersUrl); } catch (_) { return; }
    createDialog();
    if (opener && opener !== button) opener.setAttribute('aria-expanded', 'false');
    const sameURL = url === currentURL;
    opener = button; currentURL = url; fallbackCSRF = csrfFrom(button);
    opener.setAttribute('aria-expanded', 'true');
    if (!dialog.open) dialog.showModal();
    load(sameURL);
  }

  function init() {
    if (initialized || !root.document) return;
    initialized = true;
    root.document.addEventListener('click', event => {
      const button = event.target.closest?.(OPEN);
      if (!button) return;
      event.preventDefault();
      open(button);
    });
  }

  return { init, safeURL, requestJSON, RequestError, suggestedDate, wireCalendarForm, snapshotCalendarForm, restoreCalendarForm };
});
