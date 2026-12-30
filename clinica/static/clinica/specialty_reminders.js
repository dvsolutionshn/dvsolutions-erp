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
  const TYPE_FORM = '[data-specialty-reminder-type-form]';
  const POST_UNCERTAIN = 'No se pudo confirmar si el recordatorio se guardó. Actualice la lista y revísela antes de programarlo nuevamente.';
  const CAPTURE_POST_UNCERTAIN = 'No se pudo confirmar si el recordatorio se guardó. Consulte a la doctora para verificarlo en el calendario antes de programarlo nuevamente.';
  const TYPE_UNCERTAIN = 'No se pudo confirmar si el tipo de recordatorio se creó. Actualice y revise el catálogo antes de crearlo otra vez.';
  const GET_FAILED = 'No se pudieron cargar los recordatorios. Puede volver a consultar sin salir de la atención.';
  let initialized = false;
  let dialog, body, notice, closeButton, finishButton, refreshButton;
  let opener = null, currentURL = '', fallbackCSRF = '', generation = 0, controller = null, posting = false;
  const uncertain = new Set();
  const uncertainTypes = new Set();

  class RequestError extends Error {
    constructor(message, uncertainResult = false) { super(message); this.name = 'ReminderRequestError'; this.uncertain = uncertainResult; }
  }

  function attentionValue(value) {
    const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(value || '');
    if (!match || Number(match[2]) > 23 || Number(match[3]) > 59 || Number(match[4] || 0) > 59) return '';
    try { suggestedDate(match[1]); } catch (_) { return ''; }
    return value;
  }

  function attentionFrom(button) {
    const fields = [...(button.closest('form')?.querySelectorAll('input') || [])]
      .filter(field => field.name === 'fecha_atencion' || field.name?.endsWith('-fecha_atencion'));
    if (fields.length === 1) return attentionValue(fields[0].value);
    return fields.length === 0 ? attentionValue(button.dataset?.reminderAttentionValue) : '';
  }

  function safeURL(value) {
    const url = new root.URL(value, root.location.href);
    if (
      url.origin !== root.location.origin || !['https:', 'http:'].includes(url.protocol)
      || url.username || url.password
      || !/\/pacientes\/\d+\/recordatorios-tratamiento\/especialidad\/[a-z_]+\/$/.test(url.pathname)
      || [...url.searchParams.keys()].some(key => !['app', 'fecha_atencion', 'captura'].includes(key))
      || (url.searchParams.has('app') && (url.searchParams.getAll('app').length !== 1 || url.searchParams.get('app') !== '1'))
      || (url.searchParams.has('captura') && (url.searchParams.getAll('captura').length !== 1 || url.searchParams.get('captura') !== '1'))
      || (url.searchParams.has('fecha_atencion') && (url.searchParams.getAll('fecha_atencion').length !== 1 || !attentionValue(url.searchParams.get('fecha_atencion'))))
    ) throw new RequestError('Este acceso a recordatorios no está disponible. Actualice la pantalla e inténtelo nuevamente.');
    // The opener appends the attention date. A server-rendered action may
    // serialize the same validated parameters in a different order.
    url.searchParams.sort();
    url.hash = '';
    return url.href;
  }

  async function requestJSON(url, { method = 'GET', data, csrf = '', signal, uncertainMessage = POST_UNCERTAIN } = {}) {
    if (!['GET', 'POST'].includes(method)) throw new RequestError(GET_FAILED);
    const target = safeURL(url);
    const headers = { Accept: 'application/json', 'X-Requested-With': 'XMLHttpRequest' };
    if (method === 'POST') headers['X-CSRFToken'] = csrf;
    try {
      const response = await root.fetch(target, { method, headers, credentials: 'same-origin', mode: 'same-origin', redirect: 'error', signal, ...(method === 'POST' ? { body: data } : {}) });
      if (response.status === 401) throw new RequestError('La sesión venció. Guarde su atención antes de volver a ingresar al sistema.');
      const allowed = method === 'GET' ? [200, 400, 403] : [200, 201, 400, 403];
      if (!allowed.includes(response.status)) throw new RequestError(method === 'POST' ? uncertainMessage : GET_FAILED, method === 'POST');
      let payload;
      try { payload = await response.json(); } catch (_) { throw new RequestError(method === 'POST' ? uncertainMessage : GET_FAILED, method === 'POST'); }
      if (response.status === 403 && (!payload || !payload.html)) throw new RequestError('No tiene permiso para programar recordatorios desde este acceso o la sesión venció.');
      if (
        !payload || typeof payload.ok !== 'boolean' || typeof payload.html !== 'string'
        || payload.html.length > 2 * 1024 * 1024 || !payload.html.includes('data-specialty-reminder-content')
      ) throw new RequestError(method === 'POST' ? uncertainMessage : GET_FAILED, method === 'POST');
      return { ...payload, status: response.status };
    } catch (error) {
      if (error instanceof RequestError) throw error;
      throw new RequestError(method === 'POST' ? uncertainMessage : GET_FAILED, method === 'POST');
    }
  }

  function suggestedDate(baseISO, interval = {}) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(baseISO || '');
    if (!match || Number(match[1]) < 1) throw new RequestError('No se pudo leer la fecha de referencia. Actualice los recordatorios.');
    const date = new Date(0);
    date.setUTCFullYear(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
    date.setUTCHours(0, 0, 0, 0);
    if (date.toISOString().slice(0, 10) !== baseISO) throw new RequestError(GET_FAILED);
    const months = Number(interval.months || 0), weeks = Number(interval.weeks || 0), days = Number(interval.days || 0);
    if (!Number.isFinite(months) || months < 0 || months > 120 || !Number.isInteger(months * 2)
      || ![weeks, days].every(value => Number.isInteger(value) && value >= 0 && value <= 120)) throw new RequestError(GET_FAILED);
    if (Math.floor(months)) {
      const day = date.getUTCDate();
      date.setUTCMonth(date.getUTCMonth() + Math.floor(months));
      if (date.getUTCDate() !== day) date.setUTCDate(0);
    }
    // Half a month is 15 days, added after clamping the whole calendar months.
    date.setUTCDate(date.getUTCDate() + (months % 1 ? 15 : 0) + weeks * 7 + days);
    if (date.getUTCFullYear() > 9999) throw new RequestError(GET_FAILED);
    return date.toISOString().slice(0, 10);
  }

  function intervalLabel(preset) {
    if (preset.dataset.plazoLabel) return preset.dataset.plazoLabel;
    if (Number(preset.dataset.months)) return `${String(Number(preset.dataset.months)).replace('.', ',')} mes(es)`;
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
    const legacy = form.dataset.reminderMode === 'legacy';
    const emptyRow = row => legacy ? !control(row, 'tratamiento')?.value.trim() && !control(row, 'fecha')?.value : !control(row, 'tipo_recordatorio')?.value;
    const maxRows = Number(form.dataset.reminderMaxRows || 40);
    const hasBase = form.dataset.reminderBlocked !== 'true' && (legacy || Boolean(attentionValue(form.dataset.reminderAttentionValue)
      && form.dataset.reminderBaseDate === form.dataset.reminderAttentionValue.slice(0, 10)));
    // These fields are previews. The server calculates them from the saved type.
    const readonlyNames = legacy ? [] : ['tratamiento', 'fecha', 'recomendacion'];
    rowList().forEach(row => readonlyNames.forEach(name => { const field = control(row, name); if (field) field.disabled = true; }));
    presets.forEach(preset => { preset.disabled = !hasBase; });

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
        const key = control(row, 'tipo_recordatorio')?.value;
        const preset = presets.find(item => (legacy ? item.dataset.treatment === control(row, 'tratamiento')?.value.trim() : item.dataset.presetKey === key) && !occupied.has(item.dataset.presetKey));
        if (preset) {
          row.dataset.presetKey = preset.dataset.presetKey; occupied.add(preset.dataset.presetKey);
          if (!legacy) {
            control(row, 'tratamiento').value = preset.dataset.treatment || '';
            if (control(row, 'recomendacion')) control(row, 'recomendacion').value = preset.dataset.plazoLabel || intervalLabel(preset);
            if (hasBase) control(row, 'fecha').value = suggestedDate(form.dataset.reminderBaseDate, preset.dataset);
          }
        }
        else delete row.dataset.presetKey;
      });
      syncPresets();
    }

    function update() {
      const active = rowList();
      const prepared = active.filter(row => legacy ? control(row, 'tratamiento')?.value.trim() : control(row, 'tipo_recordatorio')?.value);
      if (saveButton) saveButton.disabled = !hasBase || form.dataset.reminderUncertain === 'true'
        || !prepared.some(row => control(row, 'fecha')?.value && control(row, 'hora')?.value && control(row, 'periodo')?.value);
      if (review) review.disabled = prepared.length === 0;
      if (reviewCount) reviewCount.textContent = String(prepared.length);
      if (count) count.textContent = prepared.length ? `${prepared.length} seguimiento${prepared.length === 1 ? '' : 's'} preparado${prepared.length === 1 ? '' : 's'}` : 'Seleccione un tipo de recordatorio';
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
      readonlyNames.forEach(name => { const field = control(row, name); if (field) field.disabled = true; });
      rows.append(row);
      renumber();
      return row;
    }

    form.addEventListener('click', event => {
      if (event.target.closest('[data-review-reminders]')) {
        event.preventDefault();
        const first = rowList().find(row => legacy ? control(row, 'tratamiento')?.value.trim() : control(row, 'tipo_recordatorio')?.value);
        if (first) { first.setAttribute('tabindex', '-1'); first.focus({ preventScroll: true }); first.scrollIntoView({ behavior: 'smooth', block: 'start' }); }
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
      if (!hasBase) { preset.checked = false; feedback('Complete la fecha de atención antes de seleccionar recordatorios.'); return; }
      const existing = rowList().find(row => row.dataset.presetKey === preset.dataset.presetKey);
      if (!preset.checked) {
        if (existing) { if (rowList().length === 1) resetRow(existing); else existing.remove(); }
        renumber(); update();
        return;
      }
      let date;
      try { date = suggestedDate(legacy ? form.dataset.reminderToday : form.dataset.reminderBaseDate, preset.dataset); }
      catch (error) { preset.checked = false; feedback(error.message); return; }
      const row = existing || rowList().find(candidate => candidate.dataset.presetKey === undefined && emptyRow(candidate)) || addRow();
      if (!row) { preset.checked = false; return; }
      row.dataset.presetKey = preset.dataset.presetKey;
      if (!legacy) control(row, 'tipo_recordatorio').value = preset.dataset.presetKey;
      control(row, 'tratamiento').value = preset.dataset.treatment || '';
      if (control(row, 'recomendacion')) control(row, 'recomendacion').value = preset.dataset.plazoLabel || intervalLabel(preset);
      control(row, 'fecha').value = date;
      const note = control(row, 'nota');
      if (note && !note.value.trim()) note.value = `Seguimiento recomendado en ${intervalLabel(preset)} desde la atención.`;
      renumber(); update();
    });
    form.addEventListener('input', event => {
      // Native checkboxes emit input before change; leave the pending selection intact.
      if (event.target.closest('[data-reminder-preset]')) return;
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
    return {
      attentionValue: form.dataset.reminderAttentionValue || '',
      rows: [...form.querySelectorAll('[data-reminder-rows] [data-reminder-row]')].map(row => ({
        fields: [...row.querySelectorAll('input, select, textarea')].filter(control => control.name && (form.dataset.reminderMode === 'legacy' || !['tratamiento[]', 'fecha[]', 'recomendacion[]'].includes(control.name)))
          .map(control => ({ name: control.name, value: control.value })),
      })),
    };
  }

  function restoreCalendarForm(form, snapshot) {
    const api = form?._specialtyReminderRows;
    if (!api || !snapshot?.rows?.length || snapshot.attentionValue !== (form.dataset.reminderAttentionValue || '')) return;
    while (api.rowList().length < snapshot.rows.length) { if (!api.addRow()) break; }
    while (api.rowList().length > snapshot.rows.length) api.rowList().at(-1).remove();
    snapshot.rows.forEach((saved, index) => {
      const row = api.rowList()[index];
      if (!row) return;
      saved.fields.forEach(field => {
        const target = api.control(row, field.name.replace(/\[\]$/, ''));
        if (target) target.value = field.value;
      });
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
    const form = body.querySelector(FORM);
    if (form) {
      form.dataset.reminderUncertain = String(uncertain.has(currentURL));
      form._specialtyReminderRows?.update();
    }
    if (uncertainTypes.has(currentURL)) body.querySelectorAll(`${TYPE_FORM} button[type="submit"]`).forEach(button => { button.disabled = true; });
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
      const isType = event.target.matches(TYPE_FORM);
      if (!isType && !event.target.matches(FORM)) return;
      event.preventDefault();
      if (!posting && !(isType ? uncertainTypes : uncertain).has(currentURL) && event.target.reportValidity()) save(event.target, isType);
    });
    dialog.addEventListener('click', event => {
      const link = event.target.closest?.('[data-reminder-create-type]');
      if (!link) return;
      event.preventDefault();
      const section = body.querySelector('[data-reminder-type-builder]');
      if (section) { section.open = true; section.querySelector('[name="nombre"]')?.focus(); section.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }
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
    const checkingType = uncertainTypes.has(currentURL);
    const captureMode = new root.URL(currentURL).searchParams.get('captura') === '1';
    setNotice([checking ? (captureMode ? CAPTURE_POST_UNCERTAIN : POST_UNCERTAIN) : '', checkingType ? TYPE_UNCERTAIN : ''].filter(Boolean).join(' '));
    body.textContent = '';
    const loading = root.document.createElement('p'); loading.className = 'specialty-reminder-loading'; loading.textContent = 'Cargando recordatorios…'; body.append(loading);
    body.setAttribute('aria-busy', 'true'); refreshButton.disabled = true;
    const timeout = root.setTimeout(() => activeController.abort(), 15000);
    try {
      const payload = await requestJSON(currentURL, { signal: activeController.signal });
      if (requestId !== generation || !dialog.open) return;
      // A capture-only dialog intentionally has no previous-reminder list.
      // Reloading that catalogue cannot confirm an uncertain earlier write.
      if (!captureMode) uncertain.delete(currentURL);
      uncertainTypes.delete(currentURL);
      render(payload);
      restoreSnapshot(previous);
      if (checking || checkingType) setNotice([
        checking ? (captureMode ? CAPTURE_POST_UNCERTAIN : 'La programación anterior no se pudo confirmar. Revise la lista antes de programar el mismo recordatorio otra vez.') : '',
        checkingType ? 'La creación anterior no se pudo confirmar. Revise el catálogo antes de crear el mismo tipo otra vez.' : '',
      ].filter(Boolean).join(' '));
    } catch (error) {
      if (requestId === generation && dialog.open) {
        body.replaceChildren(...previousNodes);
        lockUncertainSave();
        setNotice(checking ? (captureMode ? CAPTURE_POST_UNCERTAIN : POST_UNCERTAIN) : checkingType ? TYPE_UNCERTAIN : error.message);
      }
    } finally {
      root.clearTimeout(timeout);
      if (requestId === generation) { body.setAttribute('aria-busy', 'false'); refreshButton.disabled = false; controller = null; }
    }
  }

  function calendarData(form) {
    const data = new root.FormData(form);
    if (form.dataset.reminderMode === 'legacy') {
      data.delete('fecha_atencion'); data.delete('tipo_recordatorio[]');
    } else {
      data.delete('tratamiento[]'); data.delete('fecha[]'); data.delete('recomendacion[]');
    }
    return data;
  }

  async function save(form, isType = false) {
    const unresolved = isType ? uncertainTypes : uncertain;
    if (posting || unresolved.has(currentURL)) return;
    let target;
    try {
      target = safeURL(form.getAttribute('action') || currentURL);
      if (target !== currentURL) throw new RequestError('Los datos del recordatorio cambiaron. Cierre la ventana y vuelva a abrirla antes de enviarlo.');
      if (!isType && form.dataset.reminderMode !== 'legacy' && (!attentionFrom(opener) || attentionFrom(opener) !== form.dataset.reminderAttentionValue)) {
        throw new RequestError('La fecha de atención cambió. Cierre y vuelva a abrir los recordatorios para calcular las fechas nuevas.');
      }
    } catch (error) { setNotice(error.message); return; }
    const previous = isType ? snapshotForm() : null;
    const data = isType ? new root.FormData(form) : calendarData(form);
    if (isType && !data.get('fecha_atencion')) data.delete('fecha_atencion');
    const csrf = form.querySelector('[name="csrfmiddlewaretoken"]')?.value || fallbackCSRF;
    const disabled = [...body.querySelectorAll('input, select, textarea, button')].map(control => [control, control.disabled]);
    const saveButton = form.querySelector('button[type="submit"]');
    const oldLabel = saveButton?.textContent;
    posting = true; controlsBusy(true); setNotice('');
    disabled.forEach(([control]) => { control.disabled = true; });
    if (saveButton) saveButton.textContent = isType ? 'Creando tipo…' : 'Enviando al calendario…';
    const activeController = new root.AbortController();
    const timeout = root.setTimeout(() => activeController.abort(), 20000);
    const uncertainMessage = isType ? TYPE_UNCERTAIN : new root.URL(currentURL).searchParams.get('captura') === '1' ? CAPTURE_POST_UNCERTAIN : POST_UNCERTAIN;
    try {
      const payload = await requestJSON(target, { method: 'POST', data, csrf, signal: activeController.signal, uncertainMessage });
      render(payload);
      if (isType) restoreSnapshot(previous);
      if (payload.ok) body.scrollTop = 0;
      const focusTarget = body.querySelector('[aria-invalid="true"]') || body.querySelector(isType ? '[data-reminder-type-saved]' : '[data-reminder-saved]');
      if (focusTarget) { focusTarget.setAttribute('tabindex', '-1'); focusTarget.focus({ preventScroll: Boolean(payload.ok) }); }
    } catch (error) {
      if (error.uncertain) unresolved.add(currentURL);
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
    try {
      const target = new root.URL(safeURL(button.dataset.remindersUrl));
      target.searchParams.delete('fecha_atencion');
      const attention = attentionFrom(button);
      if (attention) target.searchParams.set('fecha_atencion', attention);
      url = safeURL(target.href);
    } catch (_) { return; }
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

  return { init, safeURL, requestJSON, RequestError, attentionValue, attentionFrom, suggestedDate, wireCalendarForm, snapshotCalendarForm, restoreCalendarForm, calendarData };
});
