// Live browser acceptance for short SBER shocks and the pinned educational profile.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = new URL(process.argv[2] || 'http://127.0.0.1:8081/');
  assert(['https:', 'http:'].includes(url.protocol) && !url.username && !url.password && !url.search);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 },
      ...(url.hostname.endsWith('.ngrok-free.dev') && { extraHTTPHeaders: { 'ngrok-skip-browser-warning': '1' } }) });
    let execution;
    for (const phrase of ['Сбер упал на 7%', 'SBER упал на 7%']) {
      await page.goto(url.href);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
      await page.getByRole('button', { name: /^Свой сценарий/ }).click();
      await page.getByRole('textbox', { name: 'Описание сценария' }).fill(phrase);
      const savedResponse = page.waitForResponse(async item => {
        const path = new URL(item.url()).pathname;
        if (item.status() !== 200) return false;
        if (/\/api\/v1\/reports\/[^/]+$/.test(path)) return true;
        return /\/api\/v1\/runs\/[^/]+$/.test(path) && ['blocked', 'failed'].includes((await item.json()).state);
      }, { timeout: 50000 });
      await page.getByRole('button', { name: /^Рассчитать/ }).click();
      const saved = await (await savedResponse).json();
      assert(saved.decision, `missing four-branch report: ${saved.code ?? saved.state}`);
      const decision = saved.decision;
      assert.deepEqual(saved.passport.shockOverrides, ['equity_price_ratio_SBER (1): {"default":0.93}']);
      assert.equal(saved.coverage.modeledPositions, 12);
      assert.equal(saved.coverage.totalPositions, 15);
      assert.equal(saved.coverage.endBaseValueShare, undefined);
      assert.equal(decision.targetAllocation.educational, true);
      assert.equal(decision.base.series.length, 1);
      assert.equal(decision.stress.series.length, 1);
      assert.equal((decision.stress.series[0].holdRub - decision.base.series[0].holdRub).toFixed(2), '-10080.00');
      assert.equal((decision.stress.series[0].rebalanceRub - decision.base.series[0].rebalanceRub).toFixed(2), '-4726.47');
      if (execution) assert.deepEqual(decision.targetAllocation, execution);
      execution = decision.targetAllocation;
      await page.getByRole('heading', { name: 'Убыток или прирост при шоке к базе' }).waitFor();
      assert.equal(await page.getByRole('heading', { name: 'Максимальная просадка' }).count(), 0);
      await page.getByRole('button', { name: 'К сценариям', exact: true }).click();
      const history = page.locator('summary').filter({ hasText: 'Сохранённые расчёты' });
      if (!(await history.evaluate(el => el.parentElement.open))) await history.click();
      const [reopened] = await Promise.all([
        page.waitForResponse(item => item.url().endsWith(`/api/v1/reports/${saved.runId}`) && item.status() === 200),
        page.getByRole('button', { name: saved.title, exact: true }).first().click(),
      ]);
      assert.deepEqual(await reopened.json(), saved);
      console.log(phrase, saved.runId, execution.executionSha256);
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
