(function () {
  const STORAGE_KEY = "obrasys_form_scroll";
  const MAX_AGE_MS = 30000;

  function saveScrollPosition() {
    try {
      const payload = {
        path: window.location.pathname,
        y: Math.max(0, Math.round(window.scrollY || window.pageYOffset || 0)),
        ts: Date.now(),
      };
      window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
    } catch (_) {
      // Ignore storage failures in restricted browser modes.
    }
  }

  function restoreScrollPosition() {
    try {
      const raw = window.sessionStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (!saved || saved.path !== window.location.pathname) return;
      window.sessionStorage.removeItem(STORAGE_KEY);
      if (typeof saved.y !== "number" || Date.now() - (saved.ts || 0) > MAX_AGE_MS) return;

      const applyScroll = function () {
        try {
          window.scrollTo({ top: saved.y, left: 0, behavior: "instant" });
        } catch (_) {
          window.scrollTo(0, saved.y);
        }
      };

      applyScroll();
      window.requestAnimationFrame(applyScroll);
    } catch (_) {
      // Ignore malformed storage entries.
    }
  }

  function findFieldContainerForErrorList(errorList) {
    if (!errorList) return null;
    const next = errorList.nextElementSibling;
    if (next && (next.tagName === "P" || next.tagName === "DIV") && next.querySelector("label, input, select, textarea")) {
      return next;
    }
    const parent = errorList.parentElement;
    if (parent && parent.tagName !== "FORM" && parent.querySelector("label, input, select, textarea")) {
      return parent;
    }
    return null;
  }

  function findFieldLabelForErrorList(errorList) {
    const container = findFieldContainerForErrorList(errorList);
    if (!container) return "";
    const label = container.querySelector("label");
    if (!label) return "";
    return (label.textContent || "").replace(/:\s*$/, "").trim();
  }

  function collectErrors() {
    const seen = new Set();
    const items = [];
    let firstFieldErrorEl = null;

    document.querySelectorAll(".errorlist li").forEach(function (li) {
      const text = (li.textContent || "").trim();
      if (!text) return;
      const errorList = li.closest(".errorlist");
      if (!firstFieldErrorEl && errorList) {
        firstFieldErrorEl = errorList;
      }
      const isNonField = errorList && errorList.classList.contains("nonfield");
      const label = !isNonField && errorList ? findFieldLabelForErrorList(errorList) : "";
      const message = label ? label + ": " + text : text;
      if (!seen.has(message)) {
        seen.add(message);
        items.push(message);
      }
    });

    document.querySelectorAll(".messages li.error").forEach(function (li) {
      const text = (li.textContent || "").trim();
      if (text && !seen.has(text)) {
        seen.add(text);
        items.push(text);
      }
    });

    return { items: items, firstFieldErrorEl: firstFieldErrorEl };
  }

  function showErrorPopup(errorItems, firstFieldErrorEl) {
    if (!errorItems.length) return;

    const popup = document.createElement("div");
    popup.className = "obrasys-error-popup";
    popup.setAttribute("role", "alert");
    popup.setAttribute("aria-live", "assertive");

    const header = document.createElement("div");
    header.className = "obrasys-error-popup-header";

    const title = document.createElement("strong");
    title.textContent = "Atenção: verifique os dados informados";

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "obrasys-error-popup-close";
    closeBtn.setAttribute("aria-label", "Fechar alerta");
    closeBtn.textContent = "×";

    const dismiss = function () {
      if (popup.parentNode) {
        popup.parentNode.removeChild(popup);
      }
    };
    closeBtn.addEventListener("click", dismiss);

    header.appendChild(title);
    header.appendChild(closeBtn);
    popup.appendChild(header);

    const list = document.createElement("ul");
    list.className = "obrasys-error-popup-list";
    errorItems.forEach(function (msg) {
      const li = document.createElement("li");
      li.textContent = msg;
      list.appendChild(li);
    });
    popup.appendChild(list);

    if (firstFieldErrorEl) {
      const footer = document.createElement("div");
      footer.className = "obrasys-error-popup-actions";
      const focusBtn = document.createElement("button");
      focusBtn.type = "button";
      focusBtn.className = "obrasys-error-popup-jump";
      focusBtn.textContent = "Ir para o campo com erro";
      focusBtn.addEventListener("click", function () {
        firstFieldErrorEl.scrollIntoView({ behavior: "smooth", block: "center" });
        const container = findFieldContainerForErrorList(firstFieldErrorEl);
        const input = container ? container.querySelector("input, select, textarea") : null;
        if (input && typeof input.focus === "function") {
          input.focus({ preventScroll: true });
        }
      });
      footer.appendChild(focusBtn);
      popup.appendChild(footer);
    }

    document.addEventListener("keydown", function onKeyDown(event) {
      if (event.key === "Escape") {
        dismiss();
        document.removeEventListener("keydown", onKeyDown);
      }
    });

    document.body.appendChild(popup);
  }

  document.addEventListener(
    "submit",
    function (event) {
      const form = event.target;
      if (!form || form.tagName !== "FORM") return;
      const method = (form.getAttribute("method") || "get").toLowerCase();
      if (method === "post") {
        saveScrollPosition();
      }
    },
    true
  );

  function initBackButtons() {
    document.querySelectorAll("[data-obrasys-back]").forEach(function (link) {
      link.addEventListener("click", function (event) {
        if (window.history.length > 1 && document.referrer) {
          try {
            const refUrl = new URL(document.referrer);
            if (refUrl.origin === window.location.origin && refUrl.href !== window.location.href) {
              event.preventDefault();
              window.history.back();
            }
          } catch (err) {
            // Fallback para o href padrao
          }
        }
      });
    });
  }

  function init() {
    restoreScrollPosition();
    initBackButtons();
    const collected = collectErrors();
    showErrorPopup(collected.items, collected.firstFieldErrorEl);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
