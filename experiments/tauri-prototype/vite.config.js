import { readFileSync, existsSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { defineConfig } from 'vite';

const prototypeRoot = import.meta.dirname;
const sourceRoot = resolve(prototypeRoot, '../../desktop-preview/src');
const lucidePath = resolve(prototypeRoot, '../../desktop-preview/src/vendor/lucide.min.js');

export default defineConfig({
  root: sourceRoot,
  publicDir: resolve(prototypeRoot, 'public'),
  base: './',
  plugins: [{
    name: 'verseview-tauri-fixture-adapter',
    transformIndexHtml(html) {
      return html
        .replace('<script defer src="desktop.js"></script>',
          '<script defer src="/tauri-fixture-adapter.js"></script>\n  <script defer src="desktop.js"></script>')
        .replace('<link rel="stylesheet" href="dashboard.css">',
          '<link rel="stylesheet" href="/tauri-fixture.css">\n  <link rel="stylesheet" href="dashboard.css">');
    },
    buildStart() {
      if (!existsSync(lucidePath)) {
        this.error('Run `npm ci` and `npm run prepare:assets` in desktop-preview before building the Tauri UI.');
      }
      const licensePath = resolve(prototypeRoot, '../../desktop-preview/src/vendor/lucide.LICENSE');
      this.emitFile({ type: 'asset', fileName: 'vendor/lucide.min.js', source: readFileSync(lucidePath) });
      if (existsSync(licensePath)) {
        this.emitFile({ type: 'asset', fileName: 'vendor/lucide.LICENSE', source: readFileSync(licensePath) });
      }
      for (const fileName of [
        'desktop.js', 'cloud-policy.js', 'session-policy.js', 'options-policy.js', 'settings-policy.js',
        'cloud-settings.js', 'settings.js', 'outline.js', 'transcript-view.js', 'consumer.js',
        'session-setup.js', 'connections.js', 'operator.js', 'notes.js', 'verse-tools.js', 'observer.js', 'dashboard.js',
        'outline-display.html', 'outline-display.js', 'outline-display.css'
      ]) {
        let source = readFileSync(resolve(sourceRoot, fileName));
        if (fileName === 'dashboard.js') {
          source = source.toString('utf8');
          const requested = process.env.VV_PHASE9_INITIAL_VIEW || '';
          const initialView = ['settings', 'outline', 'notes', 'activity'].includes(requested) ? requested : '';
          if (initialView) {
            const replacement = `let state=initial();\n  if(${JSON.stringify(initialView)})state.view=${JSON.stringify(initialView)};`;
            source = source.replace('let state=initial();', replacement);
          }
          if (requested === 'sessions') {
            source = source.replace(/(  render\(\);\s*)\}\)\(\);\s*$/, '$1window.operatorTools?.openSessions();\n})();');
          }
        }
        this.emitFile({ type: 'asset', fileName, source });
      }
      const icons = resolve(sourceRoot, 'assets/icons');
      for (const fileName of readdirSync(icons).filter(name => name.endsWith('.png'))) {
        this.emitFile({ type: 'asset', fileName: `assets/icons/${fileName}`, source: readFileSync(resolve(icons, fileName)) });
      }
    }
  }],
  build: {
    outDir: resolve(prototypeRoot, 'dist'),
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: { output: { entryFileNames: '[name].js', assetFileNames: '[name][extname]' } }
  }
});
