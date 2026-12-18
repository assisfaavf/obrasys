(function () {
  const form = document.getElementById("stock-movement-form");
  const movementType = form.elements["movement-movement_type"];
  const destinationFields = form.querySelector("[data-movement-destination]");
  const warehouse = form.elements["movement-target_location"];

  function updateDestinationFields() {
    const isTransfer = movementType.value === "TRANSFER";
    destinationFields.hidden = !isTransfer;
    destinationFields.disabled = !isTransfer;
    warehouse.required = isTransfer;
  }

  movementType.addEventListener("change", updateDestinationFields);
  window.addEventListener("pageshow", updateDestinationFields);
  updateDestinationFields();
})();
