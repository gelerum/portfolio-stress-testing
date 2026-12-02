// Local archived-data / fixture-Registry check. Start decision_demo.py --custom-oil-archive and Vite first.
const assert = require('node:assert/strict');
const { readFile } = require('node:fs/promises');
const { chromium } = require('playwright');

async function main() {
  const url = process.argv[2] ?? 'http://127.0.0.1:18631/';
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const width of [320, 390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 844 }, acceptDownloads: true });
      const errors = [], requests = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('request', request => { if (new URL(request.url()).pathname.includes('/api/v1/')) requests.push(request); });
      await page.goto(url);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      const [catalogResponse] = await Promise.all([
        page.waitForResponse(item => item.url().endsWith('/api/v1/scenarios')),
        page.getByRole('button', { name: /Стресс-тест портфеля/ }).click(),
      ]);
      const catalog = await catalogResponse.json();
      assert.equal(catalog.candidates.length, 4);
      const custom = page.getByRole('checkbox', { name: /^Свой сценарий/ });
      await custom.waitFor();
      assert.equal(await page.locator('.scenario-option').count(), 4);
      assert.equal(await page.locator('input[name="scenario"]:checked').count(), 0);
      assert.equal(await page.getByRole('button', { name: 'Рассчитать', exact: true }).isDisabled(), true);
      await custom.focus();
      await page.keyboard.press('Space');
      assert.equal(await custom.isChecked(), true);
      const description = page.getByRole('textbox', { name: 'Описание сценария' });
      await description.fill('Эскалация США и Ирана');
      const submit = async () => {
        const value = await description.inputValue();
        const [response] = await Promise.all([
          page.waitForResponse(item => item.url().endsWith('/api/v1/runs')),
          page.getByRole('button', { name: /^(Проверить и рассчитать|Повторить расчёт)$/ }).click(),
        ]);
        assert.deepEqual(response.request().postDataJSON(), {
          portfolioSnapshotId: catalog.portfolioSnapshotId, description: value,
        });
        return [response.status(), await response.json()];
      };
      const explicit = 'Гипотеза: сокращение экспорта\nПредложение нефти: −7,25%';
      assert.deepEqual(await submit(), [422, { code: 'custom_model_unavailable' }]);
      assert.match(await page.getByRole('alert').textContent(), /нет допущенной модели/);
      assert.equal(await description.getAttribute('aria-invalid'), 'true');
      assert.equal(await page.getByRole('button', { name: 'Проверить и рассчитать', exact: true }).isDisabled(), true);
      await page.waitForFunction(() => document.activeElement?.id === 'description');
      if (width === 390 && process.env.CUSTOM_UI_SCREENSHOT) {
        await page.screenshot({ path: process.env.CUSTOM_UI_SCREENSHOT });
      }
      await description.fill(explicit);
      const [status, report] = await submit();
      assert.equal(status, 200);
      assert.equal(report.scenarioId, `custom-${report.runId}`);
      assert.deepEqual(report.passport.sourceIds, []);
      assert.deepEqual(report.passport.shockOverrides, ['supply_ratio (1): {"default":0.9275}']);
      assert.deepEqual(report.passport.modules.map(m => `${m.id}@${m.version}`), ['asset_response@6', 'oil_price@5', 'portfolio@3']);
      assert.equal(report.series.at(-1).deltaRub.toFixed(2), '8.66');
      assert.equal(report.decision, undefined);
      await page.getByRole('heading', { name: 'Результат стресс-теста', exact: true }).waitFor();
      // Reopen using the tab's record, and check that it is read back without a POST.
      await page.getByRole('button', { name: 'К сценариям' }).click();
      const [readback] = await Promise.all([
        page.waitForResponse(item => item.url().endsWith(`/api/v1/reports/${report.runId}`)),
        page.getByRole('button', { name: `${report.title} · ${report.runId.slice(0, 8)}` }).click(),
      ]);
      assert.equal(readback.status(), 200);
      const { reportReceipt, ...expected } = report;
      assert.ok(reportReceipt);
      assert.deepEqual(await readback.json(), expected);
      const [download] = await Promise.all([
        page.waitForEvent('download'),
        page.getByRole('button', { name: 'Скачать отчёт (JSON)', exact: true }).click(),
      ]);
      assert.deepEqual(JSON.parse(await readFile(await download.path(), 'utf8')), expected);
      assert.deepEqual(requests.map(r => [r.method(), new URL(r.url()).pathname]), [
        ['GET', '/api/v1/portfolio'], ['GET', '/api/v1/scenarios'], ['POST', '/api/v1/runs'], ['POST', '/api/v1/runs'],
        ['GET', `/api/v1/reports/${report.runId}`],
      ]);
      if (width === 390) {
        const reportUrl = readback.url();
        assert.equal((await fetch(reportUrl)).status, 404);
        assert.equal((await fetch(reportUrl, { headers: { 'X-Report-Receipt': '0'.repeat(64) } })).status, 404);
        const runVetted = async (label) => {
          await page.getByRole('button', { name: 'К сценариям' }).click();
          const options = page.locator('.candidates').getByRole('checkbox', { checked: true });
          while (await options.count()) await options.first().uncheck();
          await page.getByRole('checkbox', { name: label }).check();
          const [response] = await Promise.all([
            page.waitForResponse(item => item.url().endsWith('/api/v1/runs')),
            page.getByRole('button', { name: 'Рассчитать', exact: true }).click(),
          ]);
          assert.equal(response.status(), 200);
          assert.ok(response.request().postDataJSON().scenarioId);
          return response.json();
        };
        const first = await runVetted(/Brent/);
        const second = await runVetted(/тестовый вариант/);
        assert.ok(first.passport.comparisonKey);
        assert.equal(first.passport.comparisonKey, second.passport.comparisonKey);
        assert.notEqual(first.passport.stressSha256, second.passport.stressSha256);
        assert.equal(first.passport.snapshotSha256, second.passport.snapshotSha256);
        const runCount = requests.filter(r => r.method() === 'POST').length;
        await page.getByRole('region', { name: 'Сравнить варианты шока' }).getByRole('button', { name: first.title }).click();
        await page.getByRole('heading', { name: 'Два варианта шока' }).waitFor();
        assert.equal(requests.filter(r => r.method() === 'POST').length, runCount);
        if (process.env.SHOCK_COMPARISON_SCREENSHOT) {
          await page.screenshot({ path: process.env.SHOCK_COMPARISON_SCREENSHOT });
        }
      }
      assert.deepEqual(errors, []);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await page.close();
      console.log(`${width}px PASS ${report.runId} / Δ ${report.series.at(-1).deltaRub.toFixed(2)} RUB`);
    }
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
