(function () {
  const checkbox = document.getElementById("id_split_destinations");
  const controls = checkbox.form.querySelectorAll("[data-receipt-item-destination]");

  function update() {
    for (const control of controls) {
      control.hidden = !checkbox.checked;
      control.querySelector("select").disabled = !checkbox.checked;
    }
  }

  checkbox.addEventListener("change", update);
  window.addEventListener("pageshow", update);
  update();
})();
