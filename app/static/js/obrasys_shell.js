(function () {
  var SIDEBAR_KEY = "obrasys.sidebarCollapsed";
  var THEME_KEY = "obrasys.theme";
  var DESKTOP_MEDIA = window.matchMedia("(min-width: 961px)");
  var root = document.documentElement;

  function isAuthPage() {
    return document.body && document.body.classList.contains("is-auth-page");
  }

  function syncThemeToggle(btn) {
    if (!btn) return;
    var isDark = root.getAttribute("data-theme") === "dark";
    btn.setAttribute("aria-pressed", isDark ? "true" : "false");
    btn.setAttribute("title", isDark ? "Mudar para modo claro" : "Mudar para modo escuro");
  }

  function initThemeToggle() {
    var themeButtons = document.querySelectorAll("[data-theme-toggle]");
    themeButtons.forEach(function (btn) {
      syncThemeToggle(btn);
      btn.addEventListener("click", function () {
        var nextDark = root.getAttribute("data-theme") !== "dark";
        if (nextDark) {
          root.setAttribute("data-theme", "dark");
        } else {
          root.removeAttribute("data-theme");
        }
        try {
          window.localStorage.setItem(THEME_KEY, nextDark ? "dark" : "light");
        } catch (e) {}
        themeButtons.forEach(syncThemeToggle);
      });
    });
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
    initThemeToggle();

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
            window.localStorage.setItem(SIDEBAR_KEY, collapsed ? "1" : "0");
          } catch (e) {}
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
            if (window.localStorage.getItem(SIDEBAR_KEY) === "1") {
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
