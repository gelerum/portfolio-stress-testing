// Chromium component check against a local Vite dev server. No simulated Gateway responses.
const assert = require('node:assert/strict');
const { readFile } = require('node:fs/promises');
const { chromium } = require('playwright');
const reference = require('../docs/research/artifacts/rebalance-acceptance/browser-report.json');

(async () => {
  const url = new URL(process.argv[2] ?? 'http://127.0.0.1:5187/');
  assert(['127.0.0.1', 'localhost'].includes(url.hostname), 'Use a local Vite dev server');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ acceptDownloads: true, viewport: { width: 390, height: 844 } });
    await page.goto(url.href);
    const { reportReceipt: _discard, ...referenceReport } = reference;
    const pair = await page.evaluate(async base => {
      const module = await import('/src/saved-reports.tsx');
      const resources = performance.getEntriesByType('resource').map(e => e.name);
      const react = await import(resources.find(s => s.includes('/react.js?')));
      const dom = await import(resources.find(s => s.includes('/react-dom_client.js?')));
      const panel = document.createElement('main');
      document.body.append(panel);
      const root = (dom.default ?? dom).createRoot(panel);
      const reports = ['left', 'right'].map(id => ({ ...base, runId: id, scenarioId: id, title: id,
        passport: { ...base.passport, comparisonKey: 'same-rule', snapshotSha256: 'same-inputs', stressSha256: id, shockOverrides: [id] } }));
      const render = items => root.render((react.default ?? react).createElement(module.ShockComparison, {
        reports: items, money: String, date: String, onBack() {},
      }));
      window.incompatible = () => render([reports[0], { ...reports[1], passport: { ...reports[1].passport, snapshotSha256: 'other' } }]);
      window.single = () => module.exportReport(reports[0]);
      render([{ ...reports[0], reportReceipt: 'must-not-export' }, reports[1]]);
      return reports;
    }, referenceReport);
    const observed = [];
    page.on('request', request => { if (new URL(request.url()).pathname.startsWith('/api/v1/')) observed.push(true); });
    const button = page.getByRole('button', { name: 'Скачать сравнение (JSON)', exact: true });
    const download = async operation => {
      const [event] = await Promise.all([page.waitForEvent('download'), operation()]);
      return readFile(await event.path(), 'utf8');
    };
    const content = await download(() => button.click());
    assert.equal(content, await download(() => button.click()));
    assert.deepEqual(JSON.parse(content), { kind: 'shock-comparison', schemaVersion: 1, reports: pair });
    assert(!content.includes('must-not-export'));
    assert.deepEqual(JSON.parse(await download(() => page.evaluate(() => window.single()))), pair[0]);
    await page.evaluate(() => window.incompatible());
    await button.waitFor({ state: 'detached' });
    assert.equal(observed.length, 0);
    console.log('PASS: two ordered reports, identical repeated exports, no receipt or API request, incompatible export hidden');
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
