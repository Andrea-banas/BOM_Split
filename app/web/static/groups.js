const board = document.querySelector(".bom-split [data-assembly-board]");
if (board) {
  const assemblySearch = board.querySelector("[data-assembly-search]");
  const fullBom = board.hasAttribute("data-full-bom-selection");
  const rows = [...board.querySelectorAll("[data-assembly-row]")];
  if (fullBom) rows.sort((left, right) => Number(left.dataset.assemblyOrder) - Number(right.dataset.assemblyOrder));
  const emptyMessages = [...board.querySelectorAll("[data-assembly-empty]")];
  const destinations = [...board.querySelectorAll("[data-destination]")];
  const continueButton = board.querySelector("[data-full-continue]");
  const labels = rows.map((row) => [...row.querySelectorAll(".bom-split__item, .bom-split__assembly-description")]
    .map((label) => label.textContent).join(" ").toLowerCase());
  const filter = () => {
    const query = assemblySearch.value.trim().toLowerCase();
    rows.forEach((row, index) => {
      row.hidden = !labels[index].includes(query);
    });
    for (const message of emptyMessages) {
      const zone = message.closest("[data-destination]");
      const items = [...zone.querySelectorAll("[data-assembly-row]")];
      message.hidden = (fullBom && !items.length) || items.some((row) => !row.hidden);
      if (fullBom) {
        zone.querySelector("[data-assembly-count]").textContent = items.length;
        zone.querySelector("[data-full-empty]").hidden = items.length > 0;
        if (zone.dataset.destination === "included") {
          const ambiguous = items.some((row) => row.hasAttribute("data-full-ambiguous"));
          continueButton.disabled = !items.length || ambiguous;
          board.querySelector("[data-full-ambiguity-blocker]").hidden = !ambiguous;
        }
      }
    }
  };
  assemblySearch.addEventListener("input", filter);
  filter();

  const form = board.querySelector("[data-transfer-form]");
  const status = board.querySelector("[data-selection-status]");
  let selected = null;
  let dragging = null;
  let submitting = false;
  window.addEventListener("pageshow", () => { submitting = false; });
  if (fullBom) board.addEventListener("submit", (event) => {
    if (submitting || continueButton.disabled) {
      event.preventDefault();
      return;
    }
    submitting = true;
  });

  function canPlace(tile, destination) {
    const target = destination.dataset.destination;
    return tile.dataset.source !== target && (fullBom || !target ||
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
    if (fullBom) {
      const row = tile.closest("[data-assembly-row]");
      const list = destination.querySelector("[data-full-items]");
      const next = rows.slice(rows.indexOf(row) + 1).find((item) => item.parentElement === list);
      const item = tile.dataset.assemblyItem;
      const description = tile.querySelector(".bom-split__assembly-description")?.textContent;
      list.insertBefore(row, next || null);
      tile.dataset.source = target;
      row.querySelector("[data-full-item]").disabled = target !== "included";
      tile.setAttribute("aria-label", `Select ${item} from ${target} assemblies${description ? `, ${description}` : ""}`);
      selectTile(null);
      status.textContent = `Moved ${item} to ${target} assemblies.`;
      filter();
      return;
    }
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
      const tile = selected;
      transfer(tile, event.target.closest("[data-destination]"));
      if (fullBom) tile.focus();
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
    event.dataTransfer.effectAllowed = fullBom ? "move" : "copyMove";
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
      const copy = !fullBom && zone.dataset.destination && (!dragging.dataset.source || event.ctrlKey);
      event.dataTransfer.dropEffect = copy ? "copy" : "move";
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
