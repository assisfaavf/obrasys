(function () {
  const add = document.getElementById("issue-add-item");
  const template = document.getElementById("issue-item-template");
  const total = document.getElementById("id_form-TOTAL_FORMS");
  const maximum = Number(document.getElementById("id_form-MAX_NUM_FORMS").value);
  add.disabled = Number(total.value) >= maximum;
  add.addEventListener("click", () => {
    const index = Number(total.value);
    if (index >= maximum) return;
    const content = template.content.cloneNode(true);
    for (const field of content.querySelectorAll("[name], [id], [for], [aria-describedby], [aria-controls]")) {
      for (const attr of ["name", "id", "for", "aria-describedby", "aria-controls"]) {
        const value = field.getAttribute(attr);
        if (value) field.setAttribute(attr, value.replaceAll("__prefix__", String(index)));
      }
    }
    for (const search of content.querySelectorAll("[data-material-query]")) search.hidden = false;
    document.getElementById("issue-items").appendChild(content);
    total.value = String(index + 1);
    add.disabled = index + 1 >= maximum;
  });
})();
