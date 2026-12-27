// Run from the presentation machine. No API interception or internal bridge.
const assert = require('node:assert/strict');
const { stat, writeFile } = require('node:fs/promises');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { chromium } = require('playwright');
const reference = require('../docs/research/artifacts/rebalance-acceptance/browser-report.json');

const deadlineMs = 30_000;

async function run(browser, url, attempt) {
  const viewport = attempt === 1 ? { width: 390, height: 844 } : { width: 1440, height: 900 };
  const context = await browser.newContext({ viewport, serviceWorkers: 'block',
    ...(url.hostname.endsWith('.ngrok-free.dev') && { extraHTTPHeaders: { 'ngrok-skip-browser-warning': '1' } }) });
  let timer;
  let phase = 'открытие браузера';
  try {
    const page = await context.newPage();
    const requests = [];
    const errors = [];
    page.on('pageerror', () => errors.push(true));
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
        page.waitForResponse(r => ['scenarios/prepared', 'scenarios'].some(name => isApi(r.request(), 'GET', name))),
        page.getByRole('button', { name: /Стресс-тест портфеля/ }).click(),
      ]);
      assert.equal(catalogResponse.status(), 200, 'Каталог не вернул HTTP 200');
      const catalog = await catalogResponse.json();
      const candidate = catalog.candidates.find(item => item.id === reference.scenarioId);
      phase = 'проверка доступности закреплённой карточки';
      assert.equal(candidate?.available, true);
      const checkbox = page.getByRole('checkbox', { name: candidate.title, exact: true });
      await checkbox.or(page.getByRole('radio', { name: candidate.title, exact: true })).check();
      const runStarted = performance.now();
      phase = 'отправка и чтение сохранённого отчёта';
      const submission = wait('POST', 'runs');
      const submittedBody = submission.then(res => res.json());
      submittedBody.catch(() => {});
      const initialReport = catalog.asyncRuns ? page.waitForResponse(async r => {
        const target = new URL(r.url());
        return r.status() === 200 && target.origin === url.origin && /^\/api\/v1\/reports\/[0-9a-f-]+$/.test(target.pathname)
          && isApi(r.request(), 'GET', `reports/${(await submittedBody).runId}`);
      }) : null;
      // A refused submission also closes the page; don't leak an unhandled waiter rejection.
      initialReport?.catch(() => {});
      const [response] = await Promise.all([
        submission, page.getByRole('button', { name: /^Рассчитать/ }).click(),
      ]);
      assert.equal(response.status(), catalog.asyncRuns ? 202 : 200, 'Неожиданный HTTP-статус запуска');
      const submitted = await submittedBody;
      const reportResponse = initialReport ? await initialReport : response;
      assert.equal(reportResponse.status(), 200);
      const actual = catalog.asyncRuns ? await reportResponse.json() : submitted;
      const checkReceipt = async r => {
        if (!/^[0-9a-f]{64}$/.test(submitted.reportReceipt ?? '') ||
            await r.request().headerValue('x-report-receipt') !== submitted.reportReceipt) throw new Error('receipt mismatch');
      };
      if (catalog.asyncRuns) await checkReceipt(reportResponse);
      assert.equal(actual.runId, submitted.runId);
      phase = 'сверка чисел и графиков';
      const { runId, scenarioId, decision } = actual;
      assert.equal(scenarioId, reference.scenarioId, 'Запущена другая карточка');
      assert.match(runId, /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i);
      assert.deepEqual(decision, reference.decision, 'Результат расчёта отличается от принятого отчёта');
      const summary = page.getByRole('region', { name: 'Эффект разового ребаланса' });
      await summary.waitFor();
      assert.match(await summary.textContent(), /-8,10\s₽/);
      assert.match(await summary.textContent(), /-9,26\s₽/);
      const scope = page.locator('.report-scope').filter({ hasText: 'Переоценка' });
      await scope.waitFor();
      assert.match(await scope.textContent(), /1 из 1 позиций · дат сравнения: 1/);
      assert.match(await scope.textContent(), /Рыночный срез на|Дата рыночного среза не указана/);
      const increment = summary.locator('.decision-shock-effect');
      assert.match(await increment.textContent(), /-1,17\s₽/);
      assert.match(await summary.textContent(), /19,9547%/);
      assert.match(await summary.textContent(), /Целевой вес не достигнут/);
      const charts = page.getByRole('region', { name: 'Стоимость с ребалансом и без' });
      await charts.getByText('Стоимость по всем датам', { exact: true }).click();
      assert.equal(await charts.locator('svg circle.decision-value-line').count(), 4, 'Однодневный отчёт должен показывать точки');
      assert.equal(await charts.locator('tbody tr:visible').count(), 2);
      for (const { series } of [decision.base, decision.stress]) {
        assert.equal(series.length, 1);
        assert(Math.abs(series[0].rebalanceRub - series[0].holdRub - series[0].deltaRub) <= 0.02);
      }
      phase = 'проверка чувствительности без повторного запуска';
      await page.getByText('Сделка и чувствительность', { exact: true }).click();
      const sensitivity = page.getByRole('region', { name: 'Чувствительность', exact: true });
      const fee = sensitivity.getByLabel('Комиссия на сторону');
      const other = decision.sensitivity.find(row => row.feeBp !== decision.feeBp && row.amplitudePct === 100);
      assert(other);
      const previousRows = await sensitivity.locator('tbody').textContent();
      await fee.selectOption(String(other.feeBp));
      assert.notEqual(await sensitivity.locator('tbody').textContent(), previousRows);
      assert.match(await increment.textContent(), /-1,17\s₽/);
      assert.equal(requests.length, 1);
      phase = 'повторное открытие отчёта после перезагрузки';
      await page.reload();
      await page.getByRole('button', { name: 'Аналитика', exact: true }).click();
      await page.getByRole('button', { name: /Стресс-тест портфеля/ }).click();
      const history = page.locator('details').filter({ has: page.locator('summary').filter({ hasText: 'Сохранённые расчёты' }) });
      await history.locator('summary').click();
      const [reopened] = await Promise.all([
        wait('GET', `reports/${runId}`), history.getByRole('button', { name: actual.title, exact: true }).click(),
      ]);
      assert.equal(reopened.status(), 200);
      await checkReceipt(reopened);
      const saved = await reopened.json();
      assert.deepEqual(saved.decision, decision);
      assert.deepEqual(saved.passport, actual.passport);
      await summary.waitFor();
      await scope.waitFor();
      assert.match(await summary.textContent(), /-8,10\s₽/);
      assert.match(await summary.textContent(), /-9,26\s₽/);
      assert.match(await increment.textContent(), /-1,17\s₽/);
      assert.equal(requests.length, 1);
      assert.deepEqual(errors, []);
      const evidence = process.env.REBALANCE_EVIDENCE_DIR;
      if (evidence) {
        phase = 'запись свидетельств без квитанций';
        const write = (name, value) => writeFile(path.join(evidence, `${attempt}-${name}.json`),
          JSON.stringify(value, (key, field) => key === 'reportReceipt' ? undefined : field, 2) + '\n', { flag: 'wx', mode: 0o600 });
        const { snapshotSha256, modules } = saved.passport;
        await write('browser', actual);
        await write('readback', { schemaVersion: 1, snapshot: snapshotSha256,
          refs: modules.map(({ id, version, sha256 }) => [id, version, sha256]), report: saved });
      }
      const end = performance.now();
      return { attempt, runId, status: response.status(), catalogMs: Math.round(runStarted - catalogStarted),
        runMs: Math.round(end - runStarted), totalMs: Math.round(end - start) };
    };
    return await Promise.race([check(), new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`Прогон ${attempt}: отчёт не готов за 30 с`)), deadlineMs);
    })]);
  } catch {
    throw new Error(`Прогон ${attempt}: не пройден этап «${phase}»`);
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
  const [address, video] = process.argv.slice(2);
  assert(address, 'Использование: node examples/rehearse_rebalance.cjs <URL стенда> [путь к WebM]');
  const url = new URL(address);
  assert(['http:', 'https:'].includes(url.protocol) && !url.username && !url.password && !url.search && !url.hash,
    'Нужен HTTP(S)-адрес стенда без учётных данных');
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
  try {
    if (video) console.log(JSON.stringify({ backup: await verifyVideo(browser, path.resolve(video)) }));
    const first = await run(browser, url, 1);
    console.log(JSON.stringify(first));
    const second = await run(browser, url, 2);
    assert.notEqual(first.runId, second.runId, 'Повтор использовал UUID первого запуска');
    console.log(JSON.stringify(second));
    console.log(`GO: 2/2${video ? ' и локальное резервное видео' : ''}`);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  const stage = /^Прогон [12]: не пройден этап «[^»]+»$/.test(error.message) ? error.message : 'проверьте адрес, Chromium и параметры запуска';
  console.error(`NO-GO: ${stage}`);
  process.exitCode = 1;
});
