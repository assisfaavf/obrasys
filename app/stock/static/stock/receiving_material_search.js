(function () {
  const originalOptions = new WeakMap();

  function normalize(value) {
    return value.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase().trim();
  }

  function enableSearch(root) {
    for (const search of root.querySelectorAll("[data-material-query]")) {
      const picker = search.closest("[data-material-picker]");
      const select = picker ? picker.querySelector("select") : null;
      if (select && select.dataset.asyncSearchUrl) continue;
      search.hidden = false;
    }
  }

  function filterPicker(picker) {
    const query = picker.querySelector("[data-material-query]");
    const select = picker.querySelector("select");
    const results = picker.querySelector("[data-material-results]");
    if (!originalOptions.has(select)) {
      originalOptions.set(select, Array.from(select.options, (option) => ({
        option, label: normalize(option.textContent),
      })));
    }

    const terms = normalize(query.value).split(/\s+/).filter(Boolean);
    const selected = select.value;
    let matches = 0;
    const visible = [];
    for (const { option, label } of originalOptions.get(select)) {
      const match = option.value && terms.every((term) => label.includes(term));
      if (match) matches++;
      if (match || !option.value || option.value === selected) visible.push(option);
    }
    select.replaceChildren(...visible);
    select.value = selected;
    results.textContent = terms.length ? (matches ? matches + " resultado(s)" : "Nenhum material encontrado") : "";
  }

  function fillPicker(picker, catalog, preferred) {
    const select = picker.querySelector("select");
    const row = picker.closest("fieldset");
    const hasDraft = Array.from(row.querySelectorAll("[data-new-material] input, [data-new-material] select"))
      .some((field) => field.value);
    const suggestion = catalog.suggestions[row.dataset.receiptItem];
    select.replaceChildren(new Option("---------", ""), ...catalog.materials.map(
      (material) => new Option(material.label, material.id),
    ));
    select.value = hasDraft ? "" : String(preferred || suggestion || "");
    if (select.selectedIndex === -1) select.value = String(suggestion || "");
    if (select.selectedIndex === -1) select.value = "";
    select.disabled = false;
    originalOptions.delete(select);
    filterPicker(picker);
  }

  function parseDecimalValue(raw) {
    if (raw === null || raw === undefined) return NaN;
    const text = String(raw).trim().replace(",", ".");
    if (!text) return NaN;
    return Number(text);
  }

  function syncAdjustmentFields(row, materialUnits) {
    if (!row || !row.dataset.receiptItem) return;
    const factorToggle = row.querySelector("[data-factor-toggle]");
    const factorGroup = row.querySelector("[data-factor-group]");
    const factorInput = factorGroup ? factorGroup.querySelector("input[name$='-factor']") : null;
    const qtyInput = row.querySelector("input[name$='-quantity']");
    const reasonGroup = row.querySelector("[data-reason-group]");
    const reasonInput = reasonGroup ? reasonGroup.querySelector("input[name$='-reason']") : null;

    if (factorToggle && factorGroup) {
      factorGroup.hidden = !factorToggle.checked;
      if (!factorToggle.checked && factorInput && factorInput.value) {
        factorInput.value = "";
      }
    }

    if (!reasonGroup) return;
    const hasReasonText = Boolean(reasonInput && reasonInput.value.trim());
    const hasReasonError = Boolean(reasonGroup.querySelector(".errorlist"));
    const origQty = parseDecimalValue(row.dataset.originalQuantity);
    const typedQty = qtyInput ? parseDecimalValue(qtyInput.value) : NaN;
    const qtyDiverges = Number.isFinite(typedQty) && Number.isFinite(origQty) && Math.abs(typedQty - origQty) > 1e-9;
    const factorFilled = Boolean(factorToggle && factorToggle.checked && factorInput && factorInput.value.trim());

    const select = row.querySelector("[data-material-picker] select");
    const token = row.querySelector("[data-conversion-token]");
    const sourceUnitId = row.dataset.sourceUnitId || "";
    const selectedMaterialUnit = select && select.value && materialUnits ? (materialUnits[select.value] || "") : "";
    const unitDiffersWithoutRule = Boolean(
      selectedMaterialUnit && sourceUnitId && selectedMaterialUnit !== sourceUnitId && !(token && token.value),
    );

    reasonGroup.hidden = !(qtyDiverges || factorFilled || unitDiffersWithoutRule || hasReasonText || hasReasonError);
  }

  function applyInferredNewMaterial(details) {
    if (!details || !details.open) return;
    const nameInput = details.querySelector("input[name$='-new_material_name']");
    const unitSelect = details.querySelector("select[name$='-new_material_unit']");
    const typeInput = details.querySelector("input[name$='-new_material_item_type']");
    const catInput = details.querySelector("input[name$='-new_material_category']");
    const brandInput = details.querySelector("input[name$='-new_material_brand']");
    const anyFilled = [nameInput, unitSelect, typeInput, catInput, brandInput].some((el) => el && el.value);
    if (anyFilled) return;

    const inferredName = details.dataset.inferredName || "";
    const inferredUnit = details.dataset.inferredUnit || "";
    const inferredType = details.dataset.inferredItemType || "";
    const inferredCat = details.dataset.inferredCategory || "";
    const inferredBrand = details.dataset.inferredBrand || "";
    if (!inferredName && !inferredUnit && !inferredType && !inferredCat && !inferredBrand) return;

    if (nameInput && inferredName) nameInput.value = inferredName;
    if (unitSelect && inferredUnit) unitSelect.value = inferredUnit;
    if (typeInput && inferredType) typeInput.value = inferredType;
    if (catInput && inferredCat) catInput.value = inferredCat;
    if (brandInput && inferredBrand) brandInput.value = inferredBrand;

    const row = details.closest("fieldset");
    const picker = row ? row.querySelector("[data-material-picker]") : null;
    if (picker) {
      const select = picker.querySelector("select");
      if (select && select.value) {
        select.value = "";
        filterPicker(picker);
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }
  }

  const brlFormatter = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

  function updatePriceComparison(row, conversions, historical, priceHistory) {
    if (!row || !row.dataset.receiptItem) return;
    const target = row.querySelector("[data-price-comparison]");
    if (!target) return;
    const rawUnitPrice = parseDecimalValue(row.dataset.originalUnitPrice);
    const origQty = parseDecimalValue(row.dataset.originalQuantity);
    if (!Number.isFinite(rawUnitPrice) || !Number.isFinite(origQty) || origQty <= 0) return;

    const select = row.querySelector("[data-material-picker] select");
    const materialId = select ? select.value : "";
    if (!materialId) {
      target.textContent = "";
      target.className = "muted";
      return;
    }

    const last = (priceHistory || {})[materialId];
    if (!last || !(Number(last.unit_price) > 0)) {
      target.textContent = "Sem histórico anterior de preço para este material.";
      target.className = "muted";
      return;
    }

    const qtyInput = row.querySelector("input[name$='-quantity']");
    const factorToggle = row.querySelector("[data-factor-toggle]");
    const factorInput = row.querySelector("input[name$='-factor']");
    const typedQty = qtyInput ? parseDecimalValue(qtyInput.value) : NaN;
    const typedFactor = (factorToggle && factorToggle.checked && factorInput) ? parseDecimalValue(factorInput.value) : NaN;
    const rule = (conversions || {})[materialId]?.[row.dataset.sourceUnit]
      ?? (historical || {})[row.dataset.receiptItem]?.[materialId];
    const ruleFactor = rule && rule.factor ? parseDecimalValue(rule.factor) : NaN;

    let effectiveQty = origQty;
    if (Number.isFinite(typedQty) && typedQty > 0) {
      effectiveQty = typedQty;
    } else if (Number.isFinite(typedFactor) && typedFactor > 0) {
      effectiveQty = origQty * typedFactor;
    } else if (Number.isFinite(ruleFactor) && ruleFactor > 0) {
      effectiveQty = origQty * ruleFactor;
    }

    const currentPrice = (origQty * rawUnitPrice) / effectiveQty;
    const lastPrice = Number(last.unit_price);
    const deltaPct = ((currentPrice - lastPrice) / lastPrice) * 100;
    const sign = deltaPct > 0.005 ? "+" : "";
    const deltaText = sign + deltaPct.toFixed(2).replace(".", ",") + "%";
    const refParts = [];
    if (last.invoice_number) refParts.push("NF-e " + last.invoice_number);
    if (last.received_on) refParts.push(last.invoice_number ? "em " + last.received_on : last.received_on);
    const refSuffix = refParts.length ? " (" + refParts.join(" ") + ")" : "";

    target.textContent = "";
    target.className = deltaPct > 0.005 ? "errors" : (deltaPct < -0.005 ? "" : "muted");
    target.append(
      document.createTextNode("Último preço pago: "),
      Object.assign(document.createElement("strong"), { textContent: last.formatted_price }),
      document.createTextNode(" / " + (last.unit_code || "") + refSuffix + " · Preço atual (estoque): "),
      Object.assign(document.createElement("strong"), { textContent: brlFormatter.format(currentPrice) }),
      document.createTextNode(" · Variação: "),
      Object.assign(document.createElement("strong"), { textContent: deltaText }),
    );
  }

  function showConversion(picker, conversions, historical, materialUnits, priceHistory) {
    const row = picker.closest("fieldset");
    const token = row.querySelector("[data-conversion-token]");
    if (!token) return;
    const material = picker.querySelector("select").value;
    const rule = conversions[material]?.[row.dataset.sourceUnit] ?? historical[row.dataset.receiptItem]?.[material];
    const description = row.querySelector("[data-conversion-description]");
    token.value = rule?.token ?? "";
    description.textContent = rule?.description ?? "";
    description.hidden = !rule;
    syncAdjustmentFields(row, materialUnits);
    updatePriceComparison(row, conversions, historical, priceHistory);
  }

  const emptyCatalog = { materials: [], material_units: {}, suggestions: {}, conversions: {}, historical_conversions: {}, price_history: {} };

  for (const form of document.querySelectorAll("[data-receipt-catalog]")) {
    const destination = document.getElementById(form.dataset.destinationId);
    const status = form.querySelector("[data-catalog-status]");
    const renderedConversions = document.getElementById("receipt-conversions");
    const renderedHistory = document.getElementById("receipt-historical-conversions");
    const renderedUnits = document.getElementById("receipt-material-units");
    const renderedPrices = document.getElementById("receipt-price-history");
    let conversions = renderedConversions ? JSON.parse(renderedConversions.textContent) : {};
    let historical = renderedHistory ? JSON.parse(renderedHistory.textContent) : {};
    let materialUnits = renderedUnits ? JSON.parse(renderedUnits.textContent) : {};
    let priceHistory = renderedPrices ? JSON.parse(renderedPrices.textContent) : {};
    let catalog = destination.value ? null : emptyCatalog;
    let requestNumber = 0;

    for (const picker of form.querySelectorAll("[data-material-picker]")) {
      showConversion(picker, conversions, historical, materialUnits, priceHistory);
    }
    for (const row of form.querySelectorAll("fieldset[data-receipt-item]")) {
      syncAdjustmentFields(row, materialUnits);
    }
    form.addEventListener("change", (event) => {
      if (event.target.matches("[data-material-picker] select")) {
        showConversion(event.target.closest("[data-material-picker]"), conversions, historical, materialUnits, priceHistory);
      } else if (event.target.matches("[data-factor-toggle], input[name$='-quantity'], input[name$='-factor']")) {
        const row = event.target.closest("fieldset");
        syncAdjustmentFields(row, materialUnits);
        updatePriceComparison(row, conversions, historical, priceHistory);
      }
    });
    form.addEventListener("input", (event) => {
      if (event.target.matches("input[name$='-quantity'], input[name$='-factor'], input[name$='-reason']")) {
        const row = event.target.closest("fieldset");
        syncAdjustmentFields(row, materialUnits);
        updatePriceComparison(row, conversions, historical, priceHistory);
      }
    });
    for (const details of form.querySelectorAll("details[data-new-material]")) {
      details.addEventListener("toggle", () => applyInferredNewMaterial(details));
    }

    form.addEventListener("stock:materials-added", (event) => {
      enableSearch(event.target);
      if (catalog) {
        for (const picker of event.target.querySelectorAll("[data-material-picker]")) {
          fillPicker(picker, catalog, picker.querySelector("select").value);
        }
      }
    });

    destination.addEventListener("change", async () => {
      const number = ++requestNumber;
      const value = destination.value;
      const previous = new Map();
      catalog = emptyCatalog;
      conversions = emptyCatalog.conversions;
      historical = emptyCatalog.historical_conversions;
      materialUnits = emptyCatalog.material_units;
      priceHistory = emptyCatalog.price_history;
      for (const picker of form.querySelectorAll("[data-material-picker]")) {
        const select = picker.querySelector("select");
        previous.set(picker, select.value);
        picker.querySelector("[data-material-query]").value = "";
        fillPicker(picker, catalog, "");
        showConversion(picker, conversions, historical, materialUnits, priceHistory);
      }
      status.textContent = value ? "Carregando materiais do destino..." : "";
      if (!value) return;
      try {
        const url = form.dataset.receiptCatalog.replace(/\/0\/$/, "/" + encodeURIComponent(value) + "/");
        const response = await fetch(url, { headers: { Accept: "application/json" } });
        if (!response.ok) throw new Error("Catalog request failed");
        const loaded = await response.json();
        if (number !== requestNumber) return;
        catalog = loaded;
        conversions = catalog.conversions;
        historical = catalog.historical_conversions;
        materialUnits = catalog.material_units || {};
        priceHistory = catalog.price_history || {};
        for (const picker of form.querySelectorAll("[data-material-picker]")) {
          fillPicker(picker, catalog, previous.get(picker));
          showConversion(picker, conversions, historical, materialUnits, priceHistory);
        }
        status.textContent = catalog.materials.length ? "" : "Nenhum material cadastrado para este destino.";
      } catch {
        if (number === requestNumber) status.textContent = "Não foi possível carregar o catálogo. Selecione o destino novamente.";
      }
    });
  }

  enableSearch(document);
  document.addEventListener("input", (event) => {
    if (event.target.matches("[data-material-query]")) {
      filterPicker(event.target.closest("[data-material-picker]"));
    } else if (event.target.value && event.target.closest("[data-new-material]")) {
      const picker = event.target.closest("fieldset").querySelector("[data-material-picker]");
      const select = picker.querySelector("select");
      select.value = "";
      filterPicker(picker);
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
  document.addEventListener("change", (event) => {
    if (!event.target.value || !event.target.matches("[data-material-picker] select")) return;
    const row = event.target.closest("fieldset");
    for (const field of row.querySelectorAll("[data-new-material] input, [data-new-material] select")) {
      field.value = "";
    }
    const details = row.querySelector("details[data-new-material]");
    if (details) details.open = false;
  });
}());
