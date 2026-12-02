/* Clinical draft snapshots are private server records, never browser storage. */
(function (root, factory) {
  'use strict';
  if (root.document && root.ClinicalWorkflow) { root.ClinicalWorkflow.init(); return; }
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root.document) {
    root.ClinicalWorkflow = api;
    if (root.document.readyState === 'complete') api.init();
    else {
      root.document.addEventListener('DOMContentLoaded', api.init, {once: true});
      root.addEventListener('load', api.init, {once: true});
    }
  }
})(typeof window !== 'undefined' ? window : globalThis, function (root) {
  'use strict';

  const normalize = (data, names) => {
    const output = Object.create(null);
    names.forEach(name => {
      const value = data && data[name];
      output[name] = (Array.isArray(value) ? value : value == null ? [] : [value]).map(String);
    });
    return output;
  };
  const fingerprint = data => JSON.stringify(data);
  const requestError = (status, detail) => Object.assign(new Error('Clinical draft request failed'), {status, detail});
  const sameFields = (left, right, names) => fingerprint(normalize(left, names)) === fingerprint(normalize(right, names));

  class DraftController {
    constructor(config, adapter) {
      this.config = config;
      this.adapter = adapter;
      this.names = Object.keys(config.allowed_fields || Object.fromEntries((config.fields || []).map(field => [field.name, field.multiple])));
      this.lease = '';
      this.revision = 0;
      this.submission = config.submission || adapter.submission;
      this.updatedAt = null;
      this.initialFields = normalize(config.initial_fields || adapter.read(), this.names);
      this.savedFields = normalize(adapter.read(), this.names);
      this.acknowledged = fingerprint(this.savedFields);
      this.busy = null;
      this.loading = null;
      this.dirty = false;
      this.conflict = false;
      this.closed = false;
      this.stopped = false;
      this.uncertain = null;
      this.lastError = null;
      this.recoveryAvailable = false;
    }

    read() { return normalize(this.adapter.read(), this.names); }
    changed() { return fingerprint(this.read()) !== this.acknowledged; }
    metadata() {
      return {scope: this.config.scope, lease: this.lease, revision: this.revision, submission: this.submission};
    }
    publish() { this.adapter.metadata(this.metadata()); }
    status(kind, extra = {}) {
      if (!this.stopped) this.adapter.status(kind, {updated_at: this.updatedAt, ...extra});
    }

    bootstrap(payload) {
      this.lease = payload.lease || this.lease;
      this.revision = Number(payload.revision || 0);
      this.updatedAt = payload.updated_at || null;
      const remote = normalize({...this.initialFields, ...(payload.fields || {})}, this.names);
      const mustKeepTyped = Boolean(this.config.bound || payload.source_changed || this.adapter.hasEarlyEdits());
      if (payload.restored && !mustKeepTyped) {
        this.savedFields = remote;
        this.adapter.restore(remote);
        this.savedFields = this.read();
        this.acknowledged = fingerprint(this.savedFields);
        this.dirty = false;
        this.status('restored');
      } else if (payload.restored) {
        this.savedFields = remote;
        this.acknowledged = fingerprint(remote);
        this.dirty = this.changed();
        this.recoveryAvailable = this.dirty || Boolean(payload.source_changed);
        this.status(payload.source_changed ? 'source-changed' : this.dirty ? 'pending' : 'saved', {recovery: this.recoveryAvailable});
      } else {
        this.savedFields = this.read();
        this.acknowledged = fingerprint(this.savedFields);
        this.dirty = Boolean(this.config.bound || mustKeepTyped);
        if (this.dirty && this.config.initial_fields) {
          this.acknowledged = fingerprint(normalize(this.config.initial_fields, this.names));
          this.dirty = Boolean(this.config.bound || this.changed());
        }
        this.status(this.dirty ? 'pending' : 'ready');
      }
      this.publish();
      return payload;
    }

    start() {
      if (this.loading) return this.loading;
      if (this.config.bootstrap) {
        this.bootstrap(this.config.bootstrap);
        this.loading = Promise.resolve(this.config.bootstrap);
      } else {
        this.status('loading');
        this.loading = this.adapter.request('GET').then(data => this.bootstrap(data)).catch(error => {
          this.lastError = error;
          this.dirty = true;
          this.status('error');
          throw error;
        });
      }
      return this.loading;
    }

    touch() {
      if (this.stopped) return;
      this.dirty = this.changed();
      if (!this.conflict && !this.closed) this.status(this.dirty ? 'pending' : this.updatedAt ? 'saved' : 'ready', {recovery: this.recoveryAvailable});
    }

    async flush(options = {}) {
      await this.start();
      if (this.closed) throw requestError(410);
      if (this.conflict) throw requestError(409);
      if (this.recoveryAvailable) throw requestError(409);
      if (this.stopped) return;
      if (this.busy) { await this.busy; return this.flush(options); }
      const fields = this.read();
      if (fingerprint(fields) === this.acknowledged && !this.dirty) return;
      this.status('saving');
      const body = {scope: this.config.scope, lease: this.lease, revision: this.revision, fields};
      this.busy = this.adapter.request('POST', body, options).then(data => {
        this.lease = data.lease || this.lease;
        this.revision = Number(data.revision);
        this.updatedAt = data.updated_at || null;
        this.savedFields = fields;
        this.acknowledged = fingerprint(fields);
        this.dirty = this.changed();
        this.lastError = null;
        this.uncertain = null;
        this.recoveryAvailable = false;
        this.publish();
        this.status(this.dirty ? 'pending' : 'saved');
      }).catch(error => {
        this.lastError = error;
        this.dirty = true;
        if (error.status === 409) { this.conflict = true; this.status('conflict'); }
        else if (error.status === 410) { this.closed = true; this.status('closed'); }
        else if (error.status === 403 || error.status === 401) this.status('forbidden');
        else { this.uncertain = fields; this.status('error'); }
        throw error;
      }).finally(() => { this.busy = null; });
      await this.busy;
      if (this.changed() && !this.stopped && options.loop !== false) return this.flush(options);
    }

    async refreshForReview() {
      await this.start();
      return this.adapter.request('GET');
    }

    async resolve(payload, useLocal) {
      if (this.closed) throw requestError(410);
      this.lease = payload.lease;
      this.revision = Number(payload.revision || 0);
      this.updatedAt = payload.updated_at || null;
      this.savedFields = normalize({...this.initialFields, ...(payload.fields || {})}, this.names);
      this.acknowledged = fingerprint(this.savedFields);
      this.conflict = false;
      this.lastError = null;
      this.uncertain = null;
      this.recoveryAvailable = false;
      if (!useLocal) {
        this.adapter.restore(this.savedFields);
        this.savedFields = this.read();
        this.acknowledged = fingerprint(this.savedFields);
        this.dirty = false;
        this.status('restored');
      } else {
        this.dirty = this.changed();
        this.status(this.dirty ? 'pending' : 'saved');
      }
      this.publish();
      if (useLocal && this.dirty) await this.flush();
    }

    async retry() {
      if (this.conflict || this.closed) throw requestError(this.closed ? 410 : 409);
      if (this.lastError) {
        const remote = await this.adapter.request('GET');
        const remoteFields = normalize({...this.savedFields, ...(remote.fields || {})}, this.names);
        const known = sameFields(remoteFields, this.savedFields, this.names);
        const sent = this.uncertain && sameFields(remoteFields, this.uncertain, this.names);
        if (remote.restored && !known && !sent) {
          this.conflict = true;
          this.status('conflict');
          throw requestError(409);
        }
        this.lease = remote.lease;
        this.revision = Number(remote.revision || 0);
        this.updatedAt = remote.updated_at || null;
        if (remote.restored) {
          this.savedFields = remoteFields;
          this.acknowledged = fingerprint(this.savedFields);
        }
        this.lastError = null;
        this.uncertain = null;
        this.dirty = this.changed();
        this.publish();
      }
      return this.flush();
    }

    async prepare() {
      try { await this.flush(); return true; }
      catch (error) {
        if ([401, 403, 409, 410].includes(error.status)) throw error;
        try { await this.retry(); return true; }
        catch (retryError) {
          if ([401, 403, 409, 410].includes(retryError.status) || !this.lease) throw retryError;
          // The original full form remains the explicit save authority. Its
          // server-side revision check still decides whether it may be saved.
          this.status('manual-fallback');
          this.publish();
          return false;
        }
      }
    }
  }

  const controllers = new WeakMap();
  const controlList = (form, name) => [...form.elements].filter(control => control.name === name);
  const makeUUID = () => root.crypto && root.crypto.randomUUID ? root.crypto.randomUUID() : 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, c => {
    const random = root.crypto && root.crypto.getRandomValues ? root.crypto.getRandomValues(new Uint8Array(1))[0] & 15 : Math.floor(Math.random() * 16);
    return (c === 'x' ? random : (random & 3) | 8).toString(16);
  });
  const formattedTime = value => {
    if (!value || !Number.isFinite(new Date(value).getTime())) return '';
    return new Intl.DateTimeFormat('es-HN', {hour: '2-digit', minute: '2-digit', timeZone: 'America/Tegucigalpa'}).format(new Date(value));
  };

  const noApplyTarget = (form, name) => [...form.querySelectorAll('[data-no-aplica-name]')].find(control => control.dataset.noAplicaName === name);
  function readForm(form, names, previous = {}) {
    const data = Object.create(null);
    names.forEach(name => {
      const values = [];
      const controls = controlList(form, name);
      if (!controls.length) {
        const target = noApplyTarget(form, name);
        data[name] = target ? (target.value.trim().toLowerCase() === 'no aplica' ? ['1'] : []) : (previous[name] || []);
        return;
      }
      controls.forEach(control => {
        if (control.disabled || ['file', 'submit', 'button', 'reset'].includes(control.type)) return;
        if ((control.type === 'checkbox' || control.type === 'radio') && !control.checked) return;
        if (control.tagName === 'SELECT' && control.multiple) [...control.selectedOptions].forEach(option => values.push(option.value));
        else values.push(control.value);
      });
      data[name] = values;
    });
    return data;
  }

  function earlyEdits(form, names, initialFields) {
    const present = names.filter(name => controlList(form, name).some(control => !control.disabled));
    if (initialFields) {
      const actual = readForm(form, present), expected = normalize(initialFields, present);
      present.forEach(name => {
        const controls = controlList(form, name);
        if (controls.every(control => ['checkbox', 'radio'].includes(control.type)) && expected[name].length === 1 && expected[name][0] === '' && !actual[name].length) expected[name] = [];
      });
      names.forEach(marker => {
        if ((initialFields[marker] || []).length && !controlList(form, marker).length) {
          const target = noApplyTarget(form, marker);
          if (target && present.includes(target.name)) {
            const value = target.value.trim().toLowerCase();
            expected[target.name] = value === '' || value === 'no aplica' ? actual[target.name] : ['No aplica'];
          }
        }
      });
      if (!sameFields(actual, expected, present)) return true;
    }
    return names.some(name => controlList(form, name).some(control => {
      if (control.disabled || control.type === 'hidden' || control.type === 'file') return false;
      if (control.type === 'checkbox' || control.type === 'radio') return control.value && control.checked !== control.defaultChecked;
      if (control.tagName === 'SELECT') {
        let defaults = [...control.options].filter(option => option.defaultSelected).map(option => option.value);
        if (!defaults.length && !control.multiple && control.options.length) defaults = [control.options[0].value];
        return fingerprint([...control.selectedOptions].map(option => option.value)) !== fingerprint(defaults);
      }
      const fresh = root.document.createElement('input'); fresh.type = control.type || 'text'; fresh.value = control.defaultValue || '';
      const initial = control.tagName === 'TEXTAREA' ? (control.defaultValue || '').replace(/\r\n/g, '\n') : fresh.value;
      return control.value !== initial;
    }));
  }

  function restoreForm(form, fields) {
    const apply = () => {
      Object.entries(fields).forEach(([name, values]) => controlList(form, name).forEach(control => {
      if (control.disabled || control.type === 'file') return;
      if (control.type === 'checkbox' || control.type === 'radio') control.checked = values.includes(control.value);
      else if (control.tagName === 'SELECT' && control.multiple) [...control.options].forEach(option => { option.selected = values.includes(option.value); });
      else control.value = values[0] == null ? '' : values[0];
      }));
      Object.entries(fields).forEach(([name, values]) => {
        if (!controlList(form, name).length && values.length) {
          const target = noApplyTarget(form, name);
          if (target && !target.disabled) target.value = 'No aplica';
        }
      });
    };
    apply();
    Object.keys(fields).forEach(name => controlList(form, name).forEach(control => {
      if (!control.disabled && control.type !== 'file') control.dispatchEvent(new Event('change', {bubbles: true}));
    }));
    // Existing dependency handlers can clear controls when a parent changes.
    // Reapply the snapshot after those handlers establish their visible state.
    apply();
    for (let parent = form.parentElement; parent; parent = parent.parentElement) if (parent.tagName === 'DETAILS') parent.open = true;
    form.dispatchEvent(new CustomEvent('clinical:draft-restored', {bubbles: true}));
  }

  function initForm(node) {
    const form = node.closest('form');
    if (!form || controllers.has(form)) return;
    const json = node.matches('script') ? node : node.querySelector('script[type="application/json"]');
    if (!json) return;
    let config;
    try { config = JSON.parse(json.textContent); } catch (_) { return; }
    if (!config.endpoint || !config.scope) return;
    const endpoint = new URL(config.endpoint, root.location.href);
    if (endpoint.origin !== root.location.origin) return;
    const names = Object.keys(config.allowed_fields || Object.fromEntries((config.fields || []).map(field => [field.name, field.multiple])));
    const metadata = form.querySelector('input[name="' + (config.metadata_name || '_clinical_workflow') + '"]');
    if (!metadata) return;
    let originalMetadata = {};
    try { originalMetadata = JSON.parse(metadata.value || '{}'); } catch (_) { /* New render without metadata. */ }
    const status = form.querySelector('[data-clinical-draft-status]');
    const statusText = status && status.querySelector('[data-clinical-draft-message]');
    const retry = status && status.querySelector('[data-clinical-draft-retry]');
    const review = status && status.querySelector('[data-clinical-draft-review]');
    const attachment = status && status.querySelector('[data-clinical-draft-attachments]');
    let restoring = false, preparing = false, timer = null, preparedFingerprint = null, controller;
    const filesPending = () => [...form.querySelectorAll('input[type="file"]')].some(input => !input.disabled && input.files && input.files.length);
    const showAttachments = () => { if (attachment) attachment.hidden = !filesPending(); };
    const showStatus = (kind, details) => {
      if (status) status.dataset.state = kind;
      const time = formattedTime(details.updated_at);
      const messages = {
        ready: 'Autoguardado listo', loading: 'Preparando borrador…', pending: 'Cambios pendientes de autoguardado', saving: 'Guardando borrador…',
        saved: 'Borrador guardado' + (time ? ' · ' + time : ''), restored: 'Borrador recuperado' + (time ? ' · ' + time : ''),
        error: 'No se pudo guardar el borrador. Lo escrito sigue en esta pantalla.',
        forbidden: 'La sesión o los permisos cambiaron. El borrador no pudo guardarse.',
        conflict: 'Hay un borrador más reciente. No se ha sobrescrito lo escrito aquí.',
        closed: 'Este borrador ya fue guardado como registro. Recarga antes de continuar.',
        'source-changed': 'El registro cambió desde este borrador. Revísalo antes de recuperarlo.',
        'manual-fallback': 'No se confirmó el borrador. Se intentará guardar el formulario completo.'
      };
      if (statusText && statusText.textContent !== messages[kind]) statusText.textContent = messages[kind] || messages.error;
      if (retry) retry.hidden = !['error', 'manual-fallback'].includes(kind);
      if (review) { review.hidden = !(kind === 'conflict' || details.recovery); review.textContent = kind === 'conflict' ? 'Revisar borrador' : 'Recuperar borrador'; }
      showAttachments();
      form.dispatchEvent(new CustomEvent('clinical:draft-state', {bubbles: true, detail: {state: kind, pending: controller && controller.changed()}}));
    };
    const request = async (method, body, options = {}) => {
      const abort = new AbortController(), timeout = root.setTimeout(() => abort.abort(), 12000);
      const headers = {'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'};
      const csrf = form.querySelector('input[name="csrfmiddlewaretoken"]');
      if (csrf) headers['X-CSRFToken'] = csrf.value;
      const target = new URL(endpoint.href);
      if (method === 'GET') target.searchParams.set('scope', config.scope);
      else headers['Content-Type'] = 'application/json';
      const data = body ? JSON.stringify(body) : undefined;
      try {
        const response = await root.fetch(target.href, {method, credentials: 'same-origin', cache: 'no-store', headers, body: data, signal: abort.signal, keepalive: Boolean(options.keepalive && data && new TextEncoder().encode(data).length < 55000)});
        if (response.redirected && new URL(response.url).pathname !== endpoint.pathname) throw requestError(401);
        let payload = {};
        try { payload = await response.json(); } catch (_) { /* Login/technical HTML is never a successful draft. */ }
        if (!response.ok || (method === 'POST' && !Number.isInteger(payload.revision)) || !payload.lease) throw requestError(response.status || 0, payload);
        return payload;
      } catch (error) { if (Number.isInteger(error.status)) throw error; throw requestError(0); }
      finally { root.clearTimeout(timeout); }
    };
    controller = new DraftController(config, {
      submission: originalMetadata.submission || makeUUID(), read: () => readForm(form, names, controller ? controller.savedFields : config.bootstrap && config.bootstrap.fields), hasEarlyEdits: () => earlyEdits(form, names, config.initial_fields),
      restore: fields => { restoring = true; try { restoreForm(form, fields); } finally { restoring = false; } },
      metadata: value => { metadata.value = JSON.stringify(value); }, status: showStatus, request,
    });
    controllers.set(form, controller);
    controller.prepareForSubmit = async () => {
      root.clearTimeout(timer);
      const result = await controller.prepare();
      preparedFingerprint = fingerprint(controller.read());
      return result;
    };
    const schedule = (delay = 850) => {
      root.clearTimeout(timer);
      if (controller.conflict || controller.closed || controller.recoveryAvailable || controller.stopped) return;
      timer = root.setTimeout(() => controller.flush().catch(() => {}), delay);
    };
    const changed = event => {
      if (restoring || event.target === metadata || controller.stopped) return;
      if (!names.includes(event.target.name) && event.target.type !== 'file') return;
      preparedFingerprint = null;
      showAttachments(); controller.touch(); schedule();
    };
    form.addEventListener('input', changed); form.addEventListener('change', changed);
    form.addEventListener('submit', event => {
      if (event.defaultPrevented) return;
      if (controller.closed || controller.conflict) { event.preventDefault(); controller.status(controller.closed ? 'closed' : 'conflict'); return; }
      if (controller.stopped) { event.preventDefault(); event.stopImmediatePropagation(); return; }
      if (preparing) { event.preventDefault(); event.stopImmediatePropagation(); return; }
      if (preparedFingerprint !== fingerprint(controller.read()) && (!controller.lease || controller.busy || controller.recoveryAvailable || controller.dirty || controller.changed())) {
        event.preventDefault(); event.stopImmediatePropagation(); root.clearTimeout(timer); preparing = true;
        const submitter = event.submitter;
        controller.prepareForSubmit().then(() => {
          preparing = false;
          // The standard validators and any pre-save review still run.
          if (submitter && submitter.form === form) form.requestSubmit(submitter); else form.requestSubmit();
        }).catch(() => { preparing = false; form.dispatchEvent(new CustomEvent('clinical:submit-failed', {bubbles: true})); });
        return;
      }
      controller.publish();
      root.queueMicrotask(() => {
        if (!event.defaultPrevented) { controller.stopped = true; root.clearTimeout(timer); }
      });
    }, {capture: true});
    retry && retry.addEventListener('click', () => { retry.disabled = true; controller.retry().catch(() => {}).finally(() => { retry.disabled = false; }); });
    review && review.addEventListener('click', () => reviewDraft(controller, form));
    root.addEventListener('online', () => { if (controller.dirty && !controller.conflict && !controller.closed) controller.retry().catch(() => {}); });
    root.addEventListener('pagehide', () => { if (!controller.stopped && controller.changed()) controller.flush({keepalive: true}).catch(() => {}); });
    root.addEventListener('beforeunload', event => { if (form.dataset.clinicalAllowLeave !== '1' && !controller.stopped && (controller.changed() || filesPending())) { event.preventDefault(); event.returnValue = ''; } });
    root.addEventListener('pageshow', event => {
      if (event.persisted && controller.stopped) {
        controller.stopped = false; controller.closed = true; controller.status('closed');
      }
    });
    controller.start().then(() => { if (controller.dirty && !controller.recoveryAvailable) schedule(); }).catch(() => {});
  }

  function reviewDraft(controller, form) {
    if (controller.closed) return;
    controller.status('loading');
    controller.refreshForReview().then(payload => {
      const dialog = root.document.createElement('dialog'); dialog.className = 'cw-conflict-dialog';
      const heading = root.document.createElement('h2'); heading.textContent = 'Elegir el borrador que quieres conservar';
      const info = root.document.createElement('p'); info.textContent = 'Las dos versiones se muestran para revisarlas. Esta elección cambia el borrador; la nota clínica se guarda al pulsar Guardar.';
      dialog.append(heading, info);
      const grid = root.document.createElement('div'); grid.className = 'cw-conflict-grid';
      const preview = (title, fields) => {
        const box = root.document.createElement('label'), text = root.document.createElement('strong'), area = root.document.createElement('textarea');
        text.textContent = title; area.readOnly = true;
        area.value = Object.entries(normalize(fields, controller.names)).map(([name, values]) => {
          const first = controlList(form, name)[0], label = first && first.labels && first.labels[0];
          return (label ? label.textContent.trim() : name) + ': ' + values.join(', ');
        }).join('\n\n');
        box.append(text, area); return box;
      };
      grid.append(preview('Lo escrito en esta pestaña', controller.read()), preview('Borrador guardado en el servidor', {...controller.initialFields, ...(payload.fields || {})}));
      const buttons = root.document.createElement('div'); buttons.className = 'cw-conflict-actions';
      const action = (label, style, callback) => { const button = root.document.createElement('button'); button.type = 'button'; button.className = style; button.textContent = label; button.addEventListener('click', callback); return button; };
      const finish = () => { dialog.close(); dialog.remove(); };
      buttons.append(
        action('Usar borrador guardado', 'cw-button', () => { finish(); controller.resolve(payload, false).catch(() => {}); }),
        action('Conservar esta pestaña', 'cw-button secondary', () => { finish(); controller.resolve(payload, true).catch(() => {}); }),
        action('Volver sin cambiar', 'cw-button quiet', () => { finish(); controller.status(controller.conflict ? 'conflict' : 'pending', {recovery: controller.recoveryAvailable}); })
      );
      dialog.append(grid, buttons); root.document.body.append(dialog);
      dialog.addEventListener('cancel', () => { controller.status(controller.conflict ? 'conflict' : 'pending', {recovery: controller.recoveryAvailable}); });
      dialog.addEventListener('close', () => dialog.remove(), {once: true}); dialog.showModal();
    }).catch(() => { controller.status(controller.conflict ? 'conflict' : 'error', {recovery: controller.recoveryAvailable}); });
  }

  function highlightSavedRecord() {
    const url = new URL(root.location.href), anchor = /^#clinical-record-([a-z][a-z0-9_.]{0,99})-([1-9][0-9]{0,18})$/.exec(url.hash);
    const model = anchor ? anchor[1] : url.searchParams.get('clinical_saved_model'), id = anchor ? anchor[2] : url.searchParams.get('clinical_saved_id');
    if (!model || !/^[a-z][a-z0-9_.]{0,99}$/.test(model) || !/^[1-9][0-9]{0,18}$/.test(id || '')) return;
    const target = [...root.document.querySelectorAll('[data-clinical-record-id]')].find(node => node.dataset.clinicalRecordId === id && node.dataset.clinicalRecordModel === model);
    if (!target) return;
    for (let node = target; node; node = node.parentElement) if (node.tagName === 'DETAILS') node.open = true;
    target.classList.add('cw-record-saved');
    if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
    target.scrollIntoView({block: 'center', behavior: root.matchMedia && root.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
    target.focus({preventScroll: true});
  }

  function init() {
    if (!root.document) return;
    root.document.querySelectorAll('[data-clinical-workflow-config]').forEach(initForm);
    if (!init.highlighted) { init.highlighted = true; highlightSavedRecord(); }
    const confirmation = root.document.querySelector('[data-clinical-save-confirmation]');
    if (confirmation && !confirmation.dataset.initialized) {
      // ERP content animates with transform, which creates a containing block
      // for fixed descendants. Keep this modal outside that scrolling shell.
      if (confirmation.parentElement !== root.document.body) root.document.body.append(confirmation);
      confirmation.dataset.initialized = '1';
      for (let branch = confirmation; branch.parentElement; branch = branch.parentElement) {
        [...branch.parentElement.children].forEach(sibling => { if (sibling !== branch) sibling.inert = true; });
        if (branch.parentElement === root.document.body) break;
      }
      const ok = confirmation.querySelector('[data-clinical-save-ok]');
      if (ok) {
        ok.focus({preventScroll: true});
        confirmation.addEventListener('keydown', event => {
          if (event.key === 'Escape' || event.key === 'Tab') { event.preventDefault(); ok.focus(); }
        });
      }
    }
  }

  return {
    init, DraftController, normalize, sameFields,
    isEnabled: form => controllers.has(form),
    hasPending: form => { const state = controllers.get(form); return Boolean(form.dataset.clinicalAllowLeave !== '1' && state && !state.stopped && (state.changed() || [...form.querySelectorAll('input[type="file"]')].some(input => input.files && input.files.length))); },
    allowLeave: form => { if (controllers.has(form)) form.dataset.clinicalAllowLeave = '1'; },
    prepare: form => { const state = controllers.get(form); return state ? state.prepareForSubmit() : Promise.resolve(true); },
  };
});
