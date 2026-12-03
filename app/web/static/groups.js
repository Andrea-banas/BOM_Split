const assemblySearch = document.querySelector("[data-assembly-search]");
if (assemblySearch) {
  const rows = [...document.querySelectorAll("[data-assembly-row]")];
  const empty = document.querySelector("[data-assembly-empty]");
  const labels = rows.map((row) => row.textContent.toLowerCase());
  const filter = () => {
    const query = assemblySearch.value.trim().toLowerCase();
    rows.forEach((row, index) => {
      row.hidden = !labels[index].includes(query);
    });
    empty.hidden = rows.some((row) => !row.hidden);
  };
  assemblySearch.addEventListener("input", filter);
  filter();
}
