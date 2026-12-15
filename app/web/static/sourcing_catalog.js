const selection = document.querySelector('.bom-split [data-catalog-selection]');
if (selection) {
  const rows = [...selection.querySelectorAll('[data-catalog-item]')];
  const all = selection.querySelector('[data-catalog-all]');
  const button = selection.querySelector('[data-catalog-submit]');
  const count = selection.querySelector('[data-catalog-count]');
  const update = () => {
    const selected = rows.filter((row) => row.checked).length;
    count.textContent = String(selected);
    button.disabled = selected === 0;
    all.checked = rows.length > 0 && selected === rows.length;
    all.indeterminate = selected > 0 && selected < rows.length;
  };
  all.addEventListener('change', () => {
    rows.forEach((row) => { row.checked = all.checked; });
    update();
  });
  rows.forEach((row) => row.addEventListener('change', update));
  window.addEventListener('pageshow', update);
  update();
}
