const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = new URL(process.argv[2] || 'http://127.0.0.1:8081/');
  const ids = ['demo-diversified-sber-down-7', 'demo-diversified-brent-cut-10-week',
    'demo-diversified-ydex-up-8', 'demo-diversified-t-nlmk-down'];
  const expectedOverrides = [
    ['equity_price_ratio_SBER (1): {"default":0.93}'],
    ['supply_ratio (1): {"default":0.9}'],
    ['equity_price_ratio_YDEX (1): {"default":1.08}'],
    ['equity_price_ratio_NLMK (1): {"default":0.9}', 'equity_price_ratio_T (1): {"default":0.95}'],
  ];
  const browser = await chromium.launch();
  try {
    for (const width of [390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 900 },
        ...(url.hostname.endsWith('.ngrok-free.dev') && { extraHTTPHeaders: { 'ngrok-skip-browser-warning': '1' } }) });
      await page.goto(url.href);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      const catalogResponse = page.waitForResponse(r => r.url().endsWith('/api/v1/scenarios') && r.status() === 200);
      await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
      const { candidates, valuationDate } = await (await catalogResponse).json();
      const start = new Date(`${valuationDate}T00:00:00Z`);
      do { start.setUTCDate(start.getUTCDate() + 1); } while (start.getUTCDay() !== 1);
      const week = Array.from({ length: 5 }, (_, i) => new Date(+start + i * 86400000).toISOString().slice(0, 10));
      const fixed = candidates.slice(0, 4);
      assert.deepEqual(fixed.map(x => x.id), ids);
      if (process.env.REQUIRE_NEWS === '1') {
        assert.equal(candidates.slice(4).length, 4);
        assert(candidates.slice(4).every(card => card.id.startsWith('rec-') && !card.pinned));
      }
      assert(fixed.every(x => x.pinned && x.available && x.preparedTicket));
      const boxes = page.locator('.event-list input');
      await boxes.nth(3).waitFor();
      assert.deepEqual((await boxes.evaluateAll(els => els.map(el => el.getAttribute('aria-label')))).slice(0, 4),
        fixed.map(x => x.title));
      for (const [index, card] of fixed.entries()) assert.equal(await boxes.nth(index).isDisabled(), !card.available);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      if (process.env.PINNED_SCREENSHOTS) await page.screenshot({
        path: `${process.env.PINNED_SCREENSHOTS}-${width}.png`, animations: 'disabled',
      });
      for (const [index, card] of (width === 390 ? fixed : fixed.slice(0, 1)).entries()) {
        const choice = page.getByRole('checkbox', { name: card.title, exact: true });
        await choice.check();
        const posted = page.waitForResponse(r => r.url().endsWith('/api/v1/runs') && r.request().method() === 'POST');
        const saved = page.waitForResponse(async r => {
          const path = new URL(r.url()).pathname;
          if (r.status() !== 200) return false;
          if (/\/api\/v1\/reports\/[^/]+$/.test(path)) return true;
          return /\/api\/v1\/runs\/[^/]+$/.test(path) && ['blocked', 'failed'].includes((await r.json()).state);
        }, { timeout: 50000 });
        // If submission fails first, keep that failure visible during browser cleanup.
        void saved.catch(() => {});
        await page.getByRole('button', { name: /^Рассчитать/ }).click();
        const submission = await posted;
        assert.equal(submission.status(), 202, `submit ${card.id}: ${submission.status() === 202 ? '' : await submission.text()}`);
        assert.equal(submission.request().postDataJSON().scenarioId, card.id);
        assert.equal(submission.request().postDataJSON().description, undefined);
        const report = await (await saved).json();
        assert.equal(report.scenarioId, card.id, `${card.id}: ${report.code ?? report.state ?? 'wrong report'}`);
        assert.equal(report.currency, 'RUB');
        assert.deepEqual(report.passport.shockOverrides, expectedOverrides[index]);
        assert.deepEqual(report.series.map(p => p.date), week);
        assert(report.decision?.base.series.length === 5 && report.decision.stress.series.length === 5);
        if (index !== 1) assert(Math.abs(report.series[0].deltaRub - report.series.at(-1).deltaRub) < .02);
        const risk = report.decision.historicalRisk;
        assert(risk && risk.samples >= 60 && risk.confidencePct === 95 && risk.horizonSessions === 5);
        assert(!report.passport.generatedModules?.length);
        const finished = page.getByRole('region', {name: 'Результаты выбранных сценариев'});
        await finished.getByRole('button', { name: 'Открыть отчёт', exact: true }).click();
        await page.getByRole('heading', { name: 'Стоимость портфеля, ₽', exact: true }).waitFor();
        const gap = page.locator('.weekly-gap-value');
        const stressGap = await gap.innerText();
        await page.getByRole('button', { name: 'Без шока', exact: true }).click();
        assert.equal(await page.getByRole('button', { name: 'Без шока', exact: true }).getAttribute('aria-pressed'), 'true');
        const expectedGap = report.decision.base.series.at(-1).deltaRub - report.decision.stress.series.at(-1).deltaRub;
        if (Math.abs(expectedGap) >= .02) assert.notEqual(await gap.innerText(), stressGap);
        assert.equal(await page.getByRole('img', { name: 'Стоимость: без шока' }).count(), 1);
        assert(await page.locator('.weekly-hero .weekly-band[data-tone="negative"]').count());
        await page.getByRole('button', { name: 'При шоке', exact: true }).click();
        assert.equal(await gap.innerText(), stressGap);
        assert(await page.locator('.weekly-hero .weekly-band').count());
        const slider = page.getByRole('slider', { name: 'Дата на графиках' });
        assert.equal(await slider.inputValue(), '4');
        await slider.press('Home');
        assert.equal(await slider.inputValue(), '0');
        await page.getByRole('combobox', {name: 'Стратегия'}).selectOption('rebalance');
        assert.equal(await page.getByRole('columnheader', {name:'VaR 95%', exact:true}).count(), 1);
        if (process.env.PINNED_SCREENSHOTS && index === 0) {
          await slider.evaluate(el => el.blur());
          assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
          await page.screenshot({path: `${process.env.PINNED_SCREENSHOTS}-report-${width}.png`, animations: 'disabled'});
        }
        await page.getByRole('button', { name: 'К сценариям', exact: true }).click();
        const history = page.locator('summary').filter({ hasText: 'Сохранённые расчёты' });
        if (!(await history.evaluate(el => el.parentElement.open))) await history.click();
        const reopened = page.waitForResponse(r => r.url().endsWith(`/api/v1/reports/${report.runId}`) && r.status() === 200);
        await page.getByRole('button', { name: report.title, exact: true }).first().click();
        assert.deepEqual(await (await reopened).json(), report);
        await page.getByRole('button', { name: 'К сценариям', exact: true }).click();
        await choice.uncheck();
        console.log('saved and reopened', card.id, report.runId, report.series.at(-1).deltaRub,
          JSON.stringify(report.decision.historicalRisk ?? null));
      }
      await page.close();
      console.log('four pinned cards before news', width);
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
