/* Mobile presentation and request-local limits; canonical forms/permissions/save remain authoritative. */
(() => {
  'use strict';
  document.body.classList.add('ma-mobile-screen');
  document.querySelectorAll('.mi-bottom a.active').forEach(link => { link.classList.remove('active'); link.removeAttribute('aria-current'); });
  const functionsNav = [...document.querySelectorAll('.mi-bottom a')].find(link => link.querySelector('span')?.textContent.trim() === 'Funciones');
  if (functionsNav) { functionsNav.classList.add('active'); functionsNav.setAttribute('aria-current', 'page'); }
  const normalize = value => String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  const rows = [...document.querySelectorAll('[data-annex-row]')];
  const search = document.querySelector('[data-annex-search-input]');
  const filters = [...document.querySelectorAll('[data-annex-format-filter],[data-annex-state-filter]')];
  let format = 'todos';
  let state = '';
  const filterRows = () => {
    const query = normalize(search?.value);
    rows.forEach(row => { row.hidden = !normalize(row.dataset.annexSearch).includes(query) || (format !== 'todos' && row.dataset.annexFormat !== format) || (state && row.dataset.annexState !== state); });
    const visible = rows.filter(row => !row.hidden).length;
    const empty = document.querySelector('[data-annex-filter-empty]');
    if (empty) empty.hidden = !rows.length || visible > 0;
    const count = document.querySelector('[data-annex-visible-count]');
    if (count) count.textContent = visible === rows.length ? '' : `${visible} visibles`;
  };
  search?.addEventListener('input', filterRows);
  filters.forEach(button => button.addEventListener('click', () => {
    format = button.dataset.annexFormatFilter || 'todos'; state = button.dataset.annexStateFilter || '';
    filters.forEach(item => { const active = item === button; item.classList.toggle('active', active); item.setAttribute('aria-pressed', String(active)); });
    filterRows();
  }));
  filterRows();
  const mediaSheet = document.getElementById('annexMediaSheet');
  if (mediaSheet) {
    const image = document.getElementById('annexPreviewImage');
    const video = document.getElementById('annexPreviewVideo');
    document.querySelectorAll('[data-annex-preview]').forEach(button => button.addEventListener('click', () => {
      video.pause(); video.removeAttribute('src'); video.hidden = true;
      image.removeAttribute('src'); image.hidden = true;
      const url = button.dataset.annexPreview;
      document.getElementById('annexMediaTitle').textContent = button.dataset.annexTitle;
      document.getElementById('annexPreviewOpen').href = url;
      if (button.dataset.annexMedia === 'video') { video.src = url; video.hidden = false; }
      else { image.src = url; image.alt = button.dataset.annexTitle; image.hidden = false; }
      mediaSheet.showModal();
    }));
    mediaSheet.addEventListener('close', () => { video.pause(); video.removeAttribute('src'); video.load(); image.removeAttribute('src'); });
  }
  const form = document.getElementById('mobileAnnexForm');
  if (!form || form.__mobileAnnexUIInstalled) return;
  form.__mobileAnnexUIInstalled = true;
  form.querySelectorAll('input[type=datetime-local]').forEach(input => { input.step = '1'; });
  const maxBytes = 200 * 1024 * 1024;
  const mediaBatch = form.getAttribute('data-mobile-annex-upload-kind') === 'media'
    || [...form.elements].some(input => input.type === 'file' && input.name === 'imagen')
      && [...form.elements].some(input => input.type === 'file' && input.name === 'video');
  const policyInput = [...form.querySelectorAll('input[type=file][data-mobile-annex-max-bytes]')]
    .find(input => input.getAttribute('data-mobile-annex-max-bytes') === String(maxBytes));
  let updatePolicy = null;
  let policyStatus = null;
  if (policyInput) {
    const statuses = [...form.querySelectorAll('[data-annex-file-state]')];
    const status = (mediaBatch && statuses.find(node => node.dataset.annexFileState === '__batch'))
      || statuses.find(node => node.dataset.annexFileState === policyInput.id);
    const summary = status?.querySelector('[data-annex-file-name]');
    if (status && summary) {
      policyStatus = status;
      const countAttribute = policyInput.getAttribute('data-mobile-annex-max-files');
      const maxFiles = typeof countAttribute === 'string' && /^(0|[1-9][0-9]*)$/.test(countAttribute)
        && Number.isSafeInteger(Number(countAttribute)) ? Number(countAttribute) : null;
      const details = document.createElement('details'), label = document.createElement('summary'), list = document.createElement('ul');
      details.className = 'mi-summary-note'; details.style.minWidth = '0';
      label.textContent = mediaBatch ? 'Ver fotos y videos seleccionados' : 'Ver documentos seleccionados'; label.style.minHeight = '35px'; label.style.cursor = 'pointer';
      list.style.maxHeight = '180px'; list.style.overflow = 'auto'; list.style.paddingInlineStart = '1.2em';
      details.append(label, list); status.insertAdjacentElement('afterend', details);
      const warning = document.createElement('div');
      warning.className = 'mi-error-box'; warning.hidden = true; warning.tabIndex = -1;
      warning.setAttribute('role', 'alert'); warning.setAttribute('data-annex-upload-error', '');
      form.insertBefore(warning, form.firstChild);
      summary.setAttribute('role', 'status'); summary.setAttribute('aria-live', 'polite');
      let pendingEvent = null;
      const formatMB = bytes => (bytes / 1024 / 1024).toLocaleString('es-HN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
      const collect = () => {
        const result = {count: 0, total: 0, invalid: false, names: []};
        try {
          [...form.elements].forEach(input => {
            if (input.type !== 'file' || !input.name || input.disabled || input.matches?.(':disabled')) return;
            [...(input.files || [])].forEach(file => {
              if (!Number.isSafeInteger(file.size) || file.size < 0 || !Number.isSafeInteger(result.total + file.size)) {
                result.invalid = true; return;
              }
              result.count += 1; result.total += file.size;
              if (result.names.length < 100) result.names.push({name: String(file.name || 'Documento sin nombre'), size: file.size});
            });
          });
        } catch (error) { result.invalid = true; }
        return result;
      };
      const validationMessage = files => {
        if (files.invalid) return `No se pudo comprobar el tamaño de los ${mediaBatch ? 'archivos' : 'documentos'}. Revise la selección antes de guardar.`;
        if (maxFiles !== null && files.count > maxFiles) return `El sistema admite como máximo ${maxFiles} archivos por envío. Seleccionó ${files.count}. Sus datos y selección siguen en pantalla.`;
        if (files.total > maxBytes) {
          const excess = files.total - maxBytes;
          const amount = excess < 1024 ? `${excess} ${excess === 1 ? 'byte' : 'bytes'}` : excess < 1024 * 1024 ? `${Math.ceil(excess / 1024)} KB` : `${formatMB(excess)} MB`;
          return `Los ${mediaBatch ? 'archivos' : 'documentos'} superan el máximo de 200 MB en total por ${amount}. Seleccione menos archivos o ${mediaBatch ? 'archivos' : 'documentos'} más pequeños. Sus datos y selección siguen en pantalla.`;
        }
        return '';
      };
      updatePolicy = () => {
        const files = collect(), message = validationMessage(files);
        const sending = pendingEvent && !pendingEvent.defaultPrevented;
        const noun = mediaBatch ? 'archivo' : 'documento';
        status.hidden = false;
        summary.textContent = sending
          ? `Enviando ${files.count} ${noun}${files.count === 1 ? '' : 's'} (${formatMB(files.total)} MB). No cierre esta pantalla ni repita el envío.`
          : files.count ? `${files.count} ${noun}${files.count === 1 ? ' seleccionado' : 's seleccionados'} · ${formatMB(files.total)} MB de 200 MB permitidos en total.`
            : mediaBatch ? 'Puede seleccionar varias fotos y videos. Máximo 200 MB entre ambos selectores por envío.' : 'Puede seleccionar varios documentos. Máximo 200 MB en total por envío.';
        warning.textContent = message; warning.hidden = !message;
        list.replaceChildren();
        files.names.forEach(file => {
          const item = document.createElement('li'); item.style.overflowWrap = 'anywhere';
          item.textContent = `${file.name} · ${formatMB(file.size)} MB`; list.appendChild(item);
        });
        if (files.count > files.names.length) {
          const item = document.createElement('li'); item.textContent = `Se muestran los primeros 100 nombres de ${files.count} archivos.`; list.appendChild(item);
        }
        details.hidden = !files.count;
      };
      window.addEventListener('submit', event => {
        if (event.target !== form) return;
        // A previous review/validator may have cancelled its event after our
        // window capture listener. That cancelled attempt is not an upload.
        if (pendingEvent?.defaultPrevented) pendingEvent = null;
        if (pendingEvent) { event.preventDefault(); event.stopImmediatePropagation(); return; }
        const files = collect();
        if (validationMessage(files)) {
          event.preventDefault(); event.stopImmediatePropagation(); updatePolicy(); warning.focus();
          try { warning.scrollIntoView({block: 'center'}); } catch (error) { /* Focus remains available. */ }
          return;
        }
        if (!files.count) return;
        pendingEvent = event;
        // Native submit dispatch can checkpoint microtasks between listeners.
        // Inspect cancellation in a task, never assume a Promise runs last.
        setTimeout(() => {
          if (pendingEvent !== event) return;
          if (event.defaultPrevented) pendingEvent = null;
          updatePolicy();
        }, 0);
      }, true);
      form.addEventListener('change', updatePolicy);
      form.addEventListener('clinical:submit-failed', () => { pendingEvent = null; updatePolicy(); });
      form.addEventListener('reset', () => setTimeout(() => { pendingEvent = null; updatePolicy(); }, 0));
      window.addEventListener('pageshow', () => { pendingEvent = null; updatePolicy(); });
      updatePolicy();
    }
  }
  form.querySelectorAll('input[type=file]').forEach(input => {
    const status = [...form.querySelectorAll('[data-annex-file-state]')].find(node => node.dataset.annexFileState === input.id);
    if (!status) return;
    if (status === policyStatus && updatePolicy) {
      status.querySelector('[data-annex-clear-file]').addEventListener('click', () => { input.value = ''; updatePolicy(); });
      return;
    }
    const update = () => {
      const files = [...(input.files || [])]; status.hidden = !files.length;
      const total = files.reduce((sum, file) => sum + (Number.isSafeInteger(file.size) && file.size >= 0 ? file.size : 0), 0);
      const noun = mediaBatch && input.name === 'imagen' ? (files.length === 1 ? 'foto seleccionada' : 'fotos seleccionadas')
        : mediaBatch && input.name === 'video' ? (files.length === 1 ? 'video seleccionado' : 'videos seleccionados')
          : files.length === 1 ? 'archivo seleccionado' : 'archivos seleccionados';
      status.querySelector('[data-annex-file-name]').textContent = files.length === 1
        ? `${files[0].name} · ${(total / 1024 / 1024).toLocaleString('es-HN', { maximumFractionDigits: 2 })} MB seleccionado`
        : files.length ? `${files.length} ${noun} · ${(total / 1024 / 1024).toLocaleString('es-HN', { maximumFractionDigits: 2 })} MB en este selector` : '';
    };
    input.addEventListener('change', update);
    status.querySelector('[data-annex-clear-file]').addEventListener('click', () => { input.value = ''; update(); if (updatePolicy) updatePolicy(); });
    form.addEventListener('reset', () => setTimeout(update, 0));
    update();
  });
})();
