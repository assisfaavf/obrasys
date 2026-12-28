(function () {
  "use strict";

  function parseNumber(raw) {
    if (raw === null || raw === undefined) return NaN;
    var text = String(raw).trim().replace(",", ".");
    if (!text) return NaN;
    return Number(text);
  }

  function formatBr(value) {
    if (!Number.isFinite(value)) return "0,00";
    return value.toLocaleString("pt-BR", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 3,
    });
  }

  function readBalanceMap() {
    var el = document.getElementById("bulk-item-balances-data");
    if (!el) return {};
    try {
      return JSON.parse(el.textContent || "{}") || {};
    } catch (_err) {
      return {};
    }
  }

  function initBulkBalance(config) {
    var body = document.getElementById(config.bodyId);
    if (!body) return { refreshAll: function () {}, bindRow: function () {} };

    var balanceMap = readBalanceMap();
    var summaryEl = document.getElementById("bulk-excess-summary");
    var sharedJustificationEl = config.sharedJustificationId
      ? document.getElementById(config.sharedJustificationId)
      : null;

    function isRowDeleted(row) {
      if (!row || row.style.display === "none") return true;
      var del = row.querySelector("input[type='checkbox'][name$='-DELETE']");
      return Boolean(del && del.checked);
    }

    function renderBalanceCell(cell, meta, qty, isExcess, excessQty) {
      if (!cell) return;
      cell.textContent = "";

      if (!meta) {
        var emptySpan = document.createElement("span");
        emptySpan.className = "muted";
        emptySpan.textContent = "Selecione um item";
        cell.appendChild(emptySpan);
        return;
      }

      var unitSuffix = meta.unit ? " " + meta.unit : "";
      var available = parseNumber(meta.available);
      var contracted = parseNumber(meta.contracted);
      var consumed = parseNumber(meta.consumed);

      var primary = document.createElement("strong");
      primary.className = isExcess ? "bulk-balance-excess" : "bulk-balance-ok";
      if (isExcess) {
        primary.textContent = "Excedente: +" + formatBr(excessQty) + unitSuffix;
      } else {
        primary.textContent = "Disponivel: " + formatBr(available) + unitSuffix;
      }
      cell.appendChild(primary);

      var metaLine = document.createElement("div");
      metaLine.className = "bulk-balance-meta";
      if (isExcess) {
        metaLine.textContent =
          "Saldo: " + formatBr(available) + unitSuffix + " (de " + formatBr(contracted) + unitSuffix + ")";
      } else {
        metaLine.textContent =
          "Contratado: " + formatBr(contracted) + unitSuffix + " · Medido: " + formatBr(consumed) + unitSuffix;
      }
      cell.appendChild(metaLine);
    }

    function updateRow(row) {
      if (!row) return { isExcess: false, missingJustification: false };
      if (isRowDeleted(row)) {
        row.classList.remove("is-excess-row");
        return { isExcess: false, missingJustification: false };
      }

      var select = row.querySelector("select[name$='-item']");
      var qtyInput = row.querySelector("input[name$='-qty_period']");
      var cell = row.querySelector(".bulk-balance-cell");
      var excessBox = row.querySelector(".bulk-row-excess-box");
      var rowJustInput = row.querySelector("textarea[name$='-excess_justification']");
      var hasServerError = Boolean(excessBox && excessBox.querySelector(".errorlist"));

      var itemId = select ? String(select.value || "") : "";
      var meta = itemId ? balanceMap[itemId] : null;
      var qty = qtyInput ? parseNumber(qtyInput.value) : NaN;
      var available = meta ? parseNumber(meta.available) : NaN;

      var isExcess = Boolean(meta && Number.isFinite(qty) && qty > 0 && qty > available + 1e-9);
      var excessQty = isExcess ? Math.max(qty - available, 0) : 0;

      renderBalanceCell(cell, meta, qty, isExcess, excessQty);
      row.classList.toggle("is-excess-row", isExcess);

      var rowJustVal = rowJustInput ? rowJustInput.value.trim() : "";
      var sharedJustVal = sharedJustificationEl ? sharedJustificationEl.value.trim() : "";

      if (excessBox) {
        var shouldShow = isExcess || hasServerError || Boolean(rowJustVal);
        excessBox.hidden = !shouldShow;
      }

      return {
        isExcess: isExcess,
        missingJustification: isExcess && !rowJustVal && !sharedJustVal,
        label: meta ? meta.eap_code + " - " + meta.description : "",
      };
    }

    function refreshAll() {
      var rows = body.querySelectorAll("tr");
      var excessCount = 0;
      var missingCount = 0;

      rows.forEach(function (row) {
        var result = updateRow(row);
        if (result.isExcess) excessCount += 1;
        if (result.missingJustification) missingCount += 1;
      });

      if (summaryEl) {
        if (excessCount === 0) {
          summaryEl.hidden = true;
          summaryEl.textContent = "";
        } else {
          summaryEl.hidden = false;
          var itemWord = excessCount === 1 ? "item ultrapassa" : "itens ultrapassam";
          if (missingCount > 0) {
            summaryEl.className = "bulk-excess-summary bulk-excess-summary--warn";
            summaryEl.textContent =
              excessCount +
              " " +
              itemWord +
              " o saldo contratual (" +
              missingCount +
              " sem justificativa). Preencha a justificativa na linha destacada ou no campo geral acima.";
          } else {
            summaryEl.className = "bulk-excess-summary bulk-excess-summary--ready";
            summaryEl.textContent =
              excessCount + " " + itemWord + " o saldo contratual — justificativa informada.";
          }
        }
      }
    }

    function bindRow(row) {
      if (!row || row.dataset.bulkBalanceBound === "1") return;
      row.dataset.bulkBalanceBound = "1";

      var select = row.querySelector("select[name$='-item']");
      var qtyInput = row.querySelector("input[name$='-qty_period']");
      var rowJustInput = row.querySelector("textarea[name$='-excess_justification']");

      if (select) select.addEventListener("change", refreshAll);
      if (qtyInput) {
        qtyInput.addEventListener("input", refreshAll);
        qtyInput.addEventListener("change", refreshAll);
      }
      if (rowJustInput) {
        rowJustInput.addEventListener("input", refreshAll);
      }
    }

    if (sharedJustificationEl) {
      sharedJustificationEl.addEventListener("input", refreshAll);
    }

    body.querySelectorAll("tr").forEach(bindRow);
    refreshAll();

    return {
      refreshAll: refreshAll,
      bindRow: bindRow,
    };
  }

  window.ObrasysBulkBalance = {
    init: initBulkBalance,
  };
})();
