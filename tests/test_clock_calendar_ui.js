/* UI smoke-test for the local clock/calendar module. Run: node tests/test_clock_calendar_ui.js */
const assert = require('assert');
const fs = require('fs');
const { JSDOM } = require('/tmp/node_modules/jsdom');

const html = `<!doctype html><html><body>
<button id="btn-clock-calendar"></button>
<div id="clock-calendar" class="hidden" role="dialog">
  <button id="clock-calendar-close"></button><time id="clock-time"></time><div id="clock-date"></div>
  <button id="calendar-prev"></button><div id="calendar-month"></div><button id="calendar-next"></button>
  <div id="calendar-days" role="grid"></div><div id="calendar-selected"></div><button id="calendar-today"></button>
</div></body></html>`;
const dom = new JSDOM(html, { url: 'https://example.test', runScripts: 'dangerously', pretendToBeVisual: true });
const { window } = dom;
window.eval(fs.readFileSync(require('path').join(__dirname, '../static/js/clock-calendar.js'), 'utf8'));
const backs = [];
const focusReturn = () => {};
window.SynModules[0].install({ $, backHandlers: backs, focusReturn });
function $(selector) { return window.document.querySelector(selector); }
function click(el) { el.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true })); }

const panel = $('#clock-calendar');
click($('#btn-clock-calendar'));
assert(!panel.classList.contains('hidden'), 'clock screen opens');
assert(/^\d{2}:\d{2}:\d{2}$/.test($('#clock-time').textContent), 'clock is HH:MM:SS');
assert($('#clock-date').textContent.length > 0, 'local date is displayed');
assert($('#calendar-days').children.length === 42, 'calendar lays out six Monday-first weeks');
const monthBefore = $('#calendar-month').textContent;
click($('#calendar-next'));
assert($('#calendar-month').textContent !== monthBefore, 'next month works');
click($('#calendar-prev'));
assert($('#calendar-month').textContent === monthBefore, 'previous month works');
const day = $('#calendar-days').querySelector('.calendar-day:not(.outside)');
click(day);
assert($('#calendar-selected').textContent.startsWith('Выбрано:'), 'selecting a day updates selection');
assert($('#calendar-days').querySelectorAll('.calendar-day.selected').length === 1, 'one selected day is highlighted');
click($('#calendar-today'));
assert($('#calendar-days').querySelectorAll('.calendar-day.today').length === 1, 'today is highlighted');
assert(backs.length === 1 && backs[0].at === 5, 'Android back handler is registered');
assert(backs[0].run() === true && panel.classList.contains('hidden'), 'back handler closes screen');
assert(backs[0].run() === false, 'back handler does nothing when closed');
console.log('ALL CLOCK/CALENDAR CHECKS PASSED');
dom.window.close();
