const validation = document.querySelector("[data-sourcing-validation]");
const issues = validation?.querySelector("[data-sourcing-issues]");
if (issues) {
  const search = issues.querySelector("[data-sourcing-search]");
  const filter = issues.querySelector("[data-sourcing-filter]");
  const hideResolved = issues.querySelector("[data-sourcing-hide-resolved]");
  const empty = issues.querySelector("[data-sourcing-empty]");
  const rows = issues.querySelector("[data-sourcing-rows]");
  const feedback = validation.querySelector("[data-sourcing-error]");
  const toolbar = validation.querySelector("[data-sourcing-toolbar]");
  const latest = new Map();
  let saving = false;

  function entries(tbody) {
    return [...tbody.querySelectorAll("[data-sourcing-key]")].map((row) => {
      const button = row.querySelector("[data-sourcing-details]");
      return {row, button, detail: button ? row.nextElementSibling : null};
    });
  }

  function expand(entry, open) {
    entry.button.setAttribute("aria-expanded", String(open));
    entry.detail.hidden = !open || entry.row.hidden;
  }

  function applyFilters() {
    const query = search.value.trim().toLowerCase();
    let shown = 0;
    for (const entry of entries(rows)) {
      const {row, button, detail} = entry;
      const status = row.dataset.sourcingIssue;
      const labels = [...row.querySelectorAll("[data-sourcing-label]"),
        ...(detail?.querySelectorAll("[data-sourcing-label]") ?? [])];
      const text = labels.map((label) => label.textContent).join(" ").toLowerCase();
      row.hidden = !text.includes(query) || (filter.value !== "" && status !== filter.value) ||
        (hideResolved.checked && status === "resolved");
      if (!row.hidden) shown++;
      if (button) expand(entry, button.getAttribute("aria-expanded") === "true");
    }
    empty.hidden = shown !== 0;
  }

  function replaceEntry(old, incoming) {
    if (incoming) {
      rows.insertBefore(incoming.row, old?.row ?? null);
      if (incoming.detail) incoming.row.after(incoming.detail);
      if (old?.button?.getAttribute("aria-expanded") === "true" && incoming.button) expand(incoming, true);
    }
    old?.detail?.remove();
    old?.row.remove();
  }

  function fieldVersion(row, name) {
    return row.querySelector("[data-sourcing-form]")?.elements.namedItem(name)?.value;
  }

  function updateRows(incoming, savedKey, groupChanged) {
    latest.clear();
    for (const entry of entries(rows)) {
      const key = entry.row.dataset.sourcingKey;
      const replacement = incoming.get(key);
      if (entry.row.dataset.sourcingIssue === "resolved" && !replacement && !groupChanged) continue;
      if (key !== savedKey && entry.row.dataset.dirty && replacement && fieldVersion(replacement.row, "item_version") !== undefined) {
        entry.row.querySelector("[data-sourcing-form]").elements.namedItem("csrf_token").value =
          fieldVersion(replacement.row, "csrf_token");
        const versionChanged = groupChanged || fieldVersion(entry.row, "item_version") !== fieldVersion(replacement.row, "item_version");
        if (versionChanged) {
          latest.set(key, replacement);
          entry.row.querySelector("[data-sourcing-row-message]").textContent = "Changed on server.";
          entry.row.querySelector("[data-sourcing-reload]").hidden = false;
          entry.row.querySelector("[data-sourcing-form] button").disabled = true;
        }
      } else {
        replaceEntry(entry, replacement);
      }
      incoming.delete(key);
    }
    for (const entry of incoming.values()) replaceEntry(null, entry);
    applyFilters();
  }

  function showError(message) {
    feedback.textContent = message;
    feedback.hidden = !message;
  }

  search.addEventListener("input", applyFilters);
  filter.addEventListener("change", applyFilters);
  hideResolved.addEventListener("change", applyFilters);
  rows.addEventListener("input", (event) => {
    const row = event.target.form?.closest("[data-sourcing-key]");
    if (row) row.dataset.dirty = "true";
  });
  rows.addEventListener("invalid", (event) => {
    const detail = event.target.closest(".bom-split__sourcing-detail");
    const entry = detail && entries(rows).find((candidate) => candidate.detail === detail);
    if (entry) expand(entry, true);
  }, true);
  rows.addEventListener("click", (event) => {
    const row = event.target.closest("[data-sourcing-key]");
    if (!row) return;
    const entry = entries(rows).find((candidate) => candidate.row === row);
    if (event.target.closest("[data-sourcing-details]")) {
      expand(entry, entry.button.getAttribute("aria-expanded") !== "true");
    }
    if (event.target.closest("[data-sourcing-reload]")) {
      replaceEntry(entry, latest.get(row.dataset.sourcingKey));
      latest.delete(row.dataset.sourcingKey);
      applyFilters();
    }
  });

  rows.addEventListener("submit", async (event) => {
    const form = event.target;
    if (!form.matches("[data-sourcing-form]")) return;
    event.preventDefault();
    if (saving) return;
    const row = form.closest("[data-sourcing-key]");
    const button = form.querySelector("button");
    const continueButton = toolbar.querySelector("button");
    button.disabled = true;
    continueButton.disabled = true;
    saving = true;
    showError("");
    try {
      const response = await fetch(form.getAttribute("action") || window.location.href, {
        method: "POST",
        body: new URLSearchParams(new FormData(form)),
        headers: {"X-BOM-Row-Save": "1"},
      });
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const freshRows = page.querySelector("[data-sourcing-rows]");
      const serverError = page.querySelector("[data-sourcing-error], .bom-split__notice[role=alert]");
      if (!freshRows) {
        showError(serverError?.textContent.trim() || "Unable to verify this save. Reload validation before continuing.");
        return;
      }
      showError(serverError?.textContent.trim() || "");
      const newToolbar = page.querySelector("[data-sourcing-toolbar]");
      const groupChanged = toolbar.elements.namedItem("version").value !== newToolbar.elements.namedItem("version").value;
      const incoming = new Map(entries(freshRows).map((entry) => [entry.row.dataset.sourcingKey, entry]));
      updateRows(incoming, response.ok ? row.dataset.sourcingKey : null, groupChanged);
      if (!response.ok && row.isConnected && !latest.has(row.dataset.sourcingKey)) {
        row.querySelector("[data-sourcing-row-message]").textContent = serverError?.textContent.trim() || "Save rejected.";
      }
      for (const marker of ["counts", "status", "permission", "toolbar"]) {
        const current = validation.querySelector(`[data-sourcing-${marker}]`);
        const refreshed = page.querySelector(`[data-sourcing-${marker}]`);
        if (marker === "toolbar") {
          toolbar.elements.namedItem("version").value = refreshed.elements.namedItem("version").value;
          toolbar.elements.namedItem("csrf_token").value = refreshed.elements.namedItem("csrf_token").value;
          continueButton.disabled = refreshed.querySelector("button").disabled;
        } else {
          current.replaceWith(refreshed);
        }
      }
      if (response.ok && !validation.querySelector("[data-sourcing-status]").textContent.trim()) {
        validation.querySelector("[data-sourcing-status]").textContent = `Saved ${row.dataset.sourcingKey}.`;
      }
    } catch {
      showError("Unable to verify this save. Reload validation before continuing.");
    } finally {
      if (button.isConnected && !latest.has(row.dataset.sourcingKey)) button.disabled = false;
      saving = false;
    }
  });
  applyFilters();
}
