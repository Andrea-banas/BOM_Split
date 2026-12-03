const issues = document.querySelector("[data-sourcing-issues]");
if (issues) {
  const search = issues.querySelector("[data-sourcing-search]");
  const filter = issues.querySelector("[data-sourcing-filter]");
  const empty = issues.querySelector("[data-sourcing-empty]");
  const rows = [...issues.querySelectorAll("[data-sourcing-issue]")];
  const labels = rows.map((row) => [...row.querySelectorAll("[data-sourcing-label]")]
    .map((label) => label.textContent).join(" ").toLowerCase());
  function applyFilters() {
    const query = search.value.trim().toLowerCase();
    rows.forEach((row, index) => {
      row.hidden = !labels[index].includes(query) || (filter.value !== "" && row.dataset.sourcingIssue !== filter.value);
    });
    empty.hidden = rows.some((row) => !row.hidden);
  }
  search.addEventListener("input", applyFilters);
  filter.addEventListener("change", applyFilters);
  applyFilters();
}
