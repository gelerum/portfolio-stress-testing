// Local synthetic fixture only. Start decision_demo.py and Vite first.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

async function main() {
  const url = process.argv[2] ?? 'http://127.0.0.1:18611/';
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const width of [320, 390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const errors = [];
      let runs = 0;
      page.on('pageerror', error => errors.push(error.message));
      page.on('request', request => { if (request.url().endsWith('/api/v1/runs')) runs++; });
      await page.goto(url);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
      const [response] = await Promise.all([
        page.waitForResponse(item => item.url().endsWith('/api/v1/runs')),
        page.getByRole('button', { name: 'Рассчитать', exact: true }).click(),
      ]);
      assert.equal(response.status(), 200);
      const { decision } = await response.json();
      assert.equal(decision.sensitivity.length, 16);
      assert.equal(decision.stress.worst.date, '2026-02-27');
      const heading = page.getByRole('heading', { name: 'Холд или ребаланс' });
      await heading.waitFor();
      assert.equal(await page.evaluate(() => document.activeElement?.textContent), 'Холд или ребаланс');
      const summary = page.getByRole('region', { name: 'Эффект разового ребаланса' });
      assert.match(await summary.textContent(), /19\s631,78/);
      assert.match(await summary.textContent(), /100\s560,22/);
      assert.match(await summary.textContent(), /вес 19,998% при цели 20%/);
      assert.match(await summary.textContent(), /Целевой вес не достигнут/);
      const drawdown = page.getByRole('region', { name: 'Максимальная просадка' });
      assert.equal(await drawdown.getByRole('listitem').count(), 4);
      assert.equal(await page.getByText('Ребаланс в этом сценарии не сравнивался.').count(), 0);
      if (width === 390 && process.env.DECISION_UI_SCREENSHOT) {
        await page.screenshot({ path: process.env.DECISION_UI_SCREENSHOT });
      }
      const chart = page.getByRole('region', { name: 'Разница по датам' });
      const readings = chart.getByRole('table');
      assert.equal(await readings.isVisible(), false);
      const toggle = chart.getByText('Значения по датам', { exact: true });
      await toggle.focus();
      await page.keyboard.press('Enter');
      assert.equal(await readings.getByRole('row').count(), decision.base.series.length + 1);
      const worst = readings.getByRole('row', { name: /27\.02\.2026/ });
      const gaps = await worst.getByRole('cell').allTextContents();
      assert.match(gaps[0], /-400,22\s₽/);
      assert.match(gaps[1], /-100\s560,22\s₽/);
      if (width === 390 && process.env.DECISION_UI_CHART_SCREENSHOT) {
        await chart.getByRole('img').scrollIntoViewIfNeeded();
        await page.screenshot({ path: process.env.DECISION_UI_CHART_SCREENSHOT });
      }
      await page.keyboard.press('Enter');
      assert.equal(await readings.isVisible(), false);
      const fees = page.getByRole('combobox', { name: 'Комиссия на сторону' });
      assert.equal(await fees.isVisible(), false);
      await page.getByText('Сделка и чувствительность', { exact: true }).click();
      assert.equal(await fees.inputValue(), '10');
      await fees.selectOption('100');
      const sensitivity = page.getByRole('region', { name: 'Чувствительность' });
      assert.match(await sensitivity.getByRole('row').last().textContent(), /105\s623,00/);
      assert.equal(runs, 1, 'Sensitivity must not launch another run');
      assert(await page.evaluate(() => [...document.querySelectorAll('.decision-report .panel')]
        .every(panel => panel.scrollWidth <= panel.clientWidth + 1)), 'Decision cards overflow');
      assert.deepEqual(errors, []);
      await page.close();
      console.log(`${width}×844: HTTP 200, decision, date table, sensitivity, focus, layout OK`);
    }
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
