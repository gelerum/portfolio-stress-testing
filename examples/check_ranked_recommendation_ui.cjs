const { chromium } = require('playwright');
const assert = require('node:assert/strict');

(async () => {
  const url = process.argv[2] ?? 'http://localhost:8081/';
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH, args: ['--no-proxy-server'] });
  try {
    for (const width of [320, 390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      page.setDefaultTimeout(5000);
      const gets = [];
      let outage = false;
      let runCode = 'recommendation_plan_unavailable';
      const posts = [], unexpected = [];
      const portfolioSnapshotId = 'demo-test';
      const scenarioId = 'rec-' + 'e'.repeat(64);
      const historyKey = 'a'.repeat(24);
      await page.route('**/api/**', route => {
        unexpected.push(route.request().url());
        return route.abort();
      });
      await page.route('**/api/v1/portfolio', route => route.fulfill({ status: 404, json: { code: 'portfolio_not_available' } }));
      await page.route(/\/api\/v1\/scenarios(?:\?|$)/, route => {
        const params = new URL(route.request().url()).searchParams;
        gets.push(params.getAll('exclude'));
        return route.fulfill({ json: {
          mode: 'recommendations', portfolioSnapshotId, portfolioLabel: 'Учебный портфель', positionCount: 13,
          valuationDate: '2026-11-28', customScenarioSupported: true, recommendationsUnavailable: outage,
          candidates: outage || params.getAll('exclude').includes(historyKey) ? [] : [
            { id: scenarioId, title: 'Гипотеза из новостей', reason: 'Условие и рыночный канал',
              endDate: 'не задан', available: true, planningRequired: true, sourceIds: ['news:1'],
              kind: 'portfolio', historyKeys: [historyKey] },
          ],
        } });
      });
      await page.route('**/api/v1/runs', route => {
        posts.push(route.request().postDataJSON());
        return route.fulfill({ status: 422, json: { code: runCode } });
      });
      await page.goto(url);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      await page.getByRole('button', { name: /Стресс-тест/ }).first().click();
      const card = page.getByRole('checkbox', { name: /Гипотеза из новостей/ });
      await card.check();
      assert.deepEqual(posts, []);
      await page.getByRole('button', { name: 'Рассчитать', exact: true }).click();
      await page.getByRole('alert').filter({ hasText: 'Расчёт не запускался.' }).waitFor();
      assert.deepEqual(posts, [{ portfolioSnapshotId, scenarioId }]);
      assert.deepEqual(gets, [[]]);
      outage = true;
      await page.getByRole('button', { name: 'Обновить сценарии' }).click();
      await page.getByRole('alert').filter({ hasText: 'Не удалось получить рекомендации' }).waitFor();
      assert.equal(await card.isChecked(), true);
      assert.equal(await page.evaluate(() => sessionStorage.getItem('ts.scenario-history.v2')), null);
      assert.ok(await page.evaluate(() => sessionStorage.getItem('ts.scenario-catalog.v2')));
      outage = false;
      runCode = 'recommendation_expired';
      await page.getByRole('button', { name: 'Повторить расчёт', exact: true }).click();
      await page.getByRole('alert').filter({ hasText: 'Эта подборка устарела' }).waitFor();
      assert.equal(await page.getByRole('button', { name: 'Повторить расчёт', exact: true }).count(), 0);
      assert.equal(posts.length, 2);
      await page.getByRole('button', { name: 'Загрузить подборку заново' }).click();
      await page.getByRole('button', { name: 'Загрузить подборку заново' }).waitFor({ state: 'hidden' });
      assert.equal(await card.isChecked(), false);
      assert.deepEqual(gets, [[], [historyKey], []]);
      await page.getByRole('button', { name: 'Обновить сценарии' }).click();
      await page.getByRole('status').filter({ hasText: 'Новых сценариев пока нет' }).waitFor();
      assert.equal(await card.count(), 0);
      assert.deepEqual(gets, [[], [historyKey], [], [historyKey]]);
      assert.deepEqual(unexpected, []);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      console.log(`${width}px PASS`);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
