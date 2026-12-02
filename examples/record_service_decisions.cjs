// Silent backup capture of a real service evidence bundle; not the product UI.
const { chromium } = require('playwright');
const { mkdtemp, readFile, rm } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { join } = require('node:path');

const rub = (value) => new Intl.NumberFormat('ru-RU', {
  style: 'currency', currency: 'RUB', maximumFractionDigits: 2,
}).format(value);
const signed = (value) => (value > 0 ? '+' : '') + rub(value);
const effect = (row) => row.stress_shift_minus_hold_rub;

(async () => {
  const [, , json, destination] = process.argv;
  if (!json || !destination) throw new Error('Provide input JSON and output .webm');
  const { comparisons: c, reports, controls_without_report: controls } = JSON.parse(await readFile(json, 'utf8'));
  const oil = c['hormuz/closure'];
  const front = c['ofz/front-end-up'];
  const back = c['ofz/long-end-up'];
  const deadline = oil.daily.at(-1);
  const early = oil.daily.find((row) => row.date === '2026-02-27');
  const screens = [
    ['Ормуз: перенос 20 п.п. из LKOH в SBMM', [
      'Два состава по 1 млн ₽ · один снимок · одно трёхдневное перекрытие.',
      `К концу стресса: ${rub(deadline.hold_stress_rub)} → ${rub(deadline.shift_stress_rub)}.`,
      `Разница на финише: ${signed(effect(deadline))}; на ${early.date}: ${signed(effect(early))}.`,
      'Для инвестора с риском вынужденной продажи раннее отставание важнее финиша.',
      'Позиции, макроряды, цены, сессии и шок синтетические.',
    ], oil],
    ['ОФЗ: перенос 20 п.п. из 10 лет в 2 года', [
      'Одинаковый капитал и одна кривая ЦБ от 07.02.2024; сделки не моделируем.',
      `Длинный конец +100 б.п.: перенос улучшает стресс-оценку на ${signed(effect(back.daily[0]))}.`,
      `Короткий конец +150 б.п.: перенос меняет стресс-оценку на ${signed(effect(front.daily[0]))}.`,
      'Укорочение не универсальная защита: решение зависит от формы сдвига.',
      'Реальные уровни доходности, условные бескупонные позиции и шоки.',
    ], back],
    ['Что проверено на стенде', [
      `${Object.keys(reports).length} сохранённых RunReport. Для каждой пары общий SHA‑256 снимка и одни версии модулей.`,
      'Нулевой шок: база совпадает со стрессом. Вклады сверены на дате отчёта.',
      `Неверный модуль: ${controls['wrong-ref-control']}; неверный снимок: ${controls['invalid-snapshot-control']}.`,
      'Оба отказа — без отчёта. Показаны данные реальных RPC-вызовов тестового стенда.',
      'Допуск модулей тестовый. Это не продуктовый экран, прогноз или проверка Discovery.',
    ], null],
  ];
  const dir = await mkdtemp(join(tmpdir(), 'stage3-record-'));
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE_PATH });
    const context = await browser.newContext({ viewport: { width: 1280, height: 720 },
      recordVideo: { dir, size: { width: 1280, height: 720 } } });
    const page = await context.newPage();
    const video = page.video();
    await page.setContent(`<!doctype html><meta charset="utf-8"><style>
      * { box-sizing: border-box } body { margin: 0; background: #101927; color: #ebf4ff;
        font: 28px/1.35 system-ui, sans-serif; } main { padding: 48px 64px; }
      header { color: #79e1cd; font-size: 19px; } h1 { font-size: 47px; margin: 25px 0; }
      ul { padding-left: 32px } li { margin: 14px 0 } footer { color: #a4bee0; font: 17px/1.5 monospace; }
      </style><main><header></header><h1></h1><ul></ul><footer></footer></main>`);
    for (const [index, [title, lines, report]] of screens.entries()) {
      await page.evaluate(({ index, title, lines, report }) => {
        document.querySelector('header').textContent = `STAGE 3  /  РЕЗЕРВ ПОКАЗА  /  ${index + 1} из 3`;
        document.querySelector('h1').textContent = title;
        document.querySelector('ul').replaceChildren(...lines.map((line) => {
          const li = document.createElement('li'); li.textContent = line; return li;
        }));
        document.querySelector('footer').textContent = report
          ? `RunReport: ${report.run_ids.join(' / ')}` : 'Источник: gRPC Simulation Service / ReportStore';
      }, { index, title, lines, report });
      await page.waitForTimeout(11000);
    }
    await context.close();
    await video.saveAs(destination);
  } finally {
    await browser?.close();
    await rm(dir, { recursive: true, force: true });
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
