(function () {
  function initTabGroup(container) {
    var tabs = Array.prototype.slice.call(container.querySelectorAll('[role="tab"]'));
    var panels = Array.prototype.slice.call(container.querySelectorAll('[role="tabpanel"]'));
    if (!tabs.length || !panels.length) return;

    var storageKey = container.dataset.tabStorageKey || "";

    function activate(targetId, options) {
      options = options || {};
      var matched = false;
      tabs.forEach(function (tab) {
        var isSelected = tab.getAttribute("aria-controls") === targetId;
        tab.setAttribute("aria-selected", isSelected ? "true" : "false");
        tab.classList.toggle("is-active", isSelected);
        if (isSelected) matched = true;
      });
      if (!matched && tabs[0]) {
        targetId = tabs[0].getAttribute("aria-controls");
        tabs[0].setAttribute("aria-selected", "true");
        tabs[0].classList.add("is-active");
      }
      panels.forEach(function (panel) {
        var isVisible = panel.id === targetId;
        panel.hidden = !isVisible;
      });
      if (options.persist !== false && storageKey) {
        try {
          window.sessionStorage.setItem(storageKey, targetId);
        } catch (e) {}
      }
    }

    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        var targetId = tab.getAttribute("aria-controls");
        activate(targetId, { persist: true });
      });
    });

    // Determine initial active tab:
    // 1. Tab containing validation errors (.errorlist)
    // 2. Tab matching current URL hash (e.g. #pagamentos)
    // 3. Stored session tab for this screen
    // 4. Default first tab
    var initialId = null;
    for (var i = 0; i < panels.length; i++) {
      if (panels[i].querySelector(".errorlist, .errors[data-tab-error]")) {
        initialId = panels[i].id;
        break;
      }
    }
    if (!initialId && window.location.hash) {
      var hashId = window.location.hash.slice(1);
      var hashPanel = panels.find(function (p) {
        return p.id === hashId || Boolean(p.querySelector("#" + CSS.escape(hashId)));
      });
      if (hashPanel) {
        initialId = hashPanel.id;
      }
    }
    if (!initialId && storageKey) {
      try {
        var saved = window.sessionStorage.getItem(storageKey);
        if (saved && panels.some(function (p) { return p.id === saved; })) {
          initialId = saved;
        }
      } catch (e) {}
    }
    if (!initialId && tabs[0]) {
      initialId = tabs[0].getAttribute("aria-controls");
    }
    activate(initialId, { persist: false });
  }

  function boot() {
    document.querySelectorAll("[data-ui-tabs]").forEach(initTabGroup);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
