const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2] ?? 'http://127.0.0.1:8081/';
  const prefix = process.argv[3] ?? '.playwright-mcp/demo-reference';
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 834 }, deviceScaleFactor: 1 });
    const shot = name => page.screenshot({path: `${prefix}-${name}.png`});
    await page.goto(url);
    await page.getByText('Все позиции (12)', {exact: true}).waitFor();
    await page.evaluate(() => document.fonts.ready);
    await page.locator('#home-position-SBER img').evaluate(image => image.decode());
    await shot('home');
    await page.getByRole('button', {name: /Брокерский счёт/}).click();
    await page.locator('#account-position-SBER img').evaluate(image => image.decode());
    await shot('brokerage');
    await page.getByRole('button', {name:'Назад',exact:true}).click();
    await page.getByRole('button', {name: 'Аналитика', exact: true}).click();
    await page.getByRole('heading', {name:'Аналитика', exact:true}).waitFor();
    await shot('analytics');
    for (const [view, name] of [['Активы','assets'], ['Компании','companies'], ['Отрасли','sectors'], ['Валюта','currency']]) {
      await page.getByRole('button', {name:view,exact:true}).click();
      await page.getByRole('heading',{name:'Структура портфеля'}).evaluate(el => {
        const main = el.closest('main');
        main.scrollTop += el.closest('section').getBoundingClientRect().top - 124;
      });
      await shot(name);
    }
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
