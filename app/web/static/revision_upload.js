const form = document.querySelector(".bom-split [data-revision-upload]");
if (form) {
  const button = form.querySelector('button[type="submit"]');
  const progress = form.querySelector("[data-revision-progress]");
  let submitting = false;
  form.addEventListener("submit", (event) => {
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;
    button.disabled = true;
    progress.hidden = false;
  });
  window.addEventListener("pageshow", () => {
    submitting = false;
    button.disabled = false;
    progress.hidden = true;
  });
  for (const zone of form.querySelectorAll("[data-revision-drop]")) {
    const input = zone.querySelector('input[type="file"]');
    const list = zone.querySelector("[data-revision-files]");
    const status = zone.querySelector("[data-revision-file-status]");
    function showFiles(message = "") {
      list.replaceChildren();
      status.textContent = message;
      for (const [index, file] of [...input.files].entries()) {
        const row = document.createElement("li");
        const label = document.createElement("span");
        label.textContent = `${file.name} · ${file.size.toLocaleString("en")} bytes`;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "bom-split__action";
        remove.textContent = "Remove";
        remove.setAttribute("aria-label", `Remove ${file.name}`);
        remove.addEventListener("click", () => {
          replaceSelection([...input.files].filter((_, position) => position !== index));
          input.focus();
        });
        row.append(label, remove);
        list.append(row);
      }
    }
    function replaceSelection(files) {
      const transfer = new DataTransfer();
      for (const file of files) transfer.items.add(file);
      input.files = transfer.files;
      showFiles();
    }
    input.addEventListener("change", () => showFiles());
    for (const name of ["dragenter", "dragover", "dragleave", "drop"]) {
      zone.addEventListener(name, (event) => {
        event.preventDefault();
        zone.classList.toggle("bom-split__drop--active", name === "dragenter" || name === "dragover");
      });
    }
    zone.addEventListener("drop", (event) => {
      const dropped = [...event.dataTransfer.files];
      if (!input.multiple && dropped.length !== 1) {
        showFiles("Choose exactly one current Oracle TSV.");
        return;
      }
      if (!dropped.length || dropped.some((file) => !file.name.toLowerCase().endsWith(input.accept))) {
        showFiles(`Choose ${input.accept} files for this area.`);
        return;
      }
      const files = input.multiple ? [...input.files, ...dropped] : dropped;
      replaceSelection([...new Map(files.map((file) => [`${file.name}\n${file.size}\n${file.lastModified}`, file])).values()]);
    });
    showFiles();
  }
}
