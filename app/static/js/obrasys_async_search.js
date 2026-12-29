(function () {
  const DEBOUNCE_MS = 180;
  let instanceCounter = 0;

  function ensureOption(select, value, label) {
    const strVal = String(value);
    for (let i = 0; i < select.options.length; i++) {
      if (select.options[i].value === strVal) {
        if (label) select.options[i].textContent = label;
        return select.options[i];
      }
    }
    const opt = new Option(label || strVal, strVal, false, false);
    select.add(opt);
    return opt;
  }

  function getSelectedLabel(select) {
    if (!select.value) return "";
    const opt = select.options[select.selectedIndex];
    return opt ? (opt.textContent || "").trim() : "";
  }

  function enhanceSelect(select) {
    if (!select || select.tagName !== "SELECT") return;
    if (!select.dataset.asyncSearchUrl) return;
    if (select.dataset.asyncSearchEnhanced === "true") return;
    if (select.closest("template")) return;

    select.dataset.asyncSearchEnhanced = "true";
    const uid = ++instanceCounter;
    const listboxId = "obrasys-ac-list-" + uid;

    // If inside a stock [data-material-picker], hide the legacy client-side filter inputs
    const legacyPicker = select.closest("[data-material-picker]");
    if (legacyPicker) {
      const legacyQuery = legacyPicker.querySelector("[data-material-query]");
      const legacyResults = legacyPicker.querySelector("[data-material-results]");
      if (legacyQuery) legacyQuery.hidden = true;
      if (legacyResults) legacyResults.hidden = true;
    }

    const wrapper = document.createElement("div");
    wrapper.className = "obrasys-autocomplete";

    const controlRow = document.createElement("div");
    controlRow.className = "obrasys-autocomplete-control";

    const input = document.createElement("input");
    input.type = "search";
    input.className = "obrasys-autocomplete-input";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = select.dataset.asyncSearchPlaceholder || "Buscar por codigo ou descricao...";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", listboxId);
    input.setAttribute("aria-label", input.placeholder);

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "obrasys-autocomplete-clear";
    clearBtn.textContent = "×";
    clearBtn.title = "Limpar selecao";
    clearBtn.setAttribute("aria-label", "Limpar selecao");
    clearBtn.hidden = !select.value;

    const status = document.createElement("div");
    status.className = "obrasys-autocomplete-status sr-only";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    const dropdown = document.createElement("div");
    dropdown.className = "obrasys-autocomplete-dropdown";
    dropdown.hidden = true;

    const listbox = document.createElement("ul");
    listbox.id = listboxId;
    listbox.className = "obrasys-autocomplete-list";
    listbox.setAttribute("role", "listbox");

    const loadMoreBtn = document.createElement("button");
    loadMoreBtn.type = "button";
    loadMoreBtn.className = "obrasys-autocomplete-more";
    loadMoreBtn.textContent = "Carregar mais resultados";
    loadMoreBtn.hidden = true;

    dropdown.appendChild(listbox);
    dropdown.appendChild(loadMoreBtn);
    controlRow.appendChild(input);
    controlRow.appendChild(clearBtn);
    wrapper.appendChild(controlRow);
    wrapper.appendChild(dropdown);
    wrapper.appendChild(status);

    select.parentNode.insertBefore(wrapper, select);
    select.classList.add("obrasys-autocomplete-native");
    select.hidden = true;

    // Preserve initial selection text
    if (select.value) {
      input.value = getSelectedLabel(select);
    }

    let items = [];
    let activeIndex = -1;
    let currentPage = 1;
    let hasMore = false;
    let lastQuery = null;
    let debounceTimer = null;
    let activeController = null;
    let isOpen = false;

    function resolveLocationSource() {
      const sourceId = select.dataset.asyncSearchLocationSource;
      if (!sourceId) return null;
      return document.getElementById(sourceId);
    }

    function buildSearchUrl(query, page) {
      const url = new URL(select.dataset.asyncSearchUrl, window.location.origin);
      if (query) url.searchParams.set("q", query);
      if (select.dataset.asyncSearchProject) {
        url.searchParams.set("project", select.dataset.asyncSearchProject);
      }
      if (select.dataset.asyncSearchDiscipline) {
        url.searchParams.set("discipline", select.dataset.asyncSearchDiscipline);
      }
      if (select.dataset.asyncSearchIsSupply !== undefined && select.dataset.asyncSearchIsSupply !== "") {
        url.searchParams.set("is_supply", select.dataset.asyncSearchIsSupply);
      }
      const locEl = resolveLocationSource();
      if (locEl && locEl.value) {
        url.searchParams.set("location", locEl.value);
      }
      url.searchParams.set("page", String(page));
      url.searchParams.set("page_size", "25");
      return url.toString();
    }

    function openDropdown() {
      isOpen = true;
      dropdown.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function closeDropdown() {
      isOpen = false;
      dropdown.hidden = true;
      activeIndex = -1;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function highlightOption(index) {
      const optionNodes = listbox.querySelectorAll("[role='option']");
      if (!optionNodes.length) {
        activeIndex = -1;
        input.removeAttribute("aria-activedescendant");
        return;
      }
      const bounded = Math.max(0, Math.min(index, optionNodes.length - 1));
      activeIndex = bounded;
      optionNodes.forEach(function (node, idx) {
        const isCurrent = idx === bounded;
        node.classList.toggle("is-active", isCurrent);
        node.setAttribute("aria-selected", isCurrent ? "true" : "false");
      });
      const activeNode = optionNodes[bounded];
      input.setAttribute("aria-activedescendant", activeNode.id);
      if (typeof activeNode.scrollIntoView === "function") {
        activeNode.scrollIntoView({ block: "nearest" });
      }
    }

    function selectItem(item) {
      ensureOption(select, item.id, item.label);
      select.value = String(item.id);
      input.value = item.label;
      clearBtn.hidden = false;
      closeDropdown();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    function clearSelection(focusInput) {
      select.value = "";
      input.value = "";
      clearBtn.hidden = true;
      closeDropdown();
      select.dispatchEvent(new Event("change", { bubbles: true }));
      if (focusInput) input.focus();
    }

    function renderItems(append) {
      if (!append) {
        listbox.replaceChildren();
        activeIndex = -1;
      }
      if (!items.length) {
        const empty = document.createElement("li");
        empty.className = "obrasys-autocomplete-empty";
        empty.textContent = "Nenhum resultado encontrado.";
        listbox.appendChild(empty);
        loadMoreBtn.hidden = true;
        status.textContent = "Nenhum resultado encontrado.";
        return;
      }
      const startIndex = append ? listbox.querySelectorAll("[role='option']").length : 0;
      for (let idx = startIndex; idx < items.length; idx++) {
        const item = items[idx];
        const li = document.createElement("li");
        li.id = listboxId + "-opt-" + idx;
        li.className = "obrasys-autocomplete-option";
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", String(item.id) === select.value ? "true" : "false");
        li.textContent = item.label;
        li.addEventListener("mousedown", function (event) {
          event.preventDefault();
          selectItem(item);
        });
        listbox.appendChild(li);
      }
      loadMoreBtn.hidden = !hasMore;
      status.textContent = items.length + " resultado(s) carregado(s).";
    }

    async function fetchResults(query, page, append) {
      const locEl = resolveLocationSource();
      if (locEl && !locEl.value) {
        items = [];
        hasMore = false;
        listbox.replaceChildren();
        const empty = document.createElement("li");
        empty.className = "obrasys-autocomplete-empty";
        empty.textContent = "Selecione primeiro o local de destino.";
        listbox.appendChild(empty);
        loadMoreBtn.hidden = true;
        openDropdown();
        return;
      }

      if (activeController) {
        activeController.abort();
      }
      activeController = new AbortController();

      if (!append) {
        listbox.replaceChildren();
        const loading = document.createElement("li");
        loading.className = "obrasys-autocomplete-loading";
        loading.textContent = "Buscando...";
        listbox.appendChild(loading);
        loadMoreBtn.hidden = true;
        openDropdown();
      } else {
        loadMoreBtn.disabled = true;
        loadMoreBtn.textContent = "Carregando...";
      }

      try {
        const resp = await fetch(buildSearchUrl(query, page), {
          headers: { Accept: "application/json" },
          signal: activeController.signal,
        });
        if (!resp.ok) throw new Error("Search HTTP " + resp.status);
        const data = await resp.json();
        const fetched = Array.isArray(data.results) ? data.results : [];
        items = append ? items.concat(fetched) : fetched;
        currentPage = data.page || page;
        hasMore = Boolean(data.has_more);
        lastQuery = query;
        renderItems(append);
        openDropdown();
      } catch (err) {
        if (err && err.name === "AbortError") return;
        if (!append) {
          listbox.replaceChildren();
          const failed = document.createElement("li");
          failed.className = "obrasys-autocomplete-empty";
          failed.textContent = "Nao foi possivel consultar os itens agora.";
          listbox.appendChild(failed);
        }
        loadMoreBtn.hidden = true;
      } finally {
        loadMoreBtn.disabled = false;
        loadMoreBtn.textContent = "Carregar mais resultados";
      }
    }

    function scheduleSearch(query) {
      if (debounceTimer) window.clearTimeout(debounceTimer);
      debounceTimer = window.setTimeout(function () {
        fetchResults(query.trim(), 1, false);
      }, DEBOUNCE_MS);
    }

    input.addEventListener("focus", function () {
      const selectedLabel = getSelectedLabel(select);
      const query = select.value && input.value.trim() === selectedLabel ? "" : input.value.trim();
      if (!isOpen || lastQuery !== query) {
        fetchResults(query, 1, false);
      }
    });

    input.addEventListener("input", function () {
      if (select.value && input.value.trim() !== getSelectedLabel(select)) {
        select.value = "";
        clearBtn.hidden = true;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      }
      scheduleSearch(input.value);
    });

    input.addEventListener("keydown", function (event) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        if (!isOpen) {
          fetchResults(input.value.trim(), 1, false);
        } else {
          highlightOption(activeIndex + 1);
        }
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        if (isOpen) highlightOption(activeIndex - 1);
      } else if (event.key === "Enter" && isOpen && activeIndex >= 0 && items[activeIndex]) {
        event.preventDefault();
        selectItem(items[activeIndex]);
      } else if (event.key === "Escape") {
        if (isOpen) {
          event.preventDefault();
          closeDropdown();
          if (select.value) {
            input.value = getSelectedLabel(select);
          }
        }
      }
    });

    input.addEventListener("blur", function () {
      window.setTimeout(function () {
        if (wrapper.contains(document.activeElement)) return;
        closeDropdown();
        if (select.value) {
          input.value = getSelectedLabel(select);
        } else {
          input.value = "";
        }
      }, 120);
    });

    clearBtn.addEventListener("click", function () {
      clearSelection(true);
    });

    loadMoreBtn.addEventListener("mousedown", function (event) {
      event.preventDefault();
    });
    loadMoreBtn.addEventListener("click", function () {
      if (hasMore) {
        fetchResults(lastQuery || "", currentPage + 1, true);
      }
    });

    // Keep text input synchronized if external JS updates select.value
    select.addEventListener("change", function () {
      const label = getSelectedLabel(select);
      if (select.value && label) {
        input.value = label;
        clearBtn.hidden = false;
      } else if (!select.value && document.activeElement !== input) {
        input.value = "";
        clearBtn.hidden = true;
      }
    });

    // If tied to a destination location select (e.g. Recebimento sem nota), reset on location change
    const locEl = resolveLocationSource();
    if (locEl) {
      locEl.addEventListener("change", function () {
        items = [];
        lastQuery = null;
        if (!select.value) {
          input.value = "";
          clearBtn.hidden = true;
        }
        closeDropdown();
      });
    }
  }

  function enhanceAll(root) {
    const scope = root || document;
    if (scope.matches && scope.matches("select[data-async-search-url]")) {
      enhanceSelect(scope);
    }
    if (scope.querySelectorAll) {
      scope.querySelectorAll("select[data-async-search-url]").forEach(enhanceSelect);
    }
  }

  function startObserver() {
    if (typeof MutationObserver === "undefined" || !document.body) return;
    const observer = new MutationObserver(function (mutations) {
      for (const mutation of mutations) {
        for (const node of mutation.addedNodes) {
          if (node.nodeType === 1) {
            enhanceAll(node);
          }
        }
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
  }

  window.ObrasysAsyncSearch = {
    enhance: enhanceAll,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      enhanceAll(document);
      startObserver();
    });
  } else {
    enhanceAll(document);
    startObserver();
  }
})();
