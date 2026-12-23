/* Mobile product presentation only: keep original fields and save semantics. */
(() => {
  'use strict';
  const form = document.getElementById('mobileProductForm');
  if (!form) return;
  const type = form.querySelector('[name="tipo_item"]');
  const unit = form.querySelector('[name="unidad_medida"]');
  const wrapper = form.querySelector('[data-operation-field="unidad_medida"]');
  const serviceNote = form.querySelector('[data-product-service-note]');
  if (!type || !unit || !wrapper) return;
  let invalidUnit = Boolean(wrapper.querySelector('.mi-error'));
  function sync() {
    // Hidden, not disabled: service posts must retain the original required
    // value. Switching types never erases the unit or any inventory draft.
    wrapper.hidden = type.value === 'servicio' && Boolean(unit.value) && !invalidUnit;
    if (serviceNote) serviceNote.hidden = type.value !== 'servicio';
  }
  unit.addEventListener('invalid', () => { invalidUnit = true; wrapper.hidden = false; });
  unit.addEventListener('change', () => { invalidUnit = false; sync(); });
  type.addEventListener('change', sync);
  window.addEventListener('pageshow', sync);
  sync();
})();
