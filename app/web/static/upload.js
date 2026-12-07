for (const form of document.querySelectorAll(".bom-split [data-bom-upload]")) {
  const input = form.querySelector('input[type="file"]');
  const zone = form.querySelector("[data-drop-zone]");
  const summary = form.querySelector("[data-file-summary]");
  const remove = form.querySelector("[data-remove-file]");

  function showSelection(message = "") {
    const file = input.files[0];
    summary.textContent = file ? `${file.name} (${file.size.toLocaleString("en")} bytes)` : message;
    summary.hidden = !summary.textContent;
    remove.hidden = !file;
  }

  input.addEventListener("change", () => showSelection());
  remove.addEventListener("click", () => {
    input.value = "";
    showSelection();
    input.focus();
  });
  for (const eventName of ["dragenter", "dragover", "dragleave", "drop"]) {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.toggle("bom-split__drop--active", eventName === "dragenter" || eventName === "dragover");
    });
  }
  zone.addEventListener("drop", (event) => {
    if (event.dataTransfer.files.length !== 1) {
      input.value = "";
      showSelection(form.dataset.singleFileMessage || "Choose exactly one Oracle TSV.");
      return;
    }
    input.files = event.dataTransfer.files;
    showSelection();
  });
  showSelection();
}
