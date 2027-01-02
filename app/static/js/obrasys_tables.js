(function () {
  function syncScrollCue(wrapper) {
    var hasOverflow = wrapper.scrollWidth - wrapper.clientWidth > 2;
    wrapper.classList.toggle("is-scrollable", hasOverflow);
    if (!hasOverflow) {
      wrapper.classList.remove("is-scrolled-end");
      return;
    }
    var atEnd = wrapper.scrollLeft + wrapper.clientWidth >= wrapper.scrollWidth - 2;
    wrapper.classList.toggle("is-scrolled-end", atEnd);
  }

  function syncTruncateTooltips(root) {
    var cells = (root || document).querySelectorAll(
      ".cell-truncate, .cell-truncate-wide, .cell-truncate-sm"
    );
    cells.forEach(function (cell) {
      if (cell.dataset.obrasysManualTitle === "1") {
        return;
      }
      if (cell.getAttribute("title") && !cell.dataset.obrasysAutoTitle) {
        cell.dataset.obrasysManualTitle = "1";
        return;
      }
      var isClipped = cell.scrollWidth > cell.clientWidth + 1;
      if (isClipped) {
        var text = (cell.textContent || "").replace(/\s+/g, " ").trim();
        if (text) {
          cell.setAttribute("title", text);
          cell.dataset.obrasysAutoTitle = "1";
        }
      } else if (cell.dataset.obrasysAutoTitle === "1") {
        cell.removeAttribute("title");
        delete cell.dataset.obrasysAutoTitle;
      }
    });
  }

  function refreshAll() {
    document.querySelectorAll(".table-scroll").forEach(syncScrollCue);
    syncTruncateTooltips(document);
  }

  function initTables() {
    var wrappers = document.querySelectorAll(".table-scroll");
    wrappers.forEach(function (wrapper) {
      wrapper.addEventListener("scroll", function () {
        syncScrollCue(wrapper);
      }, { passive: true });
    });

    // Re-evaluate when tabs become visible or sidebar collapses/expands
    document.addEventListener("click", function (event) {
      if (event.target.closest('[role="tab"], [data-sidebar-toggle], summary')) {
        window.requestAnimationFrame(refreshAll);
        window.setTimeout(refreshAll, 200);
      }
    });

    window.addEventListener("resize", refreshAll, { passive: true });
    refreshAll();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initTables);
  } else {
    initTables();
  }
})();
