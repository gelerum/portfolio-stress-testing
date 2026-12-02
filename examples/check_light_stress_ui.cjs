const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2] ?? 'http://127.0.0.1:8081/';
  const prefix = process.env.LIGHT_STRESS_SCREENSHOTS;
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const width of [320, 390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 834 } });
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      const screenshot = async (label) => { if (width === 390 && prefix) await page.screenshot({path: `${prefix}-${label}.png`}); };
      const palette = () => page.locator('.phone-display').evaluate(el => {
        const style = getComputedStyle(el);
        return [style.colorScheme, style.backgroundImage, style.color];
      });
      await page.goto(url);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      const analytics = await palette();
      assert.equal(analytics[0], 'light');
      await screenshot('analytics');
      await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
      const row = page.getByRole('checkbox', { name: /Изменение предложения нефти/ });
      await row.check({ timeout: 35000 });
      assert.deepEqual(await palette(), analytics);
      assert.equal(await page.locator('.candidates').evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(255, 255, 255)');
      await screenshot('catalog');
      if (width === 390) {
        const custom = page.getByRole('checkbox', { name: /^Свой сценарий/ });
        await custom.check();
        assert.equal(await row.isChecked(), true);
        const field = page.getByRole('textbox', { name: 'Описание сценария' });
        await field.fill('ЦБ повысит ставку на 2 п.п.');
        assert.equal(await field.evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(255, 255, 255)');
        await page.getByRole('button', { name: 'Рассчитать выбранные сценарии' }).click();
        const results = page.getByRole('region', { name: 'Результаты выбранных сценариев' });
        await results.getByText(/нет допущенной модели/).waitFor({ timeout: 35000 });
        assert.equal(await results.getByRole('button', { name: 'Открыть результат' }).count(), 1);
        await screenshot('error');
        await custom.uncheck();
      }
      if (width === 390) {
        await page.getByRole('button', { name: /К условиям расчёта/ }).click();
        assert.equal(await page.evaluate(() => document.activeElement?.id), 'launch');
        assert.deepEqual(await page.getByRole('list', { name: 'Значения параметра' }).locator('li').allTextContents(), ['−5%', '−10%', '+5%', '+10%']);
        assert.equal(await page.getByRole('combobox').count(), 0);
        assert.equal(await page.getByRole('button', { name: 'Рассчитать', exact: true }).count(), 0);
        const runIds = [];
        const inflight = new Set();
        let peak = 0;
        page.on('request', r => {
          if (r.method() === 'POST' && r.url().endsWith('/api/v1/runs')) {
            runIds.push(r.postDataJSON().scenarioId);
            inflight.add(r);
            peak = Math.max(peak, inflight.size);
          }
        });
        page.on('requestfinished', r => inflight.delete(r));
        page.on('requestfailed', r => inflight.delete(r));
        const failOne = route => route.request().postDataJSON().scenarioId.endsWith('cut-10')
          ? route.fulfill({ status: 503, json: { code: 'data_unavailable' } }) : route.continue();
        await page.route('**/api/v1/runs', failOne);
        await page.getByRole('button', { name: 'Рассчитать все варианты (4)', exact: true }).click();
        await page.getByRole('alert').getByText(/вариант −10%/).waitFor();
        assert.equal(runIds.length, 2);
        await page.unroute('**/api/v1/runs', failOne);
        runIds.length = 0;
        peak = 0;
        await page.getByRole('button', { name: 'Повторить расчёт всех вариантов', exact: true }).click();
        await page.getByRole('heading', { name: 'Сравнение параметров' }).waitFor({ timeout: 35000 });
        assert.equal(new Set(runIds).size, 4);
        assert.equal(peak, 2);
        assert.equal(await page.getByRole('table').locator('tbody tr').count(), 4);
        await screenshot('variants');
        const reportButton = page.getByRole('button', { name: 'Открыть отчёт: −10%' });
        await reportButton.click();
        await page.getByRole('heading', { name: 'Результат стресс-теста' }).waitFor();
        assert.deepEqual(await palette(), analytics);
        assert.equal(await page.locator('.stress-main .panel').first().evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(255, 255, 255)');
        await screenshot('result');
        await page.getByRole('button', { name: 'К сравнению параметров', exact: true }).first().click();
        await page.getByRole('heading', { name: 'Сравнение параметров' }).waitFor();
        assert.equal(await reportButton.evaluate(el => el === document.activeElement), true);
      }
      assert.deepEqual(errors, []);
      assert.ok(await page.locator('.phone-main').evaluate(el => el.scrollWidth <= el.clientWidth));
      await page.close();
      console.log(`${width}px PASS`);
    }
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
