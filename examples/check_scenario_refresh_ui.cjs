const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2] ?? 'http://127.0.0.1:8081/';
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    const errors = [], seen = new Set();
    page.on('pageerror', e => errors.push(e.message));
    const next = async (click) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/scenarios', { timeout: 90000 }), click(),
      ]);
      assert.equal(response.status(), 200);
      const catalog = await response.json();
      for (const card of catalog.candidates) for (const key of card.historyKeys) {
        assert.ok(!seen.has(key), `Repeated card: ${card.title}`);
        seen.add(key);
      }
      await page.getByRole('checkbox', { name: /^Свой сценарий/ }).waitFor();
      await page.waitForFunction(count => document.querySelectorAll('.scenario-option').length === count, catalog.candidates.length);
      return catalog;
    };
    let requests = 0;
    page.on('request', r => {
      if (new URL(r.url()).pathname === '/api/v1/scenarios') requests++;
    });
    const openAnalytics = () => page.getByRole('button', { name: 'Аналитика', exact: true }).click();
    const openStress = () => page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
    async function checkReload(catalog) {
      const before = requests;
      await page.reload();
      await openAnalytics();
      await openStress();
      await page.getByRole('checkbox', { name: /^Свой сценарий/ }).waitFor();
      assert.deepEqual(await page.locator('.scenario-option strong').allTextContents(),
        [...catalog.candidates].sort((a, b) => Number(b.available) - Number(a.available)).map(c => c.title));
      assert.equal(requests, before, 'Reload unexpectedly fetched scenarios');
    }
    await page.goto(url);
    await openAnalytics();
    const first = await next(openStress);
    assert.equal(first.candidates.length, 4);
    await checkReload(first);
    const unavailable = first.candidates.find(c => !c.available);
    if (unavailable) {
      const option = page.locator('.scenario-option').filter({ hasText: unavailable.title }).getByRole('checkbox');
      await option.check();
      assert.equal(await option.isChecked(), true);
      assert.equal(await page.locator('.launch .selected').textContent(), unavailable.title);
      assert.equal(await page.locator('.launch .primary').count(), 0);
    }
    const refresh = () => page.getByRole('button', { name: 'Обновить сценарии', exact: true }).click();
    const second = await next(refresh);
    assert.ok(second.candidates.length <= 4);
    await checkReload(second);
    if (process.env.EXPECT_SCENARIO_EXHAUSTION === '1') {
      let current = second;
      for (let i = 0; i < 4 && current.candidates.length; i++) current = await next(refresh);
      assert.equal(current.candidates.length, 0);
      await page.getByText('Новых сценариев пока нет. Уже показанные не повторяются.', { exact: true }).waitFor();
    }
    assert.deepEqual(errors, []);
    console.log(`Initial: ${first.candidates.length}; refreshed: ${second.candidates.length}; no repeats`);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
