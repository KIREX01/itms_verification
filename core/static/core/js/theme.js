/**
 * CLOSE Copilot theme switcher — dark theme by default, persistent across all screens.
 * Uses localStorage key "close-theme" ("dark" | "light") and html[data-theme].
 */
(function () {
    "use strict";
    var KEY = "close-theme";

    function readSaved() {
        try {
            return localStorage.getItem(KEY) === "light" ? "light" : "dark";
        } catch (e) {
            return "dark";
        }
    }

    function syncUI(theme) {
        var isDark = theme !== "light";
        document.documentElement.dataset.theme = isDark ? "dark" : "light";
        document.documentElement.style.colorScheme = isDark ? "dark" : "light";

        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", isDark ? "#0E1013" : "#F2F3F0");

        document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
            var nextLabel = isDark ? "Light theme" : "Dark theme";
            var compactLabel = isDark ? "Light" : "Dark";
            btn.setAttribute("aria-pressed", isDark ? "true" : "false");
            btn.setAttribute("aria-label", "Switch to " + nextLabel.toLowerCase());
            btn.setAttribute("title", "Switch to " + nextLabel.toLowerCase());

            var ico = btn.querySelector(".ico");
            if (ico) {
                ico.classList.toggle("ico-sun", isDark);
                ico.classList.toggle("ico-moon", !isDark);
            }
            var lbl = btn.querySelector("[data-theme-label]");
            if (lbl) {
                lbl.textContent = btn.dataset.themeCompact === "1" ? compactLabel : nextLabel;
            }
        });

        document.querySelectorAll("[data-theme-choice]").forEach(function (btn) {
            var on = btn.dataset.themeChoice === (isDark ? "dark" : "light");
            btn.classList.toggle("active", on);
            btn.setAttribute("aria-checked", on ? "true" : "false");
        });
    }

    function setTheme(theme) {
        var next = theme === "light" ? "light" : "dark";
        try { localStorage.setItem(KEY, next); } catch (e) {}
        syncUI(next);
        return next;
    }

    function toggleTheme() {
        var cur = document.documentElement.dataset.theme === "light" ? "light" : "dark";
        return setTheme(cur === "dark" ? "light" : "dark");
    }

    window.closeTheme = {
        get: function () { return document.documentElement.dataset.theme === "light" ? "light" : "dark"; },
        set: setTheme,
        toggle: toggleTheme,
        sync: function () { syncUI(readSaved()); }
    };
    window.toggleCloseTheme = toggleTheme;
    window.setCloseTheme = setTheme;

    syncUI(readSaved());

    document.addEventListener("DOMContentLoaded", function () {
        syncUI(readSaved());
        document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
            btn.addEventListener("click", toggleTheme);
        });
        document.querySelectorAll("[data-theme-choice]").forEach(function (btn) {
            btn.addEventListener("click", function () { setTheme(btn.dataset.themeChoice); });
        });
    });

    window.addEventListener("storage", function (e) {
        if (e.key === KEY) syncUI(readSaved());
    });
})();
