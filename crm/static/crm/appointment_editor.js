(() => {
  const editor = document.getElementById("editor");
  if (!editor) return;

  const form = editor.querySelector("form");
  const heading = document.getElementById("appointment-editor-title");
  const errorSummary = editor.querySelector("[data-editor-errors]");
  let opener;

  function openEditor(trigger) {
    if (editor.open) return;
    opener = trigger || document.querySelector("[data-open-editor-top]");
    const date = document.getElementById("id_fecha_cita");
    if (editor.dataset.selectedDate && date && !date.value) {
      date.value = editor.dataset.selectedDate;
      date.dispatchEvent(new Event("change", { bubbles: true }));
    }
    editor.showModal();
    document.documentElement.classList.add("appointment-editor-open");
    (errorSummary || heading).focus({ preventScroll: true });
  }

  document.querySelectorAll("[data-open-editor-top]").forEach(trigger => {
    trigger.addEventListener("click", event => {
      event.preventDefault();
      openEditor(trigger);
    });
  });

  editor.querySelectorAll("[data-close-editor]").forEach(button => {
    button.addEventListener("click", () => editor.close());
  });
  editor.addEventListener("close", () => {
    document.documentElement.classList.remove("appointment-editor-open");
    if (editor.dataset.editReturn) {
      window.location.assign(editor.dataset.editReturn);
      return;
    }
    if (window.location.hash === "#editor") {
      history.replaceState(history.state, "", window.location.pathname + window.location.search);
    }
    opener?.focus({ preventScroll: true });
  });

  // An invalid field must be visible before the browser focuses it.
  form.addEventListener("invalid", event => {
    const section = event.target.closest(".appointment-editor-extra, .appointment-editor-patient-fallback");
    if (section) section.open = true;
  }, true);

  if (editor.dataset.autoOpen !== undefined || window.location.hash === "#editor") openEditor();
  window.addEventListener("hashchange", () => {
    if (window.location.hash === "#editor") openEditor();
  });
})();
