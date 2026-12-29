(function () {
  const configEl = document.getElementById("contracted-form-config");
  const dataEl = document.getElementById("contracted-item-balances");
  const additionalDataEl = document.getElementById("contracted-item-additional-materials");
  if (!configEl || !dataEl || !additionalDataEl) return;

  const balances = JSON.parse(dataEl.textContent || "{}");
  const additionalMaterials = JSON.parse(additionalDataEl.textContent || "{}");
  const itemEl = document.getElementById(configEl.dataset.itemId || "");
  const qtyEl = document.getElementById(configEl.dataset.qtyId || "");
  const applicationDateEl = document.getElementById(configEl.dataset.applicationDateId || "");
  const useTodayEl = document.getElementById(configEl.dataset.useTodayId || "");
  const useAdditionalEl = document.getElementById(configEl.dataset.useAdditionalId || "");
  const additionalBlockEl = document.getElementById("contracted-additional-materials-block");
  const additionalSummaryEl = document.getElementById("contracted-additional-materials-summary");
  const additionalListEl = document.getElementById("contracted-additional-materials-list");
  const inlineEl = document.getElementById("contracted-excess-inline");
  const msgEl = document.getElementById("contracted-excess-msg");
  const justificationEl = document.getElementById(configEl.dataset.justificationId || "");
  const todayIso = configEl.dataset.todayIso || "";
  let useAdditionalDirty = configEl.dataset.isBound === "true";

  function parseDecimal(value) {
    if (value === null || value === undefined || value === "") return 0;
    const text = String(value).trim();
    const normalized = text.includes(",")
      ? text.replace(/\./g, "").replace(",", ".")
      : text;
    return Number(normalized) || 0;
  }

  function formatDecimalBr(value, places) {
    const fractionDigits = places === undefined ? 2 : places;
    return Number(value).toLocaleString("pt-BR", {
      minimumFractionDigits: fractionDigits,
      maximumFractionDigits: fractionDigits
    });
  }

  function updateInlineExcess() {
    const selectedItemId = itemEl ? itemEl.value : "";
    const saldoAntes = parseDecimal(balances[selectedItemId] || "0");
    const qtdDigitada = parseDecimal(qtyEl ? qtyEl.value : "0");
    const excedente = Math.max(qtdDigitada - saldoAntes, 0);

    if (excedente > 0) {
      inlineEl.style.display = "block";
      msgEl.textContent = "Excedente detectado: " + formatDecimalBr(excedente);
      if (justificationEl) justificationEl.required = true;
    } else {
      inlineEl.style.display = "none";
      msgEl.textContent = "";
      if (justificationEl) justificationEl.required = false;
    }
  }

  function syncTodayOption() {
    if (!applicationDateEl || !useTodayEl) return;
    if (useTodayEl.checked) {
      applicationDateEl.value = todayIso;
      applicationDateEl.readOnly = true;
    } else {
      applicationDateEl.readOnly = false;
    }
  }

  function updateAdditionalMaterials() {
    if (!itemEl || !useAdditionalEl || !additionalBlockEl || !additionalSummaryEl || !additionalListEl) return;
    const selectedItemId = itemEl.value || "";
    const materials = additionalMaterials[selectedItemId] || [];

    if (!materials.length) {
      additionalBlockEl.style.display = "none";
      additionalSummaryEl.style.display = "none";
      additionalListEl.replaceChildren();
      useAdditionalEl.checked = false;
      return;
    }

    additionalBlockEl.style.display = "block";
    additionalSummaryEl.style.display = "block";
    additionalListEl.replaceChildren();
    materials.forEach(function (material) {
      const itemNode = document.createElement("li");
      itemNode.textContent = material.label + " (" + formatDecimalBr(material.quantity_per_unit, 4) + " por un)";
      additionalListEl.appendChild(itemNode);
    });

    if (!useAdditionalDirty && !useAdditionalEl.checked) {
      useAdditionalEl.checked = true;
    }
  }

  if (itemEl) {
    itemEl.addEventListener("change", function () {
      useAdditionalDirty = false;
      updateInlineExcess();
      updateAdditionalMaterials();
    });
  }
  if (qtyEl) qtyEl.addEventListener("input", updateInlineExcess);
  if (useTodayEl) useTodayEl.addEventListener("change", syncTodayOption);
  if (useAdditionalEl) {
    useAdditionalEl.addEventListener("change", function () {
      useAdditionalDirty = true;
    });
  }
  updateInlineExcess();
  syncTodayOption();
  updateAdditionalMaterials();
})();
