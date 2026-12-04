const board = document.querySelector(".bom-split [data-assembly-board]");
if (board) {
  const assemblySearch = board.querySelector("[data-assembly-search]");
  const rows = [...board.querySelectorAll("[data-assembly-row]")];
  const empty = board.querySelector("[data-assembly-empty]");
  const labels = rows.map((row) => [...row.querySelectorAll(".bom-split__item, .bom-split__assembly-description")]
    .map((label) => label.textContent).join(" ").toLowerCase());
  const filter = () => {
    const query = assemblySearch.value.trim().toLowerCase();
    rows.forEach((row, index) => {
      row.hidden = !labels[index].includes(query);
    });
    empty.hidden = rows.some((row) => !row.hidden);
  };
  assemblySearch.addEventListener("input", filter);
  filter();

  const form = board.querySelector("[data-transfer-form]");
  const status = board.querySelector("[data-selection-status]");
  const destinations = [...board.querySelectorAll("[data-destination]")];
  let selected = null;
  let dragging = null;
  let submitting = false;
  window.addEventListener("pageshow", () => { submitting = false; });

  function canPlace(tile, destination) {
    const target = destination.dataset.destination;
    return tile.dataset.source !== target && (!target ||
      ![...destination.querySelectorAll("[data-assembly-item]")]
        .some((existing) => existing.dataset.assemblyItem === tile.dataset.assemblyItem));
  }

  function selectTile(tile) {
    selected?.setAttribute("aria-pressed", "false");
    selected = tile;
    selected?.setAttribute("aria-pressed", "true");
    status.textContent = selected ? `Selected ${selected.dataset.assemblyItem}. Choose a destination.` : "";
    for (const zone of destinations) {
      zone.querySelector("[data-place]").disabled = !selected || !canPlace(selected, zone);
    }
  }

  function transfer(tile, destination, copy = false) {
    if (submitting || !canPlace(tile, destination)) return;
    const target = destination.dataset.destination;
    const source = tile.dataset.source;
    form.elements.namedItem("target").value = target;
    form.elements.namedItem("source").value = source;
    form.elements.namedItem("item").value = tile.dataset.assemblyItem;
    if (!target) {
      form.elements.namedItem("action").value = "remove";
    } else {
      form.elements.namedItem("action").value = source && !copy ? "move" : "assign";
    }
    submitting = true;
    form.requestSubmit();
  }

  board.addEventListener("click", (event) => {
    const tile = event.target.closest("[data-assembly-item]");
    if (tile) {
      selectTile(tile === selected ? null : tile);
      if (selected && event.detail === 0) board.querySelector("[data-place]:enabled")?.focus();
    } else if (selected && event.target.closest("[data-place]")) {
      transfer(selected, event.target.closest("[data-destination]"));
    }
  });

  board.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && selected) {
      const tile = selected;
      selectTile(null);
      tile.focus();
    }
  });

  board.addEventListener("dragstart", (event) => {
    const tile = event.target.closest("[data-assembly-item]");
    if (!tile) return;
    dragging = tile;
    selectTile(null);
    event.dataTransfer.effectAllowed = "copyMove";
    event.dataTransfer.setData("application/x-bom-assembly", "assembly");
  });
  board.addEventListener("dragend", () => {
    dragging = null;
    destinations.forEach((zone) => zone.classList.remove("bom-split__drop-target--active"));
  });
  for (const zone of destinations) {
    zone.addEventListener("dragover", (event) => {
      if (!dragging || !canPlace(dragging, zone)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = zone.dataset.destination && (!dragging.dataset.source || event.ctrlKey) ? "copy" : "move";
      zone.classList.add("bom-split__drop-target--active");
    });
    zone.addEventListener("dragleave", (event) => {
      if (!zone.contains(event.relatedTarget)) zone.classList.remove("bom-split__drop-target--active");
    });
    zone.addEventListener("drop", (event) => {
      if (!dragging) return;
      event.preventDefault();
      zone.classList.remove("bom-split__drop-target--active");
      transfer(dragging, zone, event.ctrlKey);
    });
  }
}
