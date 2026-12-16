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

  function setNotice(text = '') {
    notice.textContent = text;
    notice.hidden = !text;
  }

  function csrfFrom(button) {
    return button.closest('form')?.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';
  }

  function snapshotForm() {
    const form = body.querySelector(FORM);
    if (!form) return [];
    return [...form.elements].filter(control => control.name && !['hidden', 'submit', 'button', 'reset', 'file'].includes(control.type))
      .map(control => ({ name: control.name, value: control.value, checked: control.checked }));
  }

  function restoreSnapshot(snapshot) {
    const form = body.querySelector(FORM);
    if (!form) return;
    snapshot.forEach(saved => [...form.elements].filter(control => control.name === saved.name).forEach(control => {
      if (control.type === 'checkbox' || control.type === 'radio') control.checked = saved.checked;
      else control.value = saved.value;
    }));
  }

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
    const title = doc.createElement('h2'); title.id = 'specialtyRemindersDialogTitle'; title.textContent = 'Recordatorios de tratamiento';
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
    if (saveButton) saveButton.textContent = 'Programando…';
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

  return { init, safeURL, requestJSON, RequestError };
});
