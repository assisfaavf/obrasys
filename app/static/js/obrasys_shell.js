(function () {
  var STORAGE_KEY = "obrasys.sidebarCollapsed";
  var DESKTOP_MEDIA = window.matchMedia("(min-width: 961px)");

  function applyStoredState() {
    if (document.body.classList.contains("is-auth-page")) {
      return;
    }
    try {
      if (DESKTOP_MEDIA.matches && window.localStorage.getItem(STORAGE_KEY) === "1") {
        document.body.classList.add("sidebar-collapsed");
      }
    } catch (e) {
      // Ignore storage errors in restricted contexts.
    }
  }

  function closeMobileDrawer() {
    document.body.classList.remove("sidebar-open");
    var toggle = document.querySelector("[data-sidebar-toggle]");
    if (toggle) {
      toggle.setAttribute("aria-expanded", "false");
    }
  }

  function initShell() {
    applyStoredState();

    var toggle = document.querySelector("[data-sidebar-toggle]");
    var backdrop = document.querySelector("[data-sidebar-backdrop]");

    if (toggle) {
      toggle.addEventListener("click", function () {
        if (DESKTOP_MEDIA.matches) {
          var collapsed = document.body.classList.toggle("sidebar-collapsed");
          toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
          try {
            window.localStorage.setItem(STORAGE_KEY, collapsed ? "1" : "0");
          } catch (e) {
            // Ignore storage errors.
          }
        } else {
          var opened = document.body.classList.toggle("sidebar-open");
          toggle.setAttribute("aria-expanded", opened ? "true" : "false");
        }
      });
    }

    if (backdrop) {
      backdrop.addEventListener("click", closeMobileDrawer);
    }

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && document.body.classList.contains("sidebar-open")) {
        closeMobileDrawer();
      }
    });

    if (DESKTOP_MEDIA.addEventListener) {
      DESKTOP_MEDIA.addEventListener("change", function (event) {
        if (event.matches) {
          closeMobileDrawer();
          applyStoredState();
        } else {
          document.body.classList.remove("sidebar-collapsed");
        }
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initShell);
  } else {
    initShell();
  }
})();
