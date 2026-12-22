/* Сборка скриптов клиента в том порядке, в каком их подключает static/index.html.
   UI-тесты не читают app.js напрямую: сначала идут модули static/js/*.js, потом app.js. */
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');

function scriptPaths() {
  const html = fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8');
  const out = [];
  const re = /<script src="([^"]+)"><\/script>/g;
  let m;
  while ((m = re.exec(html))) {
    const src = m[1].split('?')[0].replace(/^\//, '');
    out.push(path.join(ROOT, src));
  }
  return out;
}

function scripts() {
  return scriptPaths().map((file) => fs.readFileSync(file, 'utf8'));
}

// Разметка без тегов <script>: скрипты тест выполняет сам, по порядку.
function htmlShell() {
  return fs.readFileSync(path.join(ROOT, 'static/index.html'), 'utf8')
    .replace(/<script src="[^"]+"><\/script>\s*/g, '');
}

// Выполнить все скрипты клиента в окне jsdom — как это делает браузер.
function run(window) {
  for (const code of scripts()) window.eval(code);
}

module.exports = { ROOT, scriptPaths, scripts, htmlShell, run };
