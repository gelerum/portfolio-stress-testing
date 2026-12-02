// Chromium check with controlled HTTP fixtures, not a live calculation check.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2];
  assert.ok(url, 'Pass the frontend URL');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const width of [320, 390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      page.setDefaultTimeout(5000);
      page.on('pageerror', error => console.error(error));
      const requests = [];
      let failOil = false;
      let finishSingle;
      const singlePending = new Promise(resolve => { finishSingle = resolve; });
      const endDate = '2026-11-30';
      const group = {
        id: 'oil', title: 'Изменение предложения нефти', reason: 'Brent', endDate, available: true,
        variants: [-5, -10, 5, 10].map((n, i) => ({
          id: `oil-${i}`, variantLabel: `${n}%`, available: true, sourceIds: [], assumptions: [],
        })),
      };
      await page.route('**/api/v1/scenarios', route => route.fulfill({ json: {
        mode: 'recommendations', portfolioSnapshotId: 'fixture', portfolioLabel: 'Учебный портфель',
        positionCount: 12, valuationDate: '2026-11-28', customScenarioSupported: true, candidates: [group],
      } }));
      await page.route('**/api/v1/runs', async route => {
        const body = route.request().postDataJSON();
        requests.push(body);
        if (body.description === 'Отдельный прогон') await singlePending;
        if (failOil && body.scenarioId === 'oil-0') return route.fulfill({ status: 503, json: {} });
        if (body.description === 'Рост ставки') {
          return route.fulfill({ status: 422, json: { code: 'custom_model_unavailable' } });
        }
        const id = body.scenarioId ?? 'custom-fixture';
        const end = { date: endDate, baseRub: 1000, stressRub: 990, deltaRub: -10, deltaPct: -1 };
        return route.fulfill({ json: { scenarioId: id, runId: id, title: id, startDate: endDate, endDate,
          end, series: [end], contributionDate: endDate, positions: [], limitations: [],
          coverage: { comparisonDates: 1, modeledPositions: 12, totalPositions: 12 },
          passport: { snapshotSha256: 'snapshot', stressSha256: id, modules: [], marketCutoff: endDate,
            sourceIds: [], scenarioAssumptions: [], shockOverrides: [], marketObservations: [] } } });
      });
      await page.goto(url);
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
      await page.getByRole('checkbox', { name: /Изменение предложения нефти/ }).check();
      await page.getByRole('checkbox', { name: /^Свой сценарий/ }).check();
      const editor = page.getByRole('textbox', { name: 'Описание сценария' });
      await editor.fill('Рост ставки');
      await page.getByRole('button', { name: /К условиям расчёта/ }).click();
      assert.equal(await page.evaluate(() => document.activeElement?.id), 'launch');
      assert.equal(await page.getByRole('list', { name: 'Значения параметра' }).locator('li').count(), 4);
      const launch = page.getByRole('button', { name: 'Рассчитать выбранные сценарии' });
      await launch.click();
      await page.getByRole('alert').getByText(/нет допущенной модели/).waitFor();
      await page.waitForFunction(() => document.activeElement?.id === 'description');
      assert.ok(await launch.isDisabled());
      const results = page.getByRole('region', { name: 'Результаты выбранных сценариев' });
      assert.equal(await results.getByText('Отправленное описание: Рост ставки').count(), 1);
      assert.equal(await results.getByRole('status').textContent(), 'Готово: 1 из 2');
      assert.equal(await results.getByText('Не рассчитано', { exact: true }).count(), 1);
      const openGroup = results.getByRole('listitem').filter({ hasText: group.title }).getByRole('button');
      await openGroup.click();
      await page.getByRole('heading', { name: 'Сравнение параметров' }).waitFor();
      await page.getByRole('button', { name: 'К сценариям' }).click();
      assert.ok(await openGroup.evaluate(el => el === document.activeElement));
      await editor.fill('Предложение нефти: −7%');
      await results.getByRole('button', { name: 'Повторить только этот сценарий' }).click();
      await results.getByRole('button', { name: 'Открыть результат' }).last().waitFor();
      await page.waitForFunction(() => document.activeElement?.textContent === 'Открыть результат'
        && document.activeElement.closest('li')?.textContent.includes('Свой сценарий'));
      await results.getByText('Отправленное описание: Предложение нефти: −7%').waitFor();
      assert.deepEqual(requests.map(job => job.scenarioId ?? job.description), [
        'oil-0', 'oil-1', 'oil-2', 'oil-3', 'Рост ставки', 'Предложение нефти: −7%',
      ]);
      const previousSelection = results.getByRole('status').getByText('Результаты относятся к предыдущему выбору или описанию.');
      assert.equal(await previousSelection.count(), 0);
      await page.getByRole('checkbox', { name: /Изменение предложения нефти/ }).uncheck();
      await previousSelection.waitFor();
      await page.getByRole('checkbox', { name: /Изменение предложения нефти/ }).check();
      assert.equal(await previousSelection.count(), 0);
      await editor.fill('Другая гипотеза');
      await previousSelection.waitFor();
      assert.equal(await results.getByText('Отправленное описание: Предложение нефти: −7%').count(), 1);
      const openCustom = results.getByRole('listitem').filter({ hasText: 'Свой сценарий' }).getByRole('button');
      await openCustom.click();
      await page.getByRole('heading', { name: 'Результат стресс-теста' }).waitFor();
      await page.getByRole('button', { name: 'К сценариям' }).click();
      assert.ok(await openCustom.evaluate(el => el === document.activeElement));
      assert.ok(await page.locator('.phone-main').evaluate(el => el.scrollWidth <= el.clientWidth));
      if (width === 390 && process.env.MULTISELECT_SCREENSHOT) {
        await page.locator('.launch').screenshot({ path: process.env.MULTISELECT_SCREENSHOT });
      }
      failOil = true;
      await editor.fill('Рост ставки');
      await launch.click();
      await page.waitForFunction(() => document.activeElement?.id === 'description');
      assert.equal(await results.getByText('Не рассчитано', { exact: true }).count(), 2);
      const retryOil = results.getByRole('listitem').filter({ hasText: group.title }).getByRole('button', { name: /Повторить/ });
      await retryOil.click();
      await page.waitForFunction(() => document.activeElement?.textContent === 'Повторить только этот сценарий'
        && document.activeElement.closest('li')?.textContent.includes('Изменение предложения нефти'));
      failOil = false;
      await retryOil.click();
      await page.waitForFunction(() => document.activeElement?.textContent === 'Открыть результат'
        && document.activeElement.closest('li')?.textContent.includes('Изменение предложения нефти'));
      assert.equal(await editor.getAttribute('aria-invalid'), 'true');
      await page.getByRole('checkbox', { name: /Изменение предложения нефти/ }).uncheck();
      await editor.fill('Отдельный прогон');
      try {
        await Promise.all([
          page.waitForRequest(request => request.method() === 'POST' && request.postDataJSON()?.description === 'Отдельный прогон'),
          page.getByRole('button', { name: 'Проверить и рассчитать', exact: true }).click(),
        ]);
        assert.ok(await results.getByRole('status').getByText('Готово: 1 из 2').isVisible());
        assert.ok(await previousSelection.isVisible());
      } finally { finishSingle(); }
      await page.getByRole('heading', { name: 'Результат стресс-теста' }).waitFor();
      await page.close();
      console.log(`${width}px PASS`);
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
