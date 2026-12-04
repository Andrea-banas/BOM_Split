const validation = document.querySelector(".bom-split [data-sourcing-validation]");
const issues = validation?.querySelector("[data-sourcing-issues]");
const toolbar = validation?.querySelector("[data-sourcing-toolbar]");
const continueButton = toolbar?.querySelector("button");
if (continueButton) {
  const progress = validation.querySelector("[data-export-progress]");
  let generating = false;
  toolbar.addEventListener("submit", (event) => {
    if (generating || continueButton.disabled) {
      event.preventDefault();
      return;
    }
    generating = true;
    continueButton.disabled = true;
    progress.hidden = false;
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted && generating) {
      generating = false;
      continueButton.disabled = false;
      progress.hidden = true;
    }
  });
}
if (issues) {
  const search = issues.querySelector("[data-sourcing-search]");
  const filter = issues.querySelector("[data-sourcing-filter]");
  const hideResolved = issues.querySelector("[data-sourcing-hide-resolved]");
  const empty = issues.querySelector("[data-sourcing-empty]");
  const rows = issues.querySelector("[data-sourcing-rows]");
  const feedback = validation.querySelector("[data-sourcing-error]");
  const passed = validation.querySelector("[data-sourcing-passed]");
  let busy = false;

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

  function setEditable(form, editable) {
    for (const control of form.elements) {
      if (control.type !== "hidden") control.disabled = !editable;
    }
  }

  function retainDraft(entry, replacement, revision, token, editable) {
    const form = entry.row.querySelector("[data-sourcing-form]");
    const fresh = replacement?.row.dataset;
    const stale = form.elements.namedItem("version").value !== revision ||
      entry.row.dataset.sourcingRevision !== fresh?.sourcingRevision;
    form.elements.namedItem("csrf_token").value = token;
    entry.row.dataset.conflict = String(stale || !editable);
    setEditable(form, !stale && editable);
    const message = entry.row.querySelector("[data-sourcing-row-message]");
    const reload = entry.row.querySelector("[data-sourcing-reload]");
    reload.hidden = !stale && editable && entry.row.dataset.unverified !== "true";
    const status = fresh?.sourcingIssue;
    let notice = "";
    if (stale) {
      if (!fresh) notice = "Conflict: item is no longer in the current validation.";
      else if (status === "resolved") notice = "Conflict: resolved on server.";
      else notice = "Conflict: item or groups changed on server.";
      if (fresh && status !== "missing") {
        notice += `\nCurrent sourcing: ${fresh.sourcingDbSourcing || "—"}\nCurrent material type: ${fresh.sourcingDbMaterial || "—"}`;
      }
    }
    if (!editable) notice += `${notice ? "\n" : ""}Editing is unavailable.`;
    if (entry.row.dataset.unverified === "true") {
      notice += `${notice ? "\n" : ""}Save not verified. Reload this row to check its current state.`;
    }
    message.textContent = notice;
  }

  function updateRows(incoming, discardKey, newToolbar, editable) {
    const revision = newToolbar.elements.namedItem("version").value;
    const token = newToolbar.elements.namedItem("csrf_token").value;
    const groupChanged = toolbar.elements.namedItem("version").value !== revision;
    for (const entry of entries(rows)) {
      const key = entry.row.dataset.sourcingKey;
      const replacement = incoming.get(key);
      if (entry.row.dataset.sourcingIssue === "resolved" && !replacement && !groupChanged) continue;
      if (key !== discardKey && entry.row.dataset.dirty) {
        retainDraft(entry, replacement, revision, token, editable);
      } else {
        replaceEntry(entry, replacement);
      }
      incoming.delete(key);
    }
    for (const entry of incoming.values()) replaceEntry(null, entry);
    toolbar.elements.namedItem("version").value = revision;
    toolbar.elements.namedItem("csrf_token").value = token;
    continueButton.disabled = newToolbar.querySelector("button").disabled;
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
      const body = new URLSearchParams(new FormData(toolbar));
      body.set("action", "snapshot");
      body.set("item", row.dataset.sourcingKey);
      void refresh(row, body, toolbar.getAttribute("action") || window.location.href);
    }
  });

  rows.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("[data-sourcing-form]")) return;
    event.preventDefault();
    const row = form.closest("[data-sourcing-key]");
    if (row.dataset.conflict === "true") return;
    void refresh(row, new URLSearchParams(new FormData(form)), form.getAttribute("action") || window.location.href);
  });

  async function refresh(row, body, url) {
    if (busy) return;
    const item = row.dataset.sourcingKey;
    const form = row.querySelector("[data-sourcing-form]");
    const isSave = body.get("action") === "repair";
    for (const entry of entries(rows)) {
      if (entry.row.dataset.dirty) body.append("tracked_item", entry.row.dataset.sourcingKey);
    }
    if (isSave) setEditable(form, false);
    continueButton.disabled = true;
    busy = true;
    showError("");
    const status = validation.querySelector("[data-sourcing-status]");
    if (status.textContent.startsWith("Saved ")) status.textContent = "";
    try {
      const response = await fetch(url, {
        method: "POST",
        body,
        redirect: "error",
        headers: {"X-BOM-Row-Save": "1"},
      });
      const outcome = response.headers.get("X-BOM-Sourcing-Response");
      if (!outcome && (response.status === 401 || response.status === 403)) {
        for (const {row: other} of entries(rows)) {
          const editForm = other.querySelector("[data-sourcing-form]");
          if (!editForm) continue;
          other.dataset.conflict = "true";
          setEditable(editForm, false);
        }
        showError("Access changed. Reload validation before continuing.");
        return;
      }
      const verified = response.status === 200 && outcome === (isSave ? "saved" : "snapshot");
      const rejected = !response.ok && outcome === "rejected";
      if ((!verified && !rejected) || !response.headers.get("Content-Type")?.includes("text/html")) {
        throw new Error("Unverified sourcing response");
      }
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const freshRows = page.querySelector("[data-sourcing-rows]");
      const state = page.querySelector("[data-sourcing-validation]");
      const newToolbar = page.querySelector("[data-sourcing-toolbar]");
      const refreshed = ["counts", "status", "permission"].map((marker) => page.querySelector(`[data-sourcing-${marker}]`));
      const serverError = page.querySelector("[data-sourcing-error]");
      if (!freshRows || !state || !newToolbar?.elements.namedItem("version") ||
          !newToolbar.elements.namedItem("csrf_token") || !newToolbar.querySelector("button") ||
          refreshed.some((node) => !node) || !serverError ||
          !["true", "false"].includes(state.dataset.sourcingEditable) ||
          !["true", "false"].includes(state.dataset.sourcingValid) ||
          (verified && isSave && state.dataset.sourcingSavedKey !== item)) {
        throw new Error("Incomplete sourcing response");
      }
      const incoming = new Map(entries(freshRows).map((entry) => [entry.row.dataset.sourcingKey, entry]));
      updateRows(incoming, verified ? item : null, newToolbar, state.dataset.sourcingEditable === "true");
      const message = serverError.textContent.trim();
      const clean = state.dataset.sourcingValid === "true";
      const pendingDraft = rows.querySelector('[data-conflict="true"], [data-unverified="true"]');
      const canProceed = clean && !pendingDraft;
      passed.hidden = !canProceed;
      issues.hidden = canProceed;
      continueButton.disabled ||= !canProceed;
      showError(message || (clean && pendingDraft ? "Validation is clear. Review the unresolved drafts before continuing." : ""));
      if (rejected && row.isConnected && row.dataset.conflict !== "true") {
        row.querySelector("[data-sourcing-row-message]").textContent = message || "Save rejected.";
      }
      ["counts", "status", "permission"].forEach((marker, index) => {
        validation.querySelector(`[data-sourcing-${marker}]`).replaceWith(refreshed[index]);
      });
      if (verified && isSave && !clean && !refreshed[1].textContent.trim()) {
        refreshed[1].textContent = `Saved ${item}.`;
      }
    } catch {
      if (isSave && row.isConnected) {
        row.dataset.dirty = "true";
        row.dataset.unverified = "true";
        row.querySelector("[data-sourcing-reload]").hidden = false;
        row.querySelector("[data-sourcing-row-message]").textContent = "Save not verified. Your draft is still here.";
      }
      showError(isSave ? "Unable to verify this save. The draft is still here." : "Unable to reload this row. The draft is still here.");
    } finally {
      if (isSave && row.isConnected && row.dataset.conflict !== "true") setEditable(form, true);
      busy = false;
    }
  }
  applyFilters();
}
