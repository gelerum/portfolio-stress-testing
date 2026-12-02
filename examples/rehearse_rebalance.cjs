// Run from the presentation machine. No API interception or internal bridge.
const assert = require('node:assert/strict');
const { stat } = require('node:fs/promises');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');
const reference = require('../docs/research/artifacts/rebalance-acceptance/browser-report.json');

const deadlineMs = 30_000;

async function run(browser, url, attempt) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: 'block' });
  let timer;
  try {
    const page = await context.newPage();
    const requests = [];
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const isApi = (request, method, name) => {
      const target = new URL(request.url());
      return target.origin === url.origin && target.pathname === `/api/v1/${name}` && request.method() === method;
    };
    page.on('request', request => { if (isApi(request, 'POST', 'runs')) requests.push(request); });
    const wait = (method, name) => page.waitForResponse(response => isApi(response.request(), method, name));
    const check = async () => {
      const start = performance.now();
      await page.goto(url.href, { waitUntil: 'domcontentloaded' });
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      const catalogStarted = performance.now();
      const [catalogResponse] = await Promise.all([
        wait('GET', 'scenarios'), page.getByRole('button', { name: /Стресс-тест портфеля/ }).click(),
      ]);
      assert.equal(catalogResponse.status(), 200, 'Каталог не вернул HTTP 200');
      const catalog = await catalogResponse.json();
      const candidate = catalog.candidates.find(item => item.id === reference.scenarioId);
      assert.equal(candidate?.available, true, 'Закреплённая карточка недоступна');
      await page.getByRole('radio', { name: /Brent: холд или ребаланс/ }).check();
      const runStarted = performance.now();
      const [response] = await Promise.all([
        wait('POST', 'runs'), page.getByRole('button', { name: 'Рассчитать', exact: true }).click(),
      ]);
      assert.equal(response.status(), 200, 'Запуск не вернул HTTP 200');
      const actual = await response.json();
      const { runId, scenarioId, decision } = actual;
      assert.equal(scenarioId, reference.scenarioId, 'Запущена другая карточка');
      assert.match(runId, /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i);
      assert.deepEqual(decision, reference.decision, 'Результат расчёта отличается от принятого отчёта');
      const summary = page.getByRole('region', { name: 'Что меняет ребаланс' });
      await summary.waitFor();
      assert.match(await summary.textContent(), /-8,10\s₽/);
      assert.match(await summary.textContent(), /-9,26\s₽/);
      assert.match(await summary.textContent(), /19,9547%/);
      assert.match(await summary.textContent(), /Целевой вес не достигнут/);
      assert.equal(requests.length, 1);
      assert.deepEqual(errors, []);
      const end = performance.now();
      return { attempt, runId, status: response.status(), catalogMs: Math.round(runStarted - catalogStarted),
        runMs: Math.round(end - runStarted), totalMs: Math.round(end - start) };
    };
    return await Promise.race([check(), new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`Прогон ${attempt}: отчёт не готов за 30 с`)), deadlineMs);
    })]);
  } finally {
    clearTimeout(timer);
    await context.close();
  }
}

async function verifyVideo(browser, filename) {
  assert((await stat(filename)).isFile(), 'Резервная запись должна быть локальным файлом');
  const context = await browser.newContext({ offline: true });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    await page.goto(pathToFileURL(filename).href);
    await page.waitForFunction(() => document.querySelector('video')?.readyState >= 2);
    const video = page.locator('video');
    const duration = await video.evaluate(el => {
      el.pause();
      el.currentTime = el.duration - 0.5;
      return el.duration;
    });
    assert(Number.isFinite(duration) && duration > 15, 'Резервная запись неполная');
    await page.waitForFunction(() => {
      const el = document.querySelector('video');
      return !el.error && !el.seeking && el.readyState >= 2 && el.currentTime > el.duration - 0.75;
    });
    return { duration, offline: true };
  } finally {
    await context.close();
  }
}

async function main() {
  const [address, video = path.join(__dirname, '../.playwright-mcp/rebalance-acceptance-backup.webm')] = process.argv.slice(2);
  assert(address, 'Использование: node examples/rehearse_rebalance.cjs <URL стенда> [путь к WebM]');
  const url = new URL(address);
  assert(['http:', 'https:'].includes(url.protocol) && !url.username && !url.password,
    'Нужен HTTP(S)-адрес стенда без учётных данных');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    const backup = await verifyVideo(browser, path.resolve(video));
    console.log(JSON.stringify({ backup }));
    const first = await run(browser, url, 1);
    console.log(JSON.stringify(first));
    const second = await run(browser, url, 2);
    assert.notEqual(first.runId, second.runId, 'Повтор использовал UUID первого запуска');
    console.log(JSON.stringify(second));
    console.log('GO: 2/2 и локальное резервное видео');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(`NO-GO: ${error.message}`); process.exitCode = 1; });
