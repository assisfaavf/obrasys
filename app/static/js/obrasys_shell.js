(function () {
  var STORAGE_KEY = "obrasys.sidebarCollapsed";
  var DESKTOP_MEDIA = window.matchMedia("(min-width: 961px)");
  var root = document.documentElement;

  function isAuthPage() {
    return document.body && document.body.classList.contains("is-auth-page");
  }

  function syncToggleAria(toggle) {
    if (!toggle) return;
    if (DESKTOP_MEDIA.matches) {
      toggle.setAttribute("aria-expanded", root.classList.contains("sidebar-collapsed") ? "false" : "true");
    } else {
      toggle.setAttribute("aria-expanded", document.body.classList.contains("sidebar-open") ? "true" : "false");
    }
  }

  function closeMobileDrawer(toggle) {
    document.body.classList.remove("sidebar-open");
    syncToggleAria(toggle);
  }

  function initShell() {
    if (isAuthPage()) {
      root.classList.remove("sidebar-collapsed", "sidebar-no-transition");
      return;
    }

    var toggle = document.querySelector("[data-sidebar-toggle]");
    var backdrop = document.querySelector("[data-sidebar-backdrop]");

    if (!DESKTOP_MEDIA.matches) {
      root.classList.remove("sidebar-collapsed");
    }
    syncToggleAria(toggle);

    // Re-enable smooth width transitions only after initial paint settles,
    // preventing open->close flicker during route navigation while collapsed.
    if (root.classList.contains("sidebar-no-transition")) {
      window.requestAnimationFrame(function () {
        window.requestAnimationFrame(function () {
          root.classList.remove("sidebar-no-transition");
        });
      });
    }

    if (toggle) {
      toggle.addEventListener("click", function () {
        if (DESKTOP_MEDIA.matches) {
          var collapsed = root.classList.toggle("sidebar-collapsed");
          syncToggleAria(toggle);
          try {
            window.localStorage.setItem(STORAGE_KEY, collapsed ? "1" : "0");
          } catch (e) {
            // Ignore storage errors.
          }
        } else {
          document.body.classList.toggle("sidebar-open");
          syncToggleAria(toggle);
        }
      });
    }

    if (backdrop) {
      backdrop.addEventListener("click", function () {
        closeMobileDrawer(toggle);
      });
    }

    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && document.body.classList.contains("sidebar-open")) {
        closeMobileDrawer(toggle);
      }
    });

    if (DESKTOP_MEDIA.addEventListener) {
      DESKTOP_MEDIA.addEventListener("change", function (event) {
        if (event.matches) {
          closeMobileDrawer(toggle);
          try {
            if (window.localStorage.getItem(STORAGE_KEY) === "1") {
              root.classList.add("sidebar-collapsed");
            }
          } catch (e) {}
          syncToggleAria(toggle);
        } else {
          root.classList.remove("sidebar-collapsed");
          syncToggleAria(toggle);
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
