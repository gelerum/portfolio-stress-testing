const assert = require('node:assert/strict');
const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2] ?? 'http://127.0.0.1:8081/';
  const positions = [['SBER', 240], ['T', 90], ['NLMK', 100], ['SNGS', 40], ['GAZP', 50], ['SIBN', 40], ['LKOH', 80],
    ['TATN', 50], ['MTSS', 80], ['NVTK', 50], ['TRNFP', 30], ['YDEX', 150], ['RU000A107RZ0', 50]];
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    for (const width of [320, 390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      const holdingsResponse = page.waitForResponse(r => r.url().endsWith('/api/v1/portfolio'));
      await page.goto(url);
      const response = await holdingsResponse;
      assert.equal(response.status(), 200);
      const payload = await response.json();
      assert.deepEqual(payload.positions.map(p => [p.ticker, p.valueRub / 1000]), positions);
      assert.ok(payload.history.length > 30);
      assert.equal(payload.totalRub, 1_050_000);
      assert.equal(payload.positions.at(-1).type, 'bond');
      await page.getByRole('button', { name: 'Все позиции (13)' }).waitFor();
      for (const [symbol] of positions.slice(0, 3)) await page.locator(`#home-position-${symbol} .instrument-icon`).waitFor();
      assert.equal(await page.locator('#home-position-YDEX').count(), 0);
      assert.equal(await page.getByText('Демо-акция', { exact: true }).count(), 0);
      await page.getByText('Учебный портфель · Оценка на 28.11.2026', { exact: true }).waitFor();
      await page.getByRole('button', { name: /Брокерский счёт/ }).click();
      await page.getByRole('heading', { name: 'Позиции в портфеле', exact: true }).waitFor();
      await page.getByText('Учебный портфель · Оценка на 28.11.2026', { exact: true }).waitFor();
      if (width === 390 && process.env.HOLDINGS_UI_SCREENSHOT) {
        await page.screenshot({ path: process.env.HOLDINGS_UI_SCREENSHOT });
      }
      for (const [symbol, value] of positions) {
        const row = page.locator(`#account-position-${symbol}`);
        assert.match(await row.textContent(), new RegExp(`${value}\\s000`));
        assert.equal(await row.locator('.instrument-icon').count(), 1);
      }
      const bond = page.locator('#account-position-RU000A107RZ0');
      assert.match(await bond.textContent(), /ГК Самолет БО-П13/);
      await bond.locator('img').evaluate(img => img.decode());
      await bond.click();
      await page.getByRole('heading', { name: 'ГК Самолет БО-П13' }).waitFor();
      await page.getByText('Условная стоимость позиции', { exact: true }).waitFor();
      await page.getByText('Учебная оценка. Покрытие указано в условиях сценария.').waitFor();
      if (width === 390 && process.env.BOND_UI_SCREENSHOT) await page.screenshot({ path: process.env.BOND_UI_SCREENSHOT });
      await page.getByRole('button', { name: 'Назад', exact: true }).click();
      await page.locator('#account-position-YDEX').click();
      await page.getByRole('heading', { name: 'YDEX' }).waitFor();
      assert.match(await page.locator('.app-sum').textContent(), /150\s000/);
      await page.waitForFunction(() => document.activeElement?.textContent === 'YDEX');
      await page.getByRole('button', { name: 'Назад', exact: true }).click();
      await page.waitForFunction(() => document.activeElement?.id === 'account-position-YDEX');
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      const ring = page.locator('.portfolio-ring');
      const image = () => ring.evaluate(el => el.style.backgroundImage);
      await page.locator('.structure-lines').getByText('Облигации', { exact: true }).waitFor();
      assert.equal(await page.locator('.reference-chart rect').count(), 30);
      await page.getByRole('button', { name: 'Отрасли', exact: true }).click();
      assert.match(await image(), /100%/);
      const shares = await page.locator('.structure-lines > div').allTextContents();
      assert.deepEqual(shares.map(s => s.replace(/\s(?=%)/g, '')), [
        'Нефтегаз32,4%', 'Финансы31,4%', 'Технологии14,3%', 'Металлургия9,5%', 'Телеком7,6%', 'Облигации4,8%',
      ]);
      assert.deepEqual(errors, []);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await page.close();
      console.log(`${width}px PASS`);
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
