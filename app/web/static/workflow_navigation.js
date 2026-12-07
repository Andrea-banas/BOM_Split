const workflow = document.querySelector("[data-bom-workflow-page]");
if (workflow) {
  let submittedForm = null;
  let leaving = false;

  function changed(control) {
    if (control.type === "file") return control.files.length > 0;
    if (control.type === "checkbox" || control.type === "radio") return control.checked !== control.defaultChecked;
    if (control instanceof HTMLSelectElement) {
      const expected = [...control.options].filter((option) => option.defaultSelected);
      if (!control.multiple && !expected.length) {
        const first = [...control.options].find((option) => !option.disabled && !option.closest("optgroup[disabled]"));
        if (first) expected.push(first);
      }
      return expected.length !== control.selectedOptions.length ||
        expected.some((option) => !option.selected);
    }
    return control.value !== control.defaultValue;
  }

  function hasDraft() {
    return [...workflow.querySelectorAll('form[method="post"]')].some((form) =>
      form !== submittedForm && (
        form.closest('[data-unverified="true"], [data-conflict="true"][data-dirty="true"]') ||
        [...form.elements].some((control) =>
          control.matches("input, select, textarea") && !control.readOnly &&
          !["hidden", "submit", "button", "reset", "image"].includes(control.type) && changed(control)
        )
      )
    );
  }

  workflow.querySelector("[data-bom-home]").addEventListener("click", (event) => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || !hasDraft()) return;
    if (!window.confirm("You have unsaved changes. Leave this page?")) {
      event.preventDefault();
      return;
    }
    leaving = true;
  });

  document.addEventListener("submit", (event) => {
    // Inline ukládání ruší výchozí odeslání. Jeho rozepsané hodnoty se hlídají dál.
    if (!event.defaultPrevented && workflow.contains(event.target)) submittedForm = event.target;
  });
  window.addEventListener("beforeunload", (event) => {
    if (!leaving && hasDraft()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  window.addEventListener("pageshow", () => {
    submittedForm = null;
    leaving = false;
  });
}
