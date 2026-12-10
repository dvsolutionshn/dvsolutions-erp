/* Saved answers remain enabled for signed clinical drafts; the server controls edits. */
(() => {
  'use strict';
  document.querySelectorAll('[data-specialty-baseline]').forEach(root => {
    if (root.dataset.baselineReady) return;
    root.dataset.baselineReady = '1';
    const panel = root.querySelector('[data-specialty-baseline-editor]');
    const toggle = root.querySelector('[data-specialty-baseline-toggle] input');
    if (!panel) return;
    const other = root.querySelector('[data-specialty-pattern-other]');
    const update = () => {
      panel.hidden = root.dataset.baselineSaved === '1' && !toggle?.checked && root.dataset.baselineReview !== '1';
      if (other) other.hidden = ![...root.querySelectorAll('input')].some(input => input.name === root.dataset.baselinePatternName && input.checked && input.value === 'otro');
    };
    toggle?.addEventListener('change', update);
    root.addEventListener('change', update);
    root.closest('form')?.addEventListener('clinical:draft-restored', update);
    update();
  });
})();
