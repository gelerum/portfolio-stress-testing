const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2] ?? 'http://127.0.0.1:8081/';
  const contextOptions = new URL(url).hostname.endsWith('.ngrok-free.dev')
    ? { extraHTTPHeaders: { 'ngrok-skip-browser-warning': '1' } } : {};
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    const context = await browser.newContext({ ...contextOptions, viewport: { width: 390, height: 844 } });
    const page = await context.newPage();
    page.setDefaultTimeout(10_000);
    const errors = [], requests = [], unexpected = [];
    page.on('pageerror', e => errors.push(e.message));
    const card = (id, title) => ({ id, title, reason: 'Условный стресс', endDate: 'не задан', available: true });
    const old = card('first', 'Стартовый сценарий');
    const fresh = card('fresh', 'Новый сценарий');
    const newest = card('newest', 'Следующий сценарий');
    const pinned = { ...card('fixed', 'Постоянный сценарий'), pinned: true };
    const blockedPin = { ...card('fixed-blocked', 'Постоянный недоступный'), pinned: true, available: false };
    let candidates = [pinned, blockedPin, old];
    let result, id;
    let submitted = 0;
    await context.route('**/api/**', route => {
      const request = route.request();
      const { pathname, search } = new URL(request.url());
      const path = pathname.replace('/api/v1/', '');
      requests.push(`${request.method()} ${path}${search}`);
      if (path === 'portfolio') return route.fulfill({ status: 404, json: { code: 'portfolio_not_available' } });
      if (path === 'scenarios' && !search && request.method() === 'GET') return route.fulfill({ json: {
        mode: 'recommendations', portfolioSnapshotId: 'demo', portfolioRevision: 'v1', portfolioLabel: 'Учебный портфель',
        positionCount: 2, valuationDate: '2026-11-28', customScenarioSupported: true, candidates,
      } });
      if (path === 'scenarios/refreshes' && request.method() === 'POST') {
        assert.deepEqual(request.postDataJSON(), {});
        id = String(++submitted).padStart(32, '0');
        return route.fulfill({ status: 202, json: { id } });
      }
      if (path === `scenarios/refreshes/${id}`) return route.fulfill({ json: result });
      unexpected.push(request.url());
      return route.abort();
    });
    const openStress = async p => {
      await p.getByRole('button', { name: 'Аналитика', exact: true }).click();
      await p.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
    };
    const checkbox = (p, scenario) => p.getByRole('checkbox', { name: scenario.title, exact: true });
    const refresh = page.getByRole('button', { name: 'Обновить', exact: true });
    // An obsolete browser-side catalog must not replace the server's list.
    await page.addInitScript(() => localStorage.setItem('ts.scenario-catalog.v3', JSON.stringify({
      mode: 'recommendations', portfolioSnapshotId: 'demo', candidates: [{ id: 'legacy', title: 'Старая копия' }],
    })));
    await page.goto(url);
    await openStress(page);
    await checkbox(page, old).check();
    assert.equal(submitted, 0);
    assert.equal(await page.getByText('Старая копия').count(), 0);

    result = { state: 'failed', code: 'scenario_catalog_unavailable' };
    await refresh.click();
    await page.getByRole('alert').filter({ hasText: 'Не удалось загрузить список сценариев' }).waitFor();
    assert.equal(await checkbox(page, old).isChecked(), true);

    result = { state: 'unchanged' };
    await refresh.click();
    await page.getByRole('status').filter({ hasText: 'Новых сценариев пока нет' }).waitFor();
    assert.equal(await checkbox(page, old).isChecked(), true);
    assert.equal(requests.filter(r => r === 'GET scenarios').length, 1);

    result = { state: 'running' };
    await refresh.click();
    await page.getByRole('status').filter({ hasText: 'Ищем новые сценарии' }).waitFor();
    assert.equal(await checkbox(page, old).isChecked(), true);
    await page.waitForFunction(() => sessionStorage.getItem('ts.scenario-refresh.v1'));
    await page.reload();
    await openStress(page);
    await checkbox(page, old).waitFor();
    assert.equal(submitted, 3);
    candidates = [pinned, blockedPin, fresh];
    result = { state: 'completed' };
    await checkbox(page, fresh).waitFor();
    assert.equal(await checkbox(page, old).count(), 0);
    await checkbox(page, pinned).check();
    await checkbox(page, fresh).check();
    candidates = [pinned, blockedPin, newest];
    await refresh.click();
    await checkbox(page, newest).waitFor();
    assert.equal(await checkbox(page, pinned).isChecked(), true);
    assert.equal(await checkbox(page, blockedPin).isDisabled(), true);
    assert.deepEqual(await page.locator('.event-list input').evaluateAll(inputs => inputs.map(i => i.getAttribute('aria-label'))),
      [pinned.title, blockedPin.title, newest.title]);
    assert.equal(await checkbox(page, fresh).count(), 0);

    const otherContext = await browser.newContext(contextOptions);
    const other = await otherContext.newPage();
    await otherContext.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname;
      if (path === '/api/v1/scenarios') return route.fulfill({ json: {
        mode: 'recommendations', portfolioSnapshotId: 'demo', portfolioLabel: 'Учебный портфель',
        positionCount: 2, valuationDate: '2026-11-28', customScenarioSupported: true, candidates,
      } });
      if (path !== '/api/v1/portfolio') unexpected.push(path);
      return route.fulfill({ status: 404, json: { code: 'not_found' } });
    });
    await other.goto(url);
    await openStress(other);
    await checkbox(other, newest).waitFor();
    assert.deepEqual(unexpected, []);
    assert.deepEqual(errors, []);
    console.log('PASS: одного GET достаточно; сбой и пустой результат сохраняют выбор; поиск переживает перезагрузку');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
