/**
 * Page frame (redesign): keeps the phone's bottom tabs in step with the main menu.
 *  - The active tab follows whichever #nav-tab-N has .active (set by switchNavTab in navigation.js).
 *  - The Review count mirrors #badge-nav-queue.
 *  - Choosing a screen from the "More" sheet closes the sheet.
 */
"use strict";

(function () {
    function syncBottomTabs() {
        const active = document.querySelector(".nav-tab-list .nav-tab-item.active");
        const n = active ? active.id.replace("nav-tab-", "") : "";
        document.querySelectorAll(".bottom-tabs [data-tab]").forEach(el => {
            const on = el.dataset.tab === n;
            el.classList.toggle("active", on);
            if (on) el.setAttribute("aria-current", "page"); else el.removeAttribute("aria-current");
        });
    }

    function syncQueueCount() {
        const src = document.getElementById("badge-nav-queue");
        const dst = document.getElementById("badge-bottom-queue");
        if (!src || !dst) return;
        const text = (src.textContent || "").trim();
        dst.textContent = text;
        dst.hidden = !text || text === "0";
    }

    document.addEventListener("DOMContentLoaded", () => {
        const list = document.querySelector(".nav-tab-list");
        if (list) {
            new MutationObserver(syncBottomTabs).observe(list, { subtree: true, attributes: true, attributeFilter: ["class"] });
            list.addEventListener("click", e => {
                if (e.target.closest(".nav-tab-item") && typeof closeMobileMenu === "function") closeMobileMenu();
            });
        }
        const badge = document.getElementById("badge-nav-queue");
        if (badge) new MutationObserver(syncQueueCount).observe(badge, { childList: true, characterData: true, subtree: true });
        syncBottomTabs();
        syncQueueCount();
    });
})();
