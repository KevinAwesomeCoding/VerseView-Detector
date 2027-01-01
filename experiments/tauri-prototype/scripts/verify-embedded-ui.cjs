'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const dist = path.resolve(__dirname, '../dist');
const htmlPath = path.join(dist, 'index.html');
assert.ok(fs.existsSync(htmlPath), 'Run the production build before checking embedded assets.');
const html = fs.readFileSync(htmlPath, 'utf8');
assert.match(html, /tauri-fixture-adapter\.js/);
assert.match(html, /desktop\.js/);
assert.match(html, /dashboard\.js/);
assert.match(html, /connect-src 'none'/);
assert.doesNotMatch(html, /localhost:5173|127\.0\.0\.1:5173|vite\.svg/);

const required = [
  'tauri-fixture-adapter.js', 'desktop.js', 'settings.js', 'operator.js', 'observer.js',
  'outline.js', 'notes.js', 'dashboard.js', 'outline-display.html', 'outline-display.js',
  'outline-display.css', 'assets/icons/verseview-original.png', 'vendor/lucide.min.js'
];
for (const item of required) assert.ok(fs.existsSync(path.join(dist, item)), `Missing embedded UI asset: ${item}`);
const start = html.indexOf('tauri-fixture-adapter.js');
const desktop = html.indexOf('desktop.js');
assert.ok(start >= 0 && desktop > start, 'Fixture adapter must load before the existing desktop renderer.');
console.log(`Embedded UI check passed (${required.length} required assets; no Vite server URL).`);
