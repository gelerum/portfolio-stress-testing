// Real browser acceptance for the four retained Discovery cards. No route mocks.
const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = new URL(process.argv[2] || 'http://127.0.0.1:8081/');
  assert(['https:', 'http:'].includes(url.protocol) && !url.username && !url.password && !url.search);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 844 },
      ...(url.hostname.endsWith('.ngrok-free.dev') && { extraHTTPHeaders: { 'ngrok-skip-browser-warning': '1' } }) });
    const reports = new Map();
    page.on('response', async response => {
      if (!new URL(response.url()).pathname.startsWith('/api/v1/reports/') || response.status() !== 200) return;
      try {
        const report = await response.json();
        if (report.conditionalMetric) reports.set(report.conditionalMetric.channel, report);
      } catch { /* The acceptance below requires all four reports. */ }
    });
    await page.goto(url.href);
    await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
    await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
    for (const name of [/Ограничения ЕС на импорт российского СПГ/, /Антициклическая надбавка/, /Уход Мигеля/, /Смена руководства Ирана/]) {
      await page.getByRole('checkbox', { name }).check({ timeout: 8000 });
    }
    await page.getByRole('button', { name: /^Рассчитать/ }).click({ timeout: 8000 });
    await page.getByText('Рассчитано: 4 · Без численной оценки: 0 · В работе: 0', { exact: true }).waitFor({ timeout: 40000 });
    const expected = { BANK_CAPITAL_BUFFER: [-.25, -.5, -1], LNG_REPLACEMENT_MARGIN: [25, 50, 75, 100],
      BRENT_PRICE_INDEX: [90, 95, 105, 110], CONTRACT_PAYMENT: [50, 75, 100] };
    for (const [channel, values] of Object.entries(expected)) {
      const report = reports.get(channel);
      assert(report, `missing ${channel}`);
      assert.match(report.scenarioId, /^rec-/);
      assert(report.passport.sourceIds.length > 0);
      assert.deepEqual(report.conditionalMetric.points.map(point => point.value), values);
      assert(!report.currency && !report.positions.length);
      console.log(channel, report.runId);
    }
    const history = page.locator('summary').filter({ hasText: 'Сохранённые расчёты' });
    if (!(await history.evaluate(el => el.parentElement.open))) await history.click();
    const bank = reports.get('BANK_CAPITAL_BUFFER');
    const [reopened] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith(`/api/v1/reports/${bank.runId}`) && r.status() === 200),
      page.getByRole('button', { name: bank.title, exact: true }).click(),
    ]);
    assert.deepEqual(await reopened.json(), bank);
    await page.getByRole('heading', { name: 'Чувствительность к условным параметрам', exact: true }).waitFor({ timeout: 8000 });
    assert.equal(await page.locator('tbody tr:visible').count(), 3);
    console.log('PASS: 4/4 Discovery cards; saved bank report reopened');
  } finally { await browser.close(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
