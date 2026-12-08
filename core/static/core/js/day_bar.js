/**
 * Working day bar: the one date control for every tab (per person; stored in the session).
 * Changing it calls setGlobalShiftDate() (pipeline.js), which saves it and fires "shiftDateChanged";
 * every tab listens to that event and reloads for the new day.
 */
"use strict";

function workingDayIso() {
    const info = window.activeShiftDateInfo || {};
    if (info.date && /^\d{4}-\d{2}-\d{2}$/.test(info.date)) return info.date;
    const s = info.suffix || "";
    if (/^\d{6}$/.test(s)) return `20${s.slice(4, 6)}-${s.slice(2, 4)}-${s.slice(0, 2)}`;
    return "";
}

function workingDaySuffix() {
    const info = window.activeShiftDateInfo || {};
    if (info.suffix && /^\d{6}$/.test(info.suffix)) return info.suffix;
    const iso = workingDayIso();
    return iso ? `${iso.slice(8, 10)}${iso.slice(5, 7)}${iso.slice(2, 4)}` : "";
}

function setWorkingDay(value) {
    if (typeof window.setGlobalShiftDate === "function") void window.setGlobalShiftDate(value);
}

function shiftWorkingDay(deltaDays) {
    const iso = workingDayIso();
    const d = iso ? new Date(`${iso}T12:00:00`) : new Date();
    d.setDate(d.getDate() + deltaDays);
    const pad = n => String(n).padStart(2, "0");
    setWorkingDay(`${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`);
}

const pad2 = n => String(n).padStart(2, "0");
const isoOf = d => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
const todayIso = () => isoOf(new Date());

function renderDayBar() {
    const iso = workingDayIso();
    const info = window.activeShiftDateInfo || {};
    const isToday = info.is_today !== undefined ? !!info.is_today : (iso === todayIso());
    const input = document.getElementById("day-bar-input");
    if (input && iso) input.value = iso;
    const text = document.getElementById("day-bar-text");
    if (text) {
        if (iso) {
            const d = new Date(`${iso}T12:00:00`);
            const short = d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" });
            text.textContent = isToday ? `Today, ${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}` : short;
            const btn = document.getElementById("day-bar-button");
            if (btn) btn.setAttribute("aria-label", `Working day: ${d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric" })}. Pick a day`);
        } else {
            text.textContent = "Today";
        }
    }
    const back = document.getElementById("day-bar-today");
    if (back) back.hidden = isToday;
    const bar = document.getElementById("day-bar");
    if (bar) bar.classList.toggle("not-today", !isToday);
    if (dayCalOpen()) renderDayCalendar();
}

/* ---------- Month calendar dropdown ---------- */
let dayCalMonth = null;   // first day of the month shown
let dayCalFocus = null;   // iso of the focused day

function dayCalOpen() {
    const cal = document.getElementById("day-cal");
    return !!(cal && !cal.hidden);
}

function renderDayCalendar() {
    const grid = document.getElementById("day-cal-grid");
    const title = document.getElementById("day-cal-title");
    if (!grid || !dayCalMonth) return;
    const chosen = workingDayIso() || todayIso();
    const today = todayIso();
    title.textContent = dayCalMonth.toLocaleDateString(undefined, { month: "long", year: "numeric" });
    const first = new Date(dayCalMonth.getFullYear(), dayCalMonth.getMonth(), 1, 12);
    const lead = (first.getDay() + 6) % 7;  // Monday first
    const start = new Date(first); start.setDate(1 - lead);
    let html = "";
    for (let i = 0; i < 42; i++) {
        const d = new Date(start); d.setDate(start.getDate() + i);
        const iso = isoOf(d);
        const out = d.getMonth() !== dayCalMonth.getMonth();
        if (i % 7 === 0) html += '<div class="day-cal-row" role="row">';
        const cls = ["day-cal-day", out ? "out" : "", iso === today ? "today" : "", iso === chosen ? "chosen" : ""].filter(Boolean).join(" ");
        const label = d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
        html += `<button type="button" role="gridcell" class="${cls}" data-iso="${iso}" tabindex="${iso === dayCalFocus ? 0 : -1}"`
             + ` aria-label="${label}${iso === today ? " (today)" : ""}" aria-selected="${iso === chosen}"`
             + ` onclick="pickWorkingDay('${iso}')">${d.getDate()}</button>`;
        if (i % 7 === 6) html += "</div>";
    }
    grid.innerHTML = html;
}

function openDayCalendar() {
    const cal = document.getElementById("day-cal");
    const btn = document.getElementById("day-bar-button");
    if (!cal) return;
    dayCalFocus = workingDayIso() || todayIso();
    const f = new Date(`${dayCalFocus}T12:00:00`);
    dayCalMonth = new Date(f.getFullYear(), f.getMonth(), 1, 12);
    cal.hidden = false;
    if (btn) btn.setAttribute("aria-expanded", "true");
    renderDayCalendar();
    document.querySelector(`#day-cal-grid [data-iso="${dayCalFocus}"]`)?.focus();
}

function closeDayCalendar(returnFocus) {
    const cal = document.getElementById("day-cal");
    const btn = document.getElementById("day-bar-button");
    if (!cal || cal.hidden) return;
    cal.hidden = true;
    if (btn) {
        btn.setAttribute("aria-expanded", "false");
        if (returnFocus) btn.focus();
    }
}

function toggleDayCalendar(force) {
    const open = force === undefined ? !dayCalOpen() : !!force;
    if (open) openDayCalendar(); else closeDayCalendar(true);
}

function moveDayCalendarMonth(delta) {
    if (!dayCalMonth) return;
    dayCalMonth = new Date(dayCalMonth.getFullYear(), dayCalMonth.getMonth() + delta, 1, 12);
    const f = new Date(`${dayCalFocus}T12:00:00`);
    const last = new Date(dayCalMonth.getFullYear(), dayCalMonth.getMonth() + 1, 0).getDate();
    dayCalFocus = isoOf(new Date(dayCalMonth.getFullYear(), dayCalMonth.getMonth(), Math.min(f.getDate(), last), 12));
    renderDayCalendar();
}

function pickWorkingDay(value) {
    closeDayCalendar(true);
    setWorkingDay(value);
}

function dayCalendarKeydown(e) {
    if (!dayCalOpen()) return;
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeDayCalendar(true); return; }
    const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
    if (!(e.key in steps) || !e.target.closest("#day-cal-grid")) return;
    e.preventDefault();
    e.stopPropagation();
    const d = new Date(`${dayCalFocus}T12:00:00`);
    d.setDate(d.getDate() + steps[e.key]);
    dayCalFocus = isoOf(d);
    if (d.getMonth() !== dayCalMonth.getMonth() || d.getFullYear() !== dayCalMonth.getFullYear()) {
        dayCalMonth = new Date(d.getFullYear(), d.getMonth(), 1, 12);
    }
    renderDayCalendar();
    document.querySelector(`#day-cal-grid [data-iso="${dayCalFocus}"]`)?.focus();
}

window.addEventListener("shiftDateChanged", renderDayBar);
document.addEventListener("DOMContentLoaded", () => {
    renderDayBar();
    // The initial day arrives with initGlobalShiftDate(); re-render once it has loaded.
    let tries = 0;
    const timer = setInterval(() => {
        tries += 1;
        if (workingDayIso() || tries > 40) {
            renderDayBar();
            clearInterval(timer);
        }
    }, 150);
    const cal = document.getElementById("day-cal");
    if (cal) cal.addEventListener("keydown", dayCalendarKeydown, true);
    // Tap or click outside closes the calendar.
    document.addEventListener("pointerdown", (e) => {
        if (dayCalOpen() && !e.target.closest("#day-pick")) closeDayCalendar(false);
    });
});

window.workingDayIso = workingDayIso;
window.workingDaySuffix = workingDaySuffix;
window.setWorkingDay = setWorkingDay;
window.shiftWorkingDay = shiftWorkingDay;
window.renderDayBar = renderDayBar;
window.toggleDayCalendar = toggleDayCalendar;
window.closeDayCalendar = closeDayCalendar;
window.moveDayCalendarMonth = moveDayCalendarMonth;
window.pickWorkingDay = pickWorkingDay;
