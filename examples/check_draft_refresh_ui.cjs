// Chromium regression for free-text validation while Discovery refreshes.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = new URL(process.argv[2] ?? 'http://127.0.0.1:5187/');
  assert(['127.0.0.1', 'localhost'].includes(url.hostname), 'Use a local frontend');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
    let refreshes = 0, posts = 0;
    await page.route('**/api/v1/**', async route => {
      const p = new URL(route.request().url()).pathname;
      if (p === '/api/v1/portfolio') return route.fulfill({ status: 404, json: {} });
      if (p === '/api/v1/scenarios') return route.fulfill({ json: {
        portfolioSnapshotId: refreshes < 2 ? 'snapshot-1' : 'snapshot-2', portfolioRevision: 'same',
        portfolioLabel: 'Тестовый портфель', valuationDate: '2026-11-28', positionCount: 1,
        customScenarioSupported: true, mode: 'recommendations', asyncRuns: true,
        candidates: [{ id: `c${refreshes}`, title: `Вариант ${refreshes}`, available: true, reason: 'Фикстура', endDate: '2026-11-28' }],
      } });
      if (p === '/api/v1/runs' && route.request().method() === 'POST') {
        posts++;
        return route.fulfill({ status: 202, json: { runId: '4ea2050a-be97-4711-a99d-3e619c238395', reportReceipt: 'a'.repeat(64),
          state: 'blocked', code: 'custom_needs_parameters', guidance: { kind: 'missing_parameter' }, attempt: 1, lane: 'agent' } });
      }
      if (p === '/api/v1/scenarios/refreshes') {
        refreshes++;
        return route.fulfill({ status: 202, json: { id: 'b'.repeat(32) } });
      }
      if (p.startsWith('/api/v1/scenarios/refreshes/')) return route.fulfill({ json: { state: 'completed' } });
      return route.fulfill({ status: 404, json: {} });
    });
    await page.goto(url.href);
    await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
    await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
    await page.getByRole('button', { name: /Свой сценарий/ }).click();
    const draft = page.getByRole('textbox', { name: 'Описание сценария' });
    const alert = page.locator('#event-run-message[role=alert]');
    await draft.fill('Акции подешевеют');
    await page.getByRole('button', { name: /^Рассчитать/ }).click();
    await alert.waitFor();
    const explanation = await alert.textContent();
    assert.match(explanation, /Укажите, что изменится и на сколько/);
    await page.getByRole('button', { name: 'Обновить', exact: true }).click();
    await page.getByRole('checkbox', { name: 'Вариант 1' }).waitFor();
    assert.equal(await alert.textContent(), explanation);
    assert.equal(await draft.getAttribute('aria-describedby'), 'event-run-message');
    assert.equal(await draft.getAttribute('aria-invalid'), 'true');
    await draft.fill('Акции Сбера подешевеют на 5%');
    await alert.waitFor({ state: 'detached' });
    assert.equal(await draft.getAttribute('aria-invalid'), null);
    await page.getByRole('button', { name: /^Рассчитать/ }).click();
    await alert.waitFor();
    await page.getByRole('button', { name: 'Обновить', exact: true }).click();
    await page.getByRole('checkbox', { name: 'Вариант 2' }).waitFor();
    await alert.waitFor({ state: 'detached' });
    assert.equal(await draft.getAttribute('aria-invalid'), null);
    assert.equal(posts, 2);
    console.log('PASS: same-snapshot refresh keeps guidance; editing or snapshot change invalidates old guidance');
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
