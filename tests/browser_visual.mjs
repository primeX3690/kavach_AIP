import { chromium } from 'playwright';
import fs from 'node:fs';
const base = process.env.KAVACH_BASE_URL || 'http://127.0.0.1:8080';
const outDir = process.env.KAVACH_ARTIFACTS || 'artifacts';
fs.mkdirSync(outDir, { recursive: true });
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
const errors = [];
page.on('pageerror', e => errors.push(e.message));
page.on('console', m => { if (m.type() === 'error' && !m.text().includes('8090')) errors.push(m.text()); });
try {
  const response = await page.goto(base, { waitUntil: 'networkidle', timeout: 30000 });
  if (!response || !response.ok()) throw new Error(`Gateway returned ${response?.status}`);
  const inspect = async () => page.evaluate(() => {
    const canvas = document.querySelector('#map');
    const rect = canvas?.getBoundingClientRect();
    return {
      title: document.title,
      viewport: { width: innerWidth, height: innerHeight },
      map: rect ? { width: rect.width, height: rect.height } : null,
      horizontalOverflow: document.documentElement.scrollWidth > innerWidth,
      loginVisible: !!document.querySelector('#login') &&
        getComputedStyle(document.querySelector('#login')).display !== 'none'
    };
  });
  const desktop = await inspect();
  await page.screenshot({ path: `${outDir}/kavach-desktop.png`, fullPage: true });
  if (!desktop.map || desktop.map.width < 200 || desktop.map.height < 200) throw new Error('Desktop map canvas is missing or collapsed');
  if (desktop.horizontalOverflow) throw new Error('Horizontal overflow at 1440x900');

  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(250);
  const mobile = await inspect();
  await page.screenshot({ path: `${outDir}/kavach-mobile.png`, fullPage: true });
  if (!mobile.map || mobile.map.width < 120 || mobile.map.height < 120) throw new Error('Mobile map canvas is missing or collapsed');
  if (mobile.horizontalOverflow) throw new Error('Horizontal overflow at 390x844');
  if (errors.length) throw new Error(errors.join('\n'));
  console.log(JSON.stringify({ ok: true, desktop, mobile, screenshots: [`${outDir}/kavach-desktop.png`, `${outDir}/kavach-mobile.png`] }, null, 2));
} finally { await browser.close(); }
