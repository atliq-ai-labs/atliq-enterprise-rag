/*!
 * Atliq UI theme switcher (no dependencies).
 * Sets data-theme on <html> from storage or the system, wires every [data-au-theme-toggle],
 * and exposes window.AtliqTheme { get, resolved, set, toggle, onChange, storageKey }.
 *
 * Load it synchronously in <head> to avoid a flash of the wrong theme:
 *   <script src="/static/atliq-ui/theme.js"></script>
 */
(function (global) {
  "use strict";

  var KEY = "atliq-theme";
  var root = document.documentElement;
  var media = global.matchMedia ? global.matchMedia("(prefers-color-scheme: light)") : null;
  var listeners = [];

  function read() {
    try {
      var value = global.localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : null;
    } catch (_) {
      return null;
    }
  }

  function write(value) {
    try {
      if (value) global.localStorage.setItem(KEY, value);
      else global.localStorage.removeItem(KEY);
    } catch (_) {
      /* storage unavailable (private mode, blocked): the choice lasts for this page only */
    }
  }

  function system() {
    return media && media.matches ? "light" : "dark";
  }

  function resolved() {
    var attr = root.getAttribute("data-theme");
    return attr === "light" || attr === "dark" ? attr : system();
  }

  function apply(theme, notify) {
    root.setAttribute("data-theme", theme);
    var buttons = document.querySelectorAll("[data-au-theme-toggle]");
    for (var i = 0; i < buttons.length; i++) {
      var next = theme === "dark" ? "light" : "dark";
      buttons[i].setAttribute("aria-pressed", theme === "light" ? "true" : "false");
      buttons[i].setAttribute("aria-label", "Switch to " + next + " theme");
      buttons[i].setAttribute("title", "Switch to " + next + " theme");
    }
    if (notify) {
      for (var j = 0; j < listeners.length; j++) {
        try {
          listeners[j](theme);
        } catch (_) {
          /* a listener must not break theming */
        }
      }
    }
  }

  var api = {
    storageKey: KEY,
    /** The stored choice ("light" | "dark") or "system" when none is stored. */
    get: function () {
      return read() || "system";
    },
    /** The theme that is actually showing. */
    resolved: resolved,
    /** set("light" | "dark" | "system"). "system" forgets the stored choice and follows the OS. */
    set: function (value) {
      if (value === "light" || value === "dark") {
        write(value);
        apply(value, true);
      } else {
        write(null);
        apply(system(), true);
      }
    },
    toggle: function () {
      api.set(resolved() === "dark" ? "light" : "dark");
    },
    /** Subscribe to changes; returns an unsubscribe function. */
    onChange: function (fn) {
      listeners.push(fn);
      return function () {
        listeners = listeners.filter(function (l) {
          return l !== fn;
        });
      };
    },
  };

  // Initial theme: stored choice, otherwise the system setting.
  apply(read() || system(), false);

  // Follow the system until the person makes an explicit choice.
  if (media) {
    var onSystem = function () {
      if (!read()) apply(system(), true);
    };
    if (media.addEventListener) media.addEventListener("change", onSystem);
    else if (media.addListener) media.addListener(onSystem);
  }

  // Keep several tabs in sync.
  global.addEventListener("storage", function (event) {
    if (event.key === KEY) apply(read() || system(), true);
  });

  // Wire toggles (event delegation, so server-swapped markup keeps working).
  document.addEventListener("click", function (event) {
    var target = event.target;
    var toggle = target && target.closest ? target.closest("[data-au-theme-toggle]") : null;
    if (!toggle) return;
    event.preventDefault();
    api.toggle();
  });
  document.addEventListener("DOMContentLoaded", function () {
    apply(resolved(), false);
  });

  global.AtliqTheme = api;
})(window);
