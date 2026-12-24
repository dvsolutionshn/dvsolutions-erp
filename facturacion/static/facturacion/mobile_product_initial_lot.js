/* Mobile-only enhancement; the original product/lot services own validation. */
(function () {
  "use strict";
  var form = document.getElementById("mobileProductForm");
  if (!form) return;
  var card = form.querySelector("[data-product-initial-lot]");
  if (!card || card.dataset.initialLotReady === "1") return;
  var mode = card.querySelector('[name="app_initial_lot"]');
  var fields = card.querySelector("[data-initial-lot-fields]");
  var status = card.querySelector("[data-initial-lot-status]");
  var type = form.querySelector('[name="tipo_item"]');
  var inventory = form.querySelector('[name="controla_inventario"]');
  if (!mode || !fields || !type) return;

  var originalModeDisabled = mode.disabled;
  var originalCaption = form.dataset.operationCaption || "";
  var states = Array.prototype.map.call(card.querySelectorAll('input[name^="initial_lot-"],select[name^="initial_lot-"],textarea[name^="initial_lot-"]'), function (control) {
    var wrapper = control.closest("[data-initial-lot-field]");
    return { control: control, disabled: control.disabled, required: wrapper ? wrapper.dataset.initialLotRequired === "1" : control.required };
  });
  var legacy = Array.prototype.filter.call(form.querySelectorAll("[data-operation-field]"), function (wrapper) {
    var name = wrapper.dataset.operationField || "";
    return name === "lote_inicial" || name === "vencimiento_lote_inicial" || name.indexOf("stock_bodega_") === 0;
  }).map(function (wrapper) {
    return { wrapper: wrapper, hidden: wrapper.hidden, controls: Array.prototype.map.call(wrapper.querySelectorAll("input,select,textarea"), function (control) {
      return { control: control, disabled: control.disabled, required: control.required };
    }) };
  });

  function sync() {
    var service = type.value === "servicio";
    if (service) mode.checked = false;
    mode.disabled = originalModeDisabled || service;
    var enabled = !service && !mode.disabled && mode.checked;
    card.hidden = service;
    fields.hidden = !enabled;
    mode.setAttribute("aria-expanded", enabled ? "true" : "false");
    states.forEach(function (state) {
      state.control.disabled = !enabled || state.disabled;
      state.control.required = enabled && !state.disabled && state.required;
    });
    legacy.forEach(function (state) {
      state.wrapper.hidden = enabled || state.hidden;
      if (enabled) state.wrapper.setAttribute("data-initial-lot-legacy-hidden", "");
      else state.wrapper.removeAttribute("data-initial-lot-legacy-hidden");
      state.controls.forEach(function (original) {
        original.control.disabled = enabled || original.disabled;
        original.control.required = !enabled && !original.disabled && original.required;
      });
    });
    form.dataset.initialLotEnabled = enabled ? "1" : "0";
    form.dataset.operationCaption = enabled ? originalCaption + " También se registrará el primer lote con la cantidad indicada en una sola bodega, sin sumarla dos veces." : originalCaption;
    if (status) status.textContent = enabled
      ? inventory && !inventory.checked
        ? "Active «Controla inventario» en los datos del producto para registrar el primer lote. No se ha guardado ningún cambio."
        : "Se revisarán el producto y su primer lote juntos antes de guardar. La cantidad indicada se ingresará una sola vez."
      : "Puede guardar sólo el producto. Los datos del primer lote se conservan mientras siga en esta pantalla, pero no se enviarán si deja esta opción desmarcada.";
  }

  mode.addEventListener("change", sync);
  type.addEventListener("change", sync);
  if (inventory) inventory.addEventListener("change", sync);
  window.addEventListener("pageshow", sync);
  sync();
  card.dataset.initialLotReady = "1";
})();
