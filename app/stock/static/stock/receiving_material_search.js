(function () {
  const originalOptions = new WeakMap();

  function normalize(value) {
    return value.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase().trim();
  }

  function enableSearch(root) {
    for (const search of root.querySelectorAll("[data-material-query]")) {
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

  function showConversion(picker, conversions, historical) {
    const row = picker.closest("fieldset");
    const token = row.querySelector("[data-conversion-token]");
    if (!token) return;
    const material = picker.querySelector("select").value;
    const rule = conversions[material]?.[row.dataset.sourceUnit] ?? historical[row.dataset.receiptItem]?.[material];
    const description = row.querySelector("[data-conversion-description]");
    token.value = rule?.token ?? "";
    description.textContent = rule?.description ?? "";
    description.hidden = !rule;
  }

  const emptyCatalog = { materials: [], suggestions: {}, conversions: {}, historical_conversions: {} };

  for (const form of document.querySelectorAll("[data-receipt-catalog]")) {
    const destination = document.getElementById(form.dataset.destinationId);
    const status = form.querySelector("[data-catalog-status]");
    const renderedConversions = document.getElementById("receipt-conversions");
    const renderedHistory = document.getElementById("receipt-historical-conversions");
    let conversions = renderedConversions ? JSON.parse(renderedConversions.textContent) : {};
    let historical = renderedHistory ? JSON.parse(renderedHistory.textContent) : {};
    let catalog = destination.value ? null : emptyCatalog;
    let requestNumber = 0;

    for (const picker of form.querySelectorAll("[data-material-picker]")) {
      showConversion(picker, conversions, historical);
    }
    form.addEventListener("change", (event) => {
      if (event.target.matches("[data-material-picker] select")) {
        showConversion(event.target.closest("[data-material-picker]"), conversions, historical);
      }
    });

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
      for (const picker of form.querySelectorAll("[data-material-picker]")) {
        const select = picker.querySelector("select");
        previous.set(picker, select.value);
        picker.querySelector("[data-material-query]").value = "";
        fillPicker(picker, catalog, "");
        showConversion(picker, conversions, historical);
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
        for (const picker of form.querySelectorAll("[data-material-picker]")) {
          fillPicker(picker, catalog, previous.get(picker));
          showConversion(picker, conversions, historical);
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
  });
}());
