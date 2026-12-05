const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright-core');
const root = path.dirname(path.dirname(path.dirname(chromium.executablePath())));
const revision = path.basename(path.dirname(path.dirname(chromium.executablePath()))).replace('chromium-', '');
const folder = path.join(root, `chromium_headless_shell-${revision}`);
function executable(dir) {
  for (const entry of fs.readdirSync(dir, {withFileTypes:true})) {
    const target = path.join(dir, entry.name);
    if (entry.isDirectory()) { const found = executable(target); if (found) return found; }
    else if (/^(?:chrome-headless-shell|headless_shell)(?:\.exe)?$/.test(entry.name)) return target;
  }
}
const executablePath = executable(folder);
if (!executablePath) throw new Error('Installed headless shell not found');
const out = path.resolve('../output/playwright/anonymous-network');
fs.mkdirSync(out, {recursive:true});
for (const mode of ['normal', 'http1']) {
  const launchOptions = {headless:true, executablePath, chromiumSandbox:process.platform !== "linux",
    ...(mode === 'http1' ? {args:['--disable-http2', '--disable-quic']} : {})};
  fs.writeFileSync(path.join(out, `${mode}.json`), JSON.stringify({browser:{launchOptions}}));
}
console.log({installedBrowser:executablePath, output:out});
