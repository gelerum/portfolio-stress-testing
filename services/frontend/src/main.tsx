import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { NavigationIcon, Phone, ReferenceScreen, type DemoPortfolio, type Screen } from './phone';
import { DecisionResult, type Decision } from './decision';
import { ImpactBars, PortfolioPlot, type ResultPoint as Point } from './result-visuals';
import { comparable, remember, ReportPassport, savedEntries, ShockComparison, type SavedEntry, type SavedReport } from './saved-reports';
import { runProblem, saveTracked, statusLabel, trackedRuns, trackingEntry, type Guidance, type Status, type TrackedRun } from './run-tracking';
import { displayCopy, displayNotes } from './display-copy';
import './style.css';
import './reference.css';
import './scenarios.css';

type Variant = { id: string; variantLabel: string; available: boolean; sourceIds: string[]; assumptions: string[]; preparedTicket?: string };
type Candidate = { id: string; title: string; available: boolean; pendingApproval?: boolean; instantaneous?: boolean; planningRequired?: boolean; reason: string; endDate: string; kind?: 'portfolio' | 'global'; sourceIds?: string[]; assumptions?: string[]; vetted?: boolean; historyKeys?: string[]; variants?: Variant[];
  pinned?: boolean; limitedPortfolioCoverage?: boolean; preparedTicket?: string; selectableEndDates?: string[]; eventContext?: string; outcomes?: { title: string; channel: string }[] };
type Catalog = {
  portfolioSnapshotId: string; portfolioRevision?: string; portfolioLabel: string; positionCount: number;
  valuationDate: string; customScenarioSupported: boolean; candidates: Candidate[]; mode?: 'recommendations';
  demoTickers?: string[]; asyncRuns?: boolean;
};
const scenarioRefreshKey = 'ts.scenario-refresh.v1';
type RefreshStatus = { state: 'running' } | { state: 'failed'; code: string } | { state: 'completed' | 'unchanged' };
function readScenarioRefresh(): string | undefined {
  try {
    const id = sessionStorage.getItem(scenarioRefreshKey);
    if (id && /^[0-9a-f]{32}$/.test(id)) return id;
  } catch { /* Storage unavailable. */ }
  return undefined;
}
function candidateStatus(item: Candidate) {
  if (!item.available) return item.pendingApproval ? 'Модель на проверке' : item.planningRequired
    ? 'Только просмотр' : 'Нет данных для расчёта';
  if (item.planningRequired || item.limitedPortfolioCoverage) return '';
  return item.variants ? `Вариантов: ${item.variants.length}` : item.vetted ? 'Подготовленный сценарий' : '';
}

function ScenarioTeaser({ title, reason }: { title: string; reason: string }) {
  const text = useRef<HTMLElement>(null);
  const [fits, setFits] = useState(false);
  const normalize = (value: string) => value.trim().replace(/[.!?…]+$/, '').toLocaleLowerCase('ru');
  const distinct = Boolean(reason.trim()) && normalize(title) !== normalize(reason);
  useLayoutEffect(() => {
    const node = text.current;
    if (!node) return;
    const measure = () => setFits(node.offsetHeight <= Math.ceil(2 * parseFloat(getComputedStyle(node).lineHeight)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [distinct, reason]);
  return distinct ? <span className="event-teaser-slot">
    <small ref={text} className="event-teaser" data-fits={fits}>{reason}</small>
  </span> : null;
}

function HorizonSlider({ item, value, onChange }: { item: Candidate; value?: string; onChange: (end: string) => void }) {
  const dates = item.selectableEndDates ?? [];
  if (item.planningRequired) return <p className="muted">Горизонт определяется при планировании.</p>;
  if (item.variants || dates.length < 2) return item.instantaneous && /^\d{4}-\d{2}-\d{2}$/.test(item.endDate)
    ? <p className="muted">Дата сравнения: {date(item.endDate)}.</p> : null;
  const current = value ?? item.endDate;
  const index = dates.indexOf(current);
  if (index < 0) return null;
  return <div className="event-horizon">
    <label htmlFor={`horizon-${item.id}`}>Считать до <strong>{date(current)}</strong></label>
    <input id={`horizon-${item.id}`} type="range" min={0} max={dates.length - 1} step={1} value={index}
      aria-label={`Считать до: ${displayCopy(item.title)}`} aria-valuetext={date(current)}
      onChange={event => onChange(dates[Number(event.target.value)])} />
    <div className="event-horizon-limits" aria-hidden="true"><span>{date(dates[0])}</span><span>{date(dates.at(-1)!)}</span></div>
  </div>;
}

function ScenarioPreview({ item, onClose }: { item: Candidate; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => { if (node?.open) node.close(); };
  }, []);
  const reason = displayCopy(item.reason);
  const context = item.eventContext ? displayCopy(item.eventContext) : '';
  const assumptions = displayNotes(item.assumptions ?? []);
  return <dialog ref={dialog} className="event-preview" aria-labelledby="event-preview-heading" onClose={onClose}
    onClick={event => { if (event.target === event.currentTarget) dialog.current?.close(); }}>
    <div className="event-preview-body">
      <button type="button" className="event-preview-close" autoFocus aria-label="Закрыть" onClick={() => dialog.current?.close()}>×</button>
      <h2 id="event-preview-heading">{displayCopy(item.title)}</h2>
      {reason && reason !== context && <p>{reason}</p>}
      {context && <section><h3>Что пишут в новостях</h3><p>{context}</p></section>}
      {!!item.outcomes?.length && <section>
        <h3>Что может произойти</h3>
        <ul>{item.outcomes.map(outcome => <li key={outcome.title}><strong>{displayCopy(outcome.title)}.</strong> {displayCopy(outcome.channel)}</li>)}</ul>
      </section>}
      {!!item.variants?.length && <section><h3>Значения параметра</h3>
        <ul className="parameter-values">{item.variants.map(variant => <li key={variant.id}>{displayCopy(variant.variantLabel)}</li>)}</ul>
      </section>}
      {!!assumptions.length && <section><h3>Что предполагаем</h3><ul>{assumptions.map((text, i) => <li key={i}>{text}</li>)}</ul></section>}
      {item.available && !item.planningRequired && (item.instantaneous || (item.selectableEndDates?.length ?? 0) > 1) &&
        <p className="muted">{item.instantaneous ? 'Дата сравнения' : 'Самая поздняя дата расчёта'}: {date(item.endDate)}.</p>}
      {item.kind === 'global' && !!item.sourceIds?.some(id => id.startsWith('polymarket:')) && <p className="muted">Гипотеза с Polymarket.</p>}
    </div>
  </dialog>;
}

type Report = SavedReport & {
  title: string; startDate: string; endDate: string; series: Point[]; end: Point; worst: Point | null;
  contributionDate: string; positions: { ticker: string; deltaRub: number }[];
  coverage: { modeledPositions: number; totalPositions: number; comparisonDates: number; endBaseValueShare?: number };
  source: string; limitations: string[]; decision?: Decision;
  issuerInterest?: { ticker: string; referenceBalanceRub: number; quotedRateDeltaPp: number };
  statedTransfers?: { windowDays: number; completedTransfers: number };
  conditionalMetric?: { channel: string; parameterBasis: 'agent_illustrative'; inputLabel: string; outputLabel: string;
    points: { inputBps: number; value: number }[] };
  cohortSensitivity?: { channel: string; denominator: string; firstAxis: string; secondAxis: string;
    points: { cohortSharePct: number; withinCohortPct: number; effectBpsOfBase: number }[] };
  scopedQuantity?: { channel: 'BOSPORUS_OIL_TANKER_FLOW' | 'PANAMA_CONTRACT_RETURN_ELIGIBILITY' |
    'EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY' | 'OPEC_PLUS_QUOTA_REDUCTION'; months?: number;
    relativeEnd?: 'end_of_next_winter'; relativeStart?: 'one_month_after_relief';
    parameterBasis: 'agent_illustrative'; points: { restrictedPct: number; notRestrictedByThisMeasurePct: number }[] };
  fixedBaseCost?: { parameterBasis: 'agent_illustrative'; exposureUnits: number;
    points: { rateDecreaseBps: number; savingsUnits: number }[] };
  tankerSensitivity?: { parameterBasis: 'agent_illustrative'; months: number; affectedPct: number[];
    cancelledWithinAffectedPct: number[]; points: { affectedPct: number; cancelledWithinAffectedPct: number; lostBpsOfBaseline: number }[] };
  gasCapacity?: { months: number; utilization: number; volumeBcm: number[];
    reference: { asOf: string; editions: { editionDate: string; bcfPerYear: number; sourceUrl: string; sourceTable: number; sha256: string }[] } };
  tankerFlow?: { scope: { baselineMbd: number; affectedShare: number; cancelledShareOfAffected: number };
    days: { date: string; baselineMbd: number; retainedMbd: number }[]; lostMillionBbl: number };
};

const dateFormat = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'short', timeZone: 'UTC' });
const date = (iso: string) => dateFormat.format(new Date(`${iso}T00:00:00Z`));
const money = (n: number, signed = false, digits = 2) => `${n.toLocaleString('ru-RU', {
  minimumFractionDigits: digits, maximumFractionDigits: digits, signDisplay: signed ? 'exceptZero' : 'auto',
})} ₽`;
const percent = (n: number | null) => n === null ? 'н/д' : `${n.toLocaleString('ru-RU', {
  maximumFractionDigits: 3, signDisplay: 'exceptZero',
})}%`;
const tone = (n: number) => n < 0 ? 'negative' : n > 0 ? 'positive' : '';
const errors: Record<string, string> = {
  data_unavailable: 'Рыночные данные недоступны. Проверьте снимок данных и попробуйте ещё раз.',
  unsupported_scenario: 'Движок пока не поддерживает этот сценарий. Другой сценарий не был запущен.',
  unknown_portfolio: 'Снимок портфеля изменился. Обновите список сценариев.',
  invalid_request: 'Не удалось отправить сценарий. Проверьте введённые данные.',
  custom_needs_parameters: 'Укажите величину шока. Для модели предложения нефти подходит строка «Предложение нефти: −5%».',
  custom_model_unavailable: 'Для этой гипотезы пока нет допущенной модели расчёта.',
  custom_shock_out_of_range: 'Укажите снижение предложения нефти от 0,01% до 20%.',
  custom_template_unavailable: 'Для этого портфеля нет доступной модели ручного шока. Готовый сценарий не был запущен вместо вашего.',
  scenario_catalog_unavailable: 'Не удалось загрузить список сценариев. Попробуйте ещё раз.',
  scenario_refresh_busy: 'Сервис уже обновляет другую подборку. Попробуйте чуть позже.',
  scenario_refresh_not_found: 'Обновление больше недоступно. Нажмите «Обновить», чтобы запустить новое.',
  scenario_horizon_unavailable: 'Этот сценарий нельзя рассчитать до выбранной даты. Выберите другую дату или обновите подборку.',
  recommendation_plan_unavailable: 'Для этой рекомендации пока нет проверенного расчётного плана. Расчёт не запускался.',
  recommendation_expired: 'Эта подборка устарела. Обновите список сценариев и выберите рекомендацию заново.',
  module_review_failed: 'Модуль не прошёл независимую проверку. Расчёт не выполнен.',
  module_preparation_rate_limited: 'Условие распознано. Подготовка расчётного модуля временно ограничена; менять текст сценария не нужно.',
  scenario_agent_unavailable: 'Сервис планирования или расчёта временно недоступен. Можно повторить запуск.',
  scenario_agent_timeout: 'Сервис не успел завершить расчёт. Можно повторить запуск.',
  report_not_found: 'Сохранённый отчёт недоступен для текущего снимка портфеля.',
  report_unavailable: 'Не удалось прочитать отчёт. Попробуйте ещё раз.',
  run_not_found: 'Запуск недоступен для текущего снимка портфеля.',
  run_key_conflict: 'Подтверждённый запуск относится к другому вводу.',
  missing_market_data: 'Нет необходимого рыночного ряда или котировки на дату оценки. Численный эффект не рассчитан.',
  market_data_recovery_pending: 'Проверенные данные ещё не получены. Для завершённого запуска можно попробовать снова позже.',
  market_data_recovery_failed: 'Не удалось получить подтверждённые котировки от источника. Повторите запуск позже.',
  admitted_module_missing: 'Для расчёта отсутствует необходимая допущенная версия модуля.',
  portfolio_snapshot_changed: 'Снимок портфеля изменился до начала расчёта. Обновите список сценариев.',
  scenario_agent_error: 'Технический сбой при расчёте. Можно запустить сценарий снова.',
};

type RequestFailure = Error & { code?: string; retryable?: boolean; guidance?: Guidance };
const guidanceTitle: Partial<Record<Guidance['kind'], string>> = {
  missing_parameter: 'Нужно уточнить входные данные.',
  ambiguous_instrument: 'Нужно указать точный инструмент.',
  awaiting_module_admission: 'Модуль ждёт допуска. Повторите расчёт после допуска.',
  data_search_exhausted: 'Поиск завершён: подходящие подтверждённые данные не найдены.',
  retry_data_later: 'Поиск данных ещё не завершён. Попробуйте позже.',
};

const planningExplanation = /^Расчёт не запускался\. (?:Проверка первого плана: .*? )?Интерпретация агента: (.+?) Фактор: (.+?) Предложенная модель: (.+?) Не хватает: (.+?)(?: Границы оценки: (.+))?$/;
const planningReason = (message: string) => planningExplanation.test(message)
  ? 'Численной оценки нет. Разбор сценария — в результатах запусков.' : displayCopy(message);

function PlanningExplanation({ message }: { message: string }) {
  const detail = planningExplanation.exec(message);
  if (!detail) return <p>{displayCopy(message)}</p>;
  const [, event, factor, experiment, missing, rawLimits] = detail;
  const limits = displayCopy(rawLimits);
  return <>
    <p><strong>Качественный разбор · без численной оценки</strong></p>
    <dl className="plan-explanation">
      <dt>Гипотеза</dt><dd>{displayCopy(event)}</dd>
      <dt>Как может повлиять на портфель</dt><dd>{displayCopy(factor)}</dd>
      <dt>Что можно проверить следующим шагом</dt><dd>{displayCopy(experiment)}</dd>
      <dt>Что мешает расчёту</dt><dd>{displayCopy(missing)}</dd>
      {limits && <><dt>Границы оценки</dt><dd>{limits}</dd></>}
    </dl>
  </>;
}

function runFailure(payload: { code?: string; detail?: string; guidance?: Guidance }, retryable: boolean): RequestFailure {
  const title = payload.guidance && guidanceTitle[payload.guidance.kind];
  const message = payload.code === 'planning_gap' && typeof payload.detail === 'string'
    ? `${title ?? 'Расчёт не запускался.'} ${payload.detail}`
    : title ?? errors[payload.code ?? ''] ?? (retryable ? 'Временный сбой сервиса. Можно повторить запуск.' : 'Запрос не выполнен.');
  return Object.assign(new Error(message), { code: payload.code, retryable, guidance: payload.guidance });
}

async function request<T>(path: string, body?: object, receipt?: string, key?: string): Promise<T> {
  try {
    const response = await fetch(`/api/v1/${path}`, {
      signal: AbortSignal.timeout(key || receipt || path.startsWith('scenarios') ? 12_000 : 610_000),
      ...(body && { method: 'POST', body: JSON.stringify(body) }),
      headers: { ...(body && { 'Content-Type': 'application/json' }),
        ...(receipt && { 'X-Report-Receipt': receipt }), ...(key && { 'Idempotency-Key': key }) },
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      const retryable = [408, 429, 503, 504].includes(response.status) || (response.status === 502 && !payload.code);
      throw Object.assign(runFailure(payload, retryable), { httpStatus: response.status });
    }
    return await response.json();
  } catch (error) {
    if (error instanceof DOMException && error.name === 'TimeoutError') {
      throw Object.assign(new Error('Расчёт или загрузка заняли слишком много времени. Попробуйте ещё раз.'), { retryable: true });
    }
    if (error instanceof TypeError || error instanceof SyntaxError) {
      throw Object.assign(new Error('Нет связи с сервисом. Проверьте подключение и попробуйте ещё раз.'), { retryable: true });
    }
    throw error;
  }
}

async function waitForScenarioRefresh(id: string): Promise<Exclude<RefreshStatus, { state: 'running' }>> {
  let failures = 0;
  for (;;) {
    try {
      const status = await request<RefreshStatus>(`scenarios/refreshes/${id}`);
      if (status.state === 'completed' || status.state === 'unchanged' || status.state === 'failed') return status;
      if (status.state !== 'running') throw new Error('Не удалось проверить статус обновления.');
      failures = 0;
    } catch (error) {
      if (!(error as RequestFailure).retryable || ++failures >= 3) throw error;
    }
    await new Promise(resolve => setTimeout(resolve, 3_000));
  }
}

function isNonPortfolio(report: Report) {
  return Boolean(report.issuerInterest || report.tankerFlow || report.statedTransfers || report.gasCapacity ||
    report.tankerSensitivity || report.fixedBaseCost || report.scopedQuantity || report.cohortSensitivity || report.conditionalMetric);
}

function ReportScope({ report }: { report: Report }) {
  const { modeledPositions, totalPositions, comparisonDates, endBaseValueShare } = report.coverage;
  const nonPortfolio = isNonPortfolio(report);
  const cutoff = report.passport?.marketCutoff;
  const valueShare = typeof endBaseValueShare === 'number' && Number.isFinite(endBaseValueShare) &&
    endBaseValueShare >= 0 && endBaseValueShare <= 1
    ? `${new Intl.NumberFormat('ru-RU', { style: 'percent', maximumFractionDigits: 2 }).format(endBaseValueShare)} базовой стоимости`
    : 'доля базовой стоимости не подтверждена';
  const source = report.statedTransfers ? 'Условие пользователя'
    : report.gasCapacity ? `Справочные данные EIA · срез ${date(report.gasCapacity.reference.asOf)}`
    : report.conditionalMetric || report.cohortSensitivity || report.scopedQuantity || report.fixedBaseCost || report.tankerSensitivity
      ? 'Иллюстративные параметры агента'
    : report.tankerFlow ? 'Явные условные параметры пользователя'
    : report.issuerInterest ? 'Условная чувствительность процентного дохода, не цена акции'
    : cutoff ? `Рыночный срез на ${date(cutoff)}` : 'Дата рыночного среза не указана в паспорте';
  return <div className="report-scope" aria-label="Охват и источники">
    <p>{nonPortfolio ? 'Операционный результат · портфель не переоценивался'
      : `Переоценка · ${modeledPositions} из ${totalPositions} позиций · дат сравнения: ${comparisonDates} · ${valueShare}`}</p>
    <p>{source}</p>
  </div>;
}

function Result({ report, onBack, backToParameters, children }: {
  report: Report; onBack: () => void; backToParameters: boolean; children: React.ReactNode;
}) {
  const backLabel = backToParameters ? 'К сравнению параметров' : 'К выбору сценария';
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.closest('main')?.scrollTo(0, 0);
    heading.current?.focus({ preventScroll: true });
  }, [report]);
  const interest = report.issuerInterest;
  const tanker = report.tankerFlow;
  const transfers = report.statedTransfers;
  const gas = report.gasCapacity;
  const sweep = report.tankerSensitivity;
  const cost = report.fixedBaseCost;
  const quantity = report.scopedQuantity;
  const cohort = report.cohortSensitivity;
  const metric = report.conditionalMetric;
  const number = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
  const bosporus = quantity?.channel === 'BOSPORUS_OIL_TANKER_FLOW';
  const lng = quantity?.channel === 'EU_RUSSIAN_LNG_CONTRACT_ELIGIBILITY';
  const quota = quantity?.channel === 'OPEC_PLUS_QUOTA_REDUCTION';
  const { modeledPositions, totalPositions, endBaseValueShare, comparisonDates } = report.coverage;
  const partial = modeledPositions < totalPositions;
  const exclusions = report.limitations.filter(item => item.startsWith('Облигации не входят в базовую и стрессовую оценки: ')
    || item.startsWith('Нет пригодных котировок на дату оценки; исключены из обеих веток: '));
  const exclusionsShort = exclusions.map(item => item.slice(item.indexOf(':') + 1).trim().replace(/\.$/, '')).join('; ');
  const metricNotes = displayNotes(report.limitations.slice(0, 2));
  const limitations = displayNotes([...(report.decision?.limitations ?? []),
    ...report.limitations.filter(item => !report.passport?.marketObservations.includes(item))]);
  const title = displayCopy(report.title);
  const source = displayCopy(report.source);
  const positions = [...report.positions].sort((a, b) => Math.abs(b.deltaRub) - Math.abs(a.deltaRub));
  const period = metric ? 'Нормированный условный расчёт' : cohort ? 'Горизонт по условию сценария' : quantity ? (quota ? 'Через месяц после смягчения санкций' : lng ? 'До конца следующей зимы по условию' : `${quantity.months} месяца по условию`) : cost ? 'На одно начисление премии' : sweep ? 'Один месяц по условию' : gas ? `${gas.months} месяцев при 50% мощности` : transfers ? `${transfers.windowDays} дней по условию` : report.startDate === report.endDate
    ? date(report.endDate) : `${date(report.startDate)} — ${date(report.endDate)}`;
  return <>
    <div className="app-toolbar stress-toolbar"><button type="button" className="icon-button" aria-label={backToParameters ? backLabel : 'К сценариям'} onClick={onBack}><NavigationIcon /></button><span>Стресс-тест</span></div>
    <h1 tabIndex={-1} ref={heading}>{report.decision?.targetAllocation || metric || cohort || quantity ? title : cost ? 'Страховая премия в Персидском заливе' : sweep ? 'Чувствительность потока через Ормуз' : gas ? 'Газопровод через Марокко' : transfers ? 'Переводы до приостановки' : tanker ? 'Танкерный поток через Ормуз' : interest ? 'Процентный доход' : report.decision ? 'Холд или ребаланс' : 'Результат стресс-теста'}</h1>
    {report.decision?.targetAllocation ? <p className="muted">{period} · {modeledPositions} из {totalPositions} позиций</p> : <>
      <p className="result-header"><strong>{title}</strong><span className="muted">Учебный портфель · {period}</span></p>
      <ReportScope report={report} />
    </>}
    {metric ? <section className="panel result-hero" aria-labelledby="result-conditional-heading">
      <h2 id="result-conditional-heading">Чувствительность к условным параметрам</h2>
      <table><thead><tr><th scope="col">{metric.inputLabel}</th><th scope="col">{metric.outputLabel}</th></tr></thead>
        <tbody>{metric.points.map(point => <tr key={point.inputBps}><td>{number.format(point.inputBps / 100)}</td>
          <td>{number.format(point.value)}</td></tr>)}</tbody>
      </table>
      {!!metricNotes.length && <ul>{metricNotes.map((text, i) => <li key={i}>{text}</li>)}</ul>}
    </section> : cohort ? <section className="panel result-hero" aria-labelledby="result-cohort-heading">
      <h2 id="result-cohort-heading">Чувствительность к двум допущениям</h2>
      <p>База сравнения: {cohort.denominator}.</p>
      <ol><li>{cohort.firstAxis}</li><li>{cohort.secondAxis}</li></ol>
      <table><thead><tr><th scope="col">Допущение 1</th><th scope="col">Допущение 2</th><th scope="col">Эффект от базы</th></tr></thead>
        <tbody>{cohort.points.map(p => <tr key={`${p.cohortSharePct}-${p.withinCohortPct}`}>
          <td>{p.cohortSharePct}%</td><td>{p.withinCohortPct}{cohort.channel === 'ELECTRONICS_TARIFF_SAVINGS' ? ' п. п.' : '%'}</td>
          <td>{(p.effectBpsOfBase / 100).toLocaleString('ru-RU')}%</td>
        </tr>)}</tbody>
      </table>
    </section> : quantity ? <section className="panel result-hero" aria-labelledby="result-scoped-quantity-heading">
      <h2 id="result-scoped-quantity-heading">{quota ? 'Условное сокращение квоты, не добычи' : lng ? 'Доля контрактов, на которые распространяется запрет' : bosporus ? 'Доля потерянного объёма нефтетанкерного груза' : 'Доля рейсов, удержанных обходными контрактами'}</h2>
      <p>{quota ? 'От прежней суммарной квоты затронутой группы ОПЕК+. Изменение от этого решения начинается только через месяц.' : lng ? 'По числу иначе допустимых новых и действующих контрактов на российский СПГ. Запрет касается новых, а действующие можно исполнять до конца следующей зимы.' : bosporus ? 'От ожидаемого без меры нефтетанкерного объёма через Босфор за три месяца. Контейнеры не входят в базу.'
        : 'От перенаправленных рейсов, которые иначе могли бы вернуться за этот квартал. Каждый рейс считается один раз.'}</p>
      <ul>{quantity.points.map(p => <li key={p.restrictedPct}>
        <strong>{p.restrictedPct}%</strong> {quota ? 'снято с квоты' : lng ? 'запрещено как новые контракты' : bosporus ? 'потеряно' : 'удержано контрактами'}; {p.notRestrictedByThisMeasurePct}% не затронуто этой мерой.
      </li>)}</ul>
      <p>{quota ? 'Фактическая добыча и объём экспорта после смягчения санкций не оценивались.' : lng ? 'Фактические поставки и точная календарная дата не оценивались.' : bosporus ? 'Абсолютный поток не оценивался.' : 'Отсутствие договорного барьера не означает фактический возврат.'}</p>
    </section> : cost ? <section className="panel result-hero" aria-labelledby="result-fixed-cost-heading">
      <h2 id="result-fixed-cost-heading">Условная экономия на страховой премии</h2>
      <p>На {cost.exposureUnits.toLocaleString('ru-RU')} условных единиц страховой стоимости, при том же покрытии.</p>
      <ul>{cost.points.map(p => <li key={p.rateDecreaseBps}>Снижение на {p.rateDecreaseBps} б. п. — экономия {' '}
        <strong>{p.savingsUnits.toLocaleString('ru-RU')} условных единиц</strong>.</li>)}</ul>
      <p>Ограничения на экспорт остаются в силе.</p>
    </section> : sweep ? <section className="panel result-hero" aria-labelledby="result-sweep-heading">
      <h2 id="result-sweep-heading">Потеря в процентах от базового танкерного объёма</h2>
      <p>Пролив открыт, прочие суда не моделируются.</p>
      <table>
        <thead><tr><th scope="col">Затронутая доля базы</th><th scope="col">Отменено в этой группе после замещения</th><th scope="col">Потеря от базы</th></tr></thead>
        <tbody>{sweep.points.map(p => <tr key={`${p.affectedPct}-${p.cancelledWithinAffectedPct}`}>
          <td>{p.affectedPct}%</td><td>{p.cancelledWithinAffectedPct}%</td>
          <td>{(p.lostBpsOfBaseline / 100).toLocaleString('ru-RU')}%</td>
        </tr>)}</tbody>
      </table>
    </section> : gas ? <section className="panel result-hero" aria-labelledby="result-capacity-heading">
      <h2 id="result-capacity-heading">Условный объём за полгода</h2>
      <ul>{gas.reference.editions.map((row, i) => <li key={row.sha256}>
        <strong>{gas.volumeBcm[i].toLocaleString('ru-RU', { minimumFractionDigits: 2 })} млрд м³</strong>
        {' — '}<a href={row.sourceUrl}>EIA, {date(row.editionDate)}, таблица {row.sourceTable}</a>
        {' · '}{row.bcfPerYear} млрд куб. футов в год
      </li>)}</ul>
      <p>Два опубликованных ориентира мощности расходятся.</p>
    </section> : transfers ? <section className="panel result-hero" aria-labelledby="result-transfers-heading">
      <h2 id="result-transfers-heading">Завершённые переводы за неделю</h2>
      <p className="result-amount">{transfers.completedTransfers} <small>переводов</small></p>
      <p>По условию сценария переводы не проводились.</p>
    </section> : tanker ? <section className="panel result-hero" aria-labelledby="result-tanker-heading">
      <h2 id="result-tanker-heading">Условная потеря танкерного объёма</h2>
      <p className="result-amount">{tanker.lostMillionBbl.toLocaleString('ru-RU', { maximumFractionDigits: 4 })} <small>млн баррелей за месяц</small></p>
      <p>Поток в сутки: {tanker.scope.baselineMbd.toLocaleString('ru-RU')} → {tanker.days[0]?.retainedMbd.toLocaleString('ru-RU')} млн баррелей.</p>
      <p>Пролив остаётся открытым. Прочие суда, Brent и стоимость портфеля не моделируются.</p>
    </section> : interest ? <>
      <section className="panel result-hero" aria-labelledby="result-interest-heading" data-tone={tone(report.end.deltaRub)}>
        <div className="result-hero-head"><h2 id="result-interest-heading">Изменение дохода {interest.ticker}</h2></div>
        <p className="result-amount">{money(report.end.deltaRub, true)} <small>в год</small></p>
        <p className="result-hero-scope">При полном переносе изменения ставки на заёмщиков.</p>
        <p className="result-hero-scope"><strong>Стоимость портфеля не рассчитана.</strong> Переоценено 0 из {totalPositions} позиций.</p>
      </section>
      <section className="panel result-chart" aria-labelledby="result-interest-chart">
        <h2 id="result-interest-chart">Если ставка изменится слабее</h2>
        <p className="muted">Годовой эффект при условном остатке {money(interest.referenceBalanceRub, false, 0)}.</p>
        <ImpactBars rows={[25, 50, 100].map(share => ({ id: String(share), label: `${share}% от изменения ставки`, value: report.end.deltaRub * share / 100 }))} money={money} />
      </section>
    </> : report.decision ? <>
      {!report.decision.targetAllocation && partial && <p className="notice">Учтено {modeledPositions} из {totalPositions} позиций.{exclusionsShort && ` Не вошли: ${exclusionsShort}.`}</p>}
      <DecisionResult key={report.runId} decision={report.decision} money={money} date={date} />
    </> : <>
      <section className="panel result-hero" aria-labelledby="result-impact-heading" data-tone={tone(report.end.deltaRub)}>
        <div className="result-hero-head"><h2 id="result-impact-heading">Разница с базой</h2><span>{date(report.end.date)}</span></div>
        <p className="result-amount">{money(report.end.deltaRub, true)}{report.end.deltaPct !== null && <small>{percent(report.end.deltaPct)}</small>}</p>
        <p className="result-hero-scope">{partial ? <strong>Только учтённые позиции: {modeledPositions} из {totalPositions}.</strong>
          : <>Учтено {modeledPositions} из {totalPositions} позиций.</>}
        {endBaseValueShare === 1 && ' Покрыто 100% базовой стоимости.'}</p>
        {exclusionsShort && <p className="result-hero-scope">Не вошли: {exclusionsShort}.</p>}
        {report.series.length > 1 && <dl className="result-second-metric"><dt>Худшее отставание от базы</dt>
          <dd>{report.worst ? <><strong>{money(report.worst.deltaRub, true)}</strong>{report.worst.deltaPct !== null && ` · ${percent(report.worst.deltaPct)}`} · {date(report.worst.date)}</> : 'Отставания не было'}</dd></dl>}
      </section>
      <PortfolioPlot series={report.series} end={report.end} worst={report.worst} partial={partial} money={money} date={date} />
      {positions.length > 0 && <section className="panel result-chart" aria-labelledby="result-contributions">
        <h2 id="result-contributions">Вклад отдельных бумаг</h2>
        <p className="muted">Разница с базой на {date(report.contributionDate)}.</p>
        <ImpactBars rows={positions.map((position, index) => ({ id: `${position.ticker}:${index}`, label: position.ticker, value: position.deltaRub }))} money={money} />
      </section>}
    </>}
    {!report.decision && <p className="result-availability muted">{isNonPortfolio(report)
      ? 'Этот отчёт не оценивает стоимость портфеля, поэтому сравнения с ребалансом и без него нет.'
      : 'Показано сравнение базы и стресса без ребаланса. Для этого расчёта не задана проверенная сделка ребаланса.'}</p>}
    <details className="panel result-details"><summary>О расчёте</summary>
      <div className="result-details-copy">
        {metric ? <p>Здесь показан только выбранный условный эффект. Остальные каналы и цены бумаг не оценивались.</p> : cohort ? <p>Эффект — произведение доли группы и условного эффекта внутри неё. Остальные каналы не суммируются.</p> : quantity ? <p>Показана только доля выбранной группы на заданном горизонте. Стоимость портфеля не оценивалась.</p> : cost ? <p>Экономия = страховая стоимость × снижение ставки. Исходная ставка должна быть не ниже выбранного снижения.</p> : sweep ? <p>Потеря = затронутая доля × доля отмен внутри неё. Объём в баррелях и стоимость портфеля не оценивались.</p> : gas ? <p>Справочные данные EIA на срез {date(gas.reference.asOf)}. Фактические поставки не оценивались.</p> : transfers ? <p>Источник числа — исходная формулировка гипотезы; рыночные данные не использовались.</p> : tanker ? <p>Затронуто {percent(tanker.scope.affectedShare * 100)} базового объёма. После замещения отменено {percent(tanker.scope.cancelledShareOfAffected * 100)} затронутого объёма.</p> : interest ? <p>Изменение ставки: {interest.quotedRateDeltaPp.toLocaleString('ru-RU', { maximumFractionDigits: 4, signDisplay: 'always' })} п. п. при фиксированном остатке. Не оцениваются объём новых выдач, стоимость фондирования и реакция рынка.</p>
          : <p>{source && `${source} · `}Дат сравнения: {comparisonDates}. {endBaseValueShare !== 1 && 'Доля базовой стоимости не подтверждена.'} Разница рассчитана до округления.</p>}
        {!!limitations.length && <ul>{limitations.map((item, index) => <li key={index}>{item}</li>)}</ul>}
        {report.passport && <ReportPassport report={report} date={date} usesMarketData={!interest && !tanker && !transfers && !sweep && !cost && !quantity && !cohort && !metric} />}
      </div>
    </details>
    {children}
    <button type="button" className="secondary rerun result-return" onClick={onBack}>{backLabel}</button>
  </>;
}

type ParameterResults = { title: string; rows: { label: string; report: Report }[] };
type RunRow = { id: string; title: string; input?: string; endDate?: string; report?: Report; batch?: ParameterResults; error?: string;
  retryable: boolean; state: 'queued' | 'planning' | 'ready' | 'refused' | 'failed' };

function ParameterSummary({ batch, onBack, onOpen, focusedRun }: {
  batch: ParameterResults; onBack: () => void; onOpen: (r: Report) => void; focusedRun?: string;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focusedRun) {
      document.getElementById(`parameter-report-${focusedRun}`)?.focus();
    } else {
      heading.current?.closest('main')?.scrollTo(0, 0);
      heading.current?.focus({ preventScroll: true });
    }
  }, [focusedRun]);
  const coverage = batch.rows[0].report.coverage;
  return <>
    <div className="app-toolbar stress-toolbar"><button type="button" className="icon-button" aria-label="К сценариям" onClick={onBack}><NavigationIcon /></button><span>Стресс-тест</span></div>
    <h1 ref={heading} tabIndex={-1}>Сравнение параметров</h1>
    {coverage.modeledPositions < coverage.totalPositions && <p className="notice">
      Суммы и проценты рассчитаны только для {coverage.modeledPositions} из {coverage.totalPositions} позиций.
    </p>}
    <p className="intro">{displayCopy(batch.title)} · {date(batch.rows[0].report.endDate)}</p>
    <section className="panel result-chart" aria-labelledby="result-variants-heading">
      <h2 id="result-variants-heading">Разница с базой</h2>
      <ImpactBars rows={batch.rows.map(({ label, report }) => ({ id: report.runId!, label: displayCopy(label), value: report.end.deltaRub,
        detail: report.end.deltaPct === null ? undefined : percent(report.end.deltaPct),
        action: <button type="button" className="link parameter-report-link" id={`parameter-report-${report.runId}`}
          aria-label={`Открыть отчёт: ${displayCopy(label)}`} onClick={() => onOpen(report)}>Отчёт ›</button>,
      }))} money={money} />
    </section>
  </>;
}

function App() {
  const [stack, setStack] = useState<Screen[]>(() => new URLSearchParams(location.search).get('view') === 'stress'
    ? ['home', 'analytics', 'stress'] : ['home']);
  const screen = stack.at(-1)!;
  const [account, setAccount] = useState('Все счета');
  const [period, setPeriod] = useState('Месяц');
  const [group, setGroup] = useState('Активы');
  const viewport = useRef<HTMLElement>(null);
  const go = (next: Screen) => setStack(prev => [...prev, next]);
  const back = () => setStack(prev => prev.length > 1 ? prev.slice(0, -1) : prev);
  const [catalog, setCatalog] = useState<Catalog>();
  const [portfolio, setPortfolio] = useState<DemoPortfolio>();
  const [portfolioStatus, setPortfolioStatus] = useState<'loading' | 'ready' | 'error' | 'unsupported'>('loading');
  const [portfolioAttempt, setPortfolioAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    void request<DemoPortfolio>('portfolio').then(data => {
      if (active) { setPortfolio(data); setPortfolioStatus('ready'); }
    }, (failure: { code?: string }) => {
      if (active) setPortfolioStatus(['portfolio_unsupported', 'not_found'].includes(failure.code ?? '') ? 'unsupported' : 'error');
    });
    return () => { active = false; };
  }, [portfolioAttempt]);
  function retryPortfolio() {
    setPortfolioStatus('loading');
    setPortfolioAttempt(n => n + 1);
  }
  const [loading, setLoading] = useState(!catalog);
  const catalogInFlight = useRef(false);
  const [catalogError, setCatalogError] = useState('');
  const [catalogNotice, setCatalogNotice] = useState('');
  const [runError, setRunError] = useState('');
  const [runRetryable, setRunRetryable] = useState(false);
  const [expired, setExpired] = useState<string[]>([]);
  const [batchError, setBatchError] = useState('');
  const [batchRetryable, setBatchRetryable] = useState(false);
  const [draftIssue, setDraftIssue] = useState<{ text: string; snapshotId: string; message: string }>();
  const [selected, setSelected] = useState('');
  const [checkedIds, setChecked] = useState<string[]>([]);
  const [endDates, setEndDates] = useState<Record<string, string>>({});
  const [multiResults, setMultiResults] = useState<RunRow[]>([]);
  const [batchSize, setBatchSize] = useState(0);
  const [startingBatch, setStartingBatch] = useState(false);
  const resultRows = useRef(new Map<string, HTMLLIElement>());
  const [completionFocus, setCompletionFocus] = useState<{ rowId?: string }>();
  const resultOrigin = useRef<string | undefined>(undefined);
  const [editorOpen, setEditorOpen] = useState(false);
  const [includeDraft, setIncludeDraft] = useState(false);
  const [description, setDescription] = useState('');
  const descriptionField = useRef<HTMLTextAreaElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [inspect, setInspect] = useState<Candidate>();
  const [running, setRunning] = useState(false);
  const [report, setReport] = useState<Report>();
  const [parameterResults, setParameterResults] = useState<ParameterResults>();
  const [focusedParameterRun, setFocusedParameterRun] = useState<string>();
  const [progress, setProgress] = useState('');
  const [saved, setSaved] = useState(savedEntries);
  const [tracked, setTracked] = useState(trackedRuns);
  const recovery = useRef(tracked.filter(item => !runProblem(item)));
  const following = useRef(new Map<string, Promise<Report>>());

  function followRun(item: TrackedRun): Promise<Report> {
    const existing = following.current.get(item.key);
    if (existing) return existing;
    function update(next: TrackedRun, remove = false) { setTracked(saveTracked(next, remove)); }
    async function follow() {
      let current = item;
      update(current);
      let failures = 0;
      for (;;) {
        try {
          const known = current.status;
          const status = known
            ? await request<Status>(`runs/${known.runId}`, undefined, known.reportReceipt)
            : await request<Status>('runs', current.selection, undefined, current.key);
          current = { ...current, status };
          update(current);
          if (status.state === 'complete' || status.state === 'partial') {
            const report = await request<Report>(`reports/${status.runId}`, undefined, status.reportReceipt);
            setSaved(remember(report, status.reportReceipt, current.selection.portfolioSnapshotId));
            update(current, true);
            return report;
          }
          if (status.state === 'blocked' || status.state === 'failed') break;
          failures = 0;
        } catch (error) {
          if (!(error as RequestFailure).retryable) {
            update({ ...current, issue: (error as Error).message });
            throw error;
          }
          if (++failures >= 3) throw error; // The same key and receipt remain available for reconnect.
        }
        await new Promise(resolve => setTimeout(resolve, failures ? 2000 * failures : 1500));
      }
      throw runFailure(current.status!, current.status!.state === 'failed');
    }
    const pending = follow().finally(() => following.current.delete(item.key));
    following.current.set(item.key, pending);
    return pending;
  }

  useEffect(() => {
    const active = recovery.current;
    recovery.current = [];
    for (const item of active) void followRun(item).catch(() => { /* Status remains in run history. */ });
  }, []);
  const [pair, setPair] = useState<[Report, Report]>();
  const [reading, setReading] = useState(false);
  const [readError, setReadError] = useState('');
  const alternatives = report?.passport?.comparisonKey ? saved.filter(item => item.runId !== report.runId
    && item.scenarioId !== report.scenarioId && item.key === report.passport?.comparisonKey
    && item.stress !== report.passport?.stressSha256) : [];

  async function reopen(entry: SavedEntry, compareWith?: Report) {
    setReading(true);
    setReadError('');
    try {
      const restored = await request<Report>(`reports/${encodeURIComponent(entry.runId)}`, undefined, entry.receipt);
      if (compareWith) {
        if (!comparable(compareWith, restored)) throw new Error('Варианты нельзя сравнить на общих входах.');
        setPair([compareWith, restored]);
      } else setReport(restored);
    } catch (error) { setReadError((error as Error).message); }
    finally { setReading(false); }
  }
  const heading = useRef<HTMLHeadingElement>(null);
  const restoreFocus = useRef(false);
  const scenarioRefresh = useRef(readScenarioRefresh());
  function trackScenarioRefresh(id?: string) {
    scenarioRefresh.current = id;
    try {
      if (id) sessionStorage.setItem(scenarioRefreshKey, id);
      else sessionStorage.removeItem(scenarioRefreshKey);
    } catch { /* Storage unavailable. */ }
  }
  function showCatalog(next: Catalog, previous?: Catalog) {
    setCatalog(next);
    const samePortfolio = next.portfolioSnapshotId === previous?.portfolioSnapshotId && next.portfolioRevision === previous.portfolioRevision;
    if (samePortfolio && next.candidates.length === previous.candidates.length
      && next.candidates.every((card, i) => card.id === previous.candidates[i].id && card.available === previous.candidates[i].available)) return;
    setRunError('');
    setBatchError('');
    setExpired([]);
    const retainedPins = new Set(samePortfolio ? next.candidates.filter(card => card.pinned && card.available).map(card => card.id) : []);
    setChecked(ids => ids.filter(id => retainedPins.has(id)));
    setEndDates(dates => Object.fromEntries(Object.entries(dates).filter(([id]) => retainedPins.has(id))));
    setIncludeDraft(false);
    setMultiResults([]);
    setExpanded(false);
    setInspect(undefined);
    if (!next.customScenarioSupported) setEditorOpen(false);
    setSelected(next.mode === 'recommendations' ? '' : next.candidates.find(c => c.available)?.id ?? '');
  }

  async function load(mode: 'initial' | 'new' = 'initial') {
    if (catalogInFlight.current) return;
    catalogInFlight.current = true;
    const requestedAt = performance.now();
    setCatalogError('');
    setCatalogNotice('');
    setLoading(true);
    try {
      let current = catalog;
      let id = scenarioRefresh.current;
      if (mode === 'initial') {
        current = await request<Catalog>('scenarios');
        showCatalog(current, catalog);
        if (!catalog && current.mode === 'recommendations' && current.candidates.some(card => card.available)) {
          performance.measure('discovery:first-runnable-catalog', { start: requestedAt, end: performance.now() });
        }
        // Reopening may resume a user's existing search, but never starts one.
        if (current.mode !== 'recommendations' || !id) return;
      }
      if (!id) {
        const started = await request<{ id: string }>('scenarios/refreshes', {});
        id = started.id;
        if (!/^[0-9a-f]{32}$/.test(id)) throw new Error('Сервис не подтвердил запуск обновления.');
        trackScenarioRefresh(id);
      }
      const result = await waitForScenarioRefresh(id);
      if (result.state === 'failed') {
        trackScenarioRefresh();
        throw runFailure(result, true);
      }
      if (result.state === 'unchanged') {
        trackScenarioRefresh();
        setCatalogNotice('Новых сценариев пока нет. Текущая подборка сохранена.');
        return;
      }
      const next = await request<Catalog>('scenarios');
      trackScenarioRefresh();
      performance.measure('discovery:fresh-catalog', { start: requestedAt, end: performance.now() });
      showCatalog(next, current);
    } catch (error) {
      if ((error as RequestFailure).code === 'scenario_refresh_not_found') trackScenarioRefresh();
      setCatalogError((error as Error).message);
    } finally {
      catalogInFlight.current = false;
      setLoading(false);
    }
  }
  useEffect(() => {
    viewport.current?.scrollTo(0, 0);
    if (screen === 'stress') {
      heading.current?.focus({ preventScroll: true });
    }
  }, [screen]);
  useEffect(() => {
    if (screen === 'stress') void load();
  }, [screen]);
  useEffect(() => {
    if (!report && !parameterResults && restoreFocus.current) {
      restoreFocus.current = false;
      const origin = resultOrigin.current && resultRows.current.get(resultOrigin.current)?.querySelector('button');
      resultOrigin.current = undefined;
      if (origin) origin.focus();
      else {
        viewport.current?.scrollTo(0, 0);
        heading.current?.focus({ preventScroll: true });
      }
    }
  }, [report, parameterResults]);

  function openStress() {
    setEditorOpen(false);
    setIncludeDraft(false);
    setRunError('');
    setBatchError('');
    resultOrigin.current = undefined;
    setReport(undefined);
    setParameterResults(undefined);
    go('stress');
  }

  const checked = checkedIds.filter(id => catalog?.candidates.some(card => card.id === id));
  const candidate = catalog?.candidates.find(c => c.id === (catalog.mode === 'recommendations' ? checked.at(-1) : selected));
  const variants = candidate?.variants?.filter(item => item.available) ?? [];
  const recommendations = catalog?.mode === 'recommendations';
  const hasDraft = Boolean(description.trim());
  const hasRecommendation = recommendations && checked.length > 0;
  // A standalone draft can run directly; a batch never picks it up implicitly.
  const custom = Boolean(catalog?.customScenarioSupported && hasDraft && (hasRecommendation ? includeDraft : editorOpen));
  const multiple = checked.length + Number(custom) > 1;
  const resultsList = multiple || Boolean(recommendations && !custom && candidate?.pinned);
  const grouped = !multiple && !custom && Boolean(candidate?.variants);
  const candidates = [...(catalog?.candidates ?? [])].sort((a, b) =>
    a.pinned || b.pinned ? Number(!!b.pinned) - Number(!!a.pinned) : Number(b.available) - Number(a.available));
  const parameterCards = multiple ? candidates.filter(card => checked.includes(card.id) && card.variants)
    : grouped && candidate ? [candidate] : [];
  const invalidInput = Boolean(draftIssue && draftIssue.text === description.trim() &&
    draftIssue.snapshotId === catalog?.portfolioSnapshotId);
  const visibleRunError = custom && invalidInput ? draftIssue!.message : runError;
  const customReady = !custom || !invalidInput;
  const selectionCount = Number(custom) + (recommendations ? checked.length : Number(!custom && Boolean(candidate)));
  const selectionLabel = custom ? hasRecommendation ? `Свой + ${checked.length} ${checked.length === 1 ? 'готовый' : 'готовых'}` : 'Свой сценарий'
    : selectionCount ? `Выбрано: ${selectionCount}` : editorOpen ? 'Опишите свой сценарий' : 'Выберите сценарий';
  const refreshing = loading && !!catalog;
  const firstLoad = loading && !refreshing;
  // A Discovery refresh does not change the pinned snapshot of a free-text request.
  const loadingBlocksRun = loading && (!catalog || !custom || hasRecommendation);
  const refreshDisabled = running || reading || loading;
  const workbench = screen === 'stress' && !pair && !report && !parameterResults;
  useEffect(() => {
    if (editorOpen) descriptionField.current?.focus();
  }, [editorOpen]);
  const completedScenarios = multiResults.filter(row => row.report || row.batch).length;
  const processedScenarios = multiResults.filter(row => row.state !== 'queued' && row.state !== 'planning').length;
  function chosenEndDate(card?: Candidate) {
    if (!card || card.variants || (card.selectableEndDates?.length ?? 0) < 2) return undefined;
    const picked = endDates[card.id];
    return picked !== card.endDate && card.selectableEndDates?.includes(picked) ? picked : undefined;
  }
  function matchesSelection(row: RunRow) {
    if (row.id === 'custom') return custom && row.input === description.trim();
    const id = row.id.slice(5);
    return checked.includes(id) && row.endDate === chosenEndDate(candidates.find(card => card.id === id));
  }
  const selectionChanged = multiResults.length !== checked.length + Number(custom) || multiResults.some(row => !matchesSelection(row));
  const allowed = Boolean(catalog && !loadingBlocksRun && !running && !reading && (custom
    ? catalog.customScenarioSupported && description.trim() && !invalidInput
    : candidate?.available && !expired.includes(candidate.id) && (!grouped || (variants.length >= 4 && variants.length === candidate.variants?.length))));

  useEffect(() => {
    if (!completionFocus || running) return;
    if (completionFocus.rowId) {
      const row = resultRows.current.get(completionFocus.rowId);
      (row?.querySelector('button') ?? row)?.focus();
    }
    else descriptionField.current?.focus();
    setCompletionFocus(undefined);
  }, [completionFocus, running]);

  function toggleEditor() {
    setEditorOpen(!editorOpen);
    if (!recommendations && !editorOpen) setSelected('');
    if (!hasRecommendation && (hasDraft || !recommendations)) {
      setRunError('');
      setBatchError('');
    }
  }

  async function calculate(selection: { description: string } | { scenarioId: string; preparedTicket?: string; endDate?: string }, portfolioSnapshotId: string, title?: string) {
    if (catalog?.asyncRuns) {
      const label = title ?? ('description' in selection ? 'Свой сценарий' :
        (candidates.find(item => item.id === selection.scenarioId)?.title ?? selection.scenarioId)
        + (selection.endDate ? ` · до ${date(selection.endDate)}` : ''));
      return followRun(trackingEntry({ portfolioSnapshotId, ...selection }, label));
    }
    const { reportReceipt, ...result } = await request<Report & { reportReceipt?: string }>('runs', {
      portfolioSnapshotId, ...selection,
    });
    if (reportReceipt) setSaved(remember(result, reportReceipt, portfolioSnapshotId));
    return result;
  }

  async function calculateVariants(card: Candidate, portfolioId: string): Promise<ParameterResults> {
    const variants = card.variants?.filter(item => item.available) ?? [];
    if (variants.length < 4 || variants.length !== card.variants?.length) throw new Error('Полный набор вариантов недоступен.');
    const rows: ParameterResults['rows'] = [];
    let failedLabel = '';
    let completed = 0;
    try {
      const concurrency = catalog?.asyncRuns ? variants.length : 2;
      for (let i = 0; i < variants.length; i += concurrency) {
        const wave = variants.slice(i, i + concurrency);
        setProgress(`Готово: ${completed} из ${variants.length}. Считаем следующие ${wave.length}…`);
        const results = await Promise.allSettled(wave.map(variant => calculate({ scenarioId: variant.id,
          preparedTicket: variant.preparedTicket }, portfolioId, `${card.title} — ${variant.variantLabel}`)));
        completed += results.filter(result => result.status === 'fulfilled').length;
        for (const [j, outcome] of results.entries()) {
          const variant = wave[j];
          failedLabel = variant.variantLabel;
          if (outcome.status === 'rejected') throw outcome.reason;
          const result = outcome.value;
          const base = rows[0]?.report;
          if (!result.passport?.snapshotSha256 || !result.passport.stressSha256 || !result.runId
            || result.scenarioId !== variant.id || (base && (
              base.passport?.snapshotSha256 !== result.passport.snapshotSha256
              || JSON.stringify(base.passport?.modules) !== JSON.stringify(result.passport.modules)
              || JSON.stringify(base.series.map(p => [p.date, p.baseRub])) !== JSON.stringify(result.series.map(p => [p.date, p.baseRub]))
              || rows.some(row => row.report.passport?.stressSha256 === result.passport!.stressSha256)))) {
            throw new Error('Варианты нельзя сравнить: различаются входы или совпадают параметры.');
          }
          rows.push({ label: variant.variantLabel, report: result });
        }
      }
      return { title: card.title, rows };
    } catch (error) {
      const failure = error as RequestFailure;
      throw Object.assign(new Error(`Не удалось завершить сравнение: вариант ${failedLabel}. ${failure.message}${completed ? ' Готовые отчёты доступны в сохранённых расчётах.' : ''}`),
        { retryable: failure.retryable });
    }
  }

  async function runAll() {
    if (!catalog || !candidate || !allowed || !grouped) return;
    setRunning(true);
    setRunError('');
    setBatchError('');
    try {
      setFocusedParameterRun(undefined);
      setParameterResults(await calculateVariants(candidate, catalog.portfolioSnapshotId));
    } catch (error) {
      const failure = error as RequestFailure;
      setBatchError(failure.message);
      setBatchRetryable(!!failure.retryable);
    } finally { setRunning(false); setProgress(''); }
  }

  function customFailureText(failure: Error & { code?: string }) {
    return recommendations && failure.code === 'custom_needs_parameters'
      ? 'Укажите, что изменится и на сколько. Например: «Акции Сбера подешевеют на 5%».'
      : failure.message;
  }

  function showCustomError(failure: RequestFailure) {
    const needsEdit = failure.guidance?.kind === 'missing_parameter' || failure.guidance?.kind === 'ambiguous_instrument' ||
      ['custom_needs_parameters', 'custom_shock_out_of_range', 'custom_model_unavailable'].includes(failure.code ?? '');
    const message = customFailureText(failure);
    if (needsEdit && catalog) {
      setDraftIssue({ text: description.trim(), snapshotId: catalog.portfolioSnapshotId, message });
      setEditorOpen(true);
      setRunError('');
    } else setRunError(message);
    return needsEdit;
  }

  async function runSelected(only?: string) {
    if (!catalog || running || loadingBlocksRun || reading || (!only && (!resultsList || !customReady))) return;
    const portfolioId = catalog.portfolioSnapshotId;
    const selectedCards = candidates.filter(card => checked.includes(card.id) && !expired.includes(card.id));
    const jobs: { id: string; title: string; input?: string; endDate?: string; retryable: boolean;
      run: () => Promise<{ batch?: ParameterResults; report?: Report }> }[] = selectedCards.map(card => ({
      id: `card:${card.id}`, title: card.title, endDate: chosenEndDate(card),
      retryable: card.available && (!card.variants || (card.variants.length >= 4 && card.variants.every(variant => variant.available))),
      run: async () => {
        if (!card.available) throw new Error(card.vetted ? 'Для этого сценария недоступны данные.' : 'Для этой гипотезы пока нет подключённой модели.');
        return card.variants ? { batch: await calculateVariants(card, portfolioId) }
          : { report: await calculate({ scenarioId: card.id, preparedTicket: card.preparedTicket, endDate: chosenEndDate(card) }, portfolioId) };
      },
    }));
    if (custom && customReady) {
      const input = description.trim();
      jobs.push({ id: 'custom', title: 'Свой сценарий', input, retryable: true,
        run: async () => ({ report: await calculate({ description: input }, portfolioId) }) });
    }
    const scheduled = only ? jobs.filter(job => job.id === only && job.retryable) : jobs;
    if (!scheduled.length) return;
    setRunning(true);
    if (!only) {
      setStartingBatch(true);
      setBatchSize(scheduled.length);
      setMultiResults(scheduled.map(({ id, title, input, endDate }) => ({ id, title, input, endDate, retryable: false, state: 'queued' })));
    }
    if (scheduled.some(job => job.id === 'custom')) setRunError('');
    let focus: { rowId?: string } = { rowId: scheduled[0].id };
    try {
      async function execute(job: typeof scheduled[number], i: number) {
        const { id, title, input, endDate, retryable } = job;
        const update = (state: RunRow['state'], result: Partial<RunRow> = {}) => {
          const row = { id, title, input, endDate, state, retryable: false, ...result };
          setMultiResults(previous => previous.some(item => item.id === id)
            ? previous.map(item => item.id === id ? row : item) : [...previous, row]);
        };
        setProgress(`${i + 1} из ${scheduled.length}: ${title}`);
        update('planning');
        try { update('ready', await job.run()); }
        catch (error) {
          const failure = error as RequestFailure;
          const stale = id.startsWith('card:') && failure.code === 'recommendation_expired';
          if (stale) setExpired(previous => [...previous, id.slice(5)]);
          update(failure.retryable ? 'failed' : 'refused', { error: id === 'custom' ? customFailureText(failure) : failure.message, retryable: retryable && !!failure.retryable });
          if (id === 'custom' && showCustomError(failure)) focus = {};
        }
      }
      if (catalog.asyncRuns) await Promise.all(scheduled.map(execute));
      else for (const [i, job] of scheduled.entries()) await execute(job, i);
    } finally { setStartingBatch(false); setCompletionFocus(focus); setRunning(false); setProgress(''); }
  }

  async function run() {
    if (!catalog || !allowed || grouped) return;
    setRunning(true);
    setRunError('');
    setBatchError('');
    try {
      const result = await calculate(custom ? { description: description.trim() }
        : { scenarioId: candidate!.id, preparedTicket: candidate!.preparedTicket, endDate: chosenEndDate(candidate) }, catalog.portfolioSnapshotId);
      setReadError('');
      setReport(result);
    } catch (error) {
      const failure = error as RequestFailure;
      setRunRetryable(!!failure.retryable);
      if (custom) {
        if (showCustomError(failure)) setCompletionFocus({});
      } else {
        if (failure.code === 'recommendation_expired' && candidate) setExpired(previous => [...previous, candidate.id]);
        setRunError(failure.message);
      }
    } finally { setRunning(false); }
  }

  const blockLaunch = resultsList
    ? running || reading || loadingBlocksRun || !customReady || (!selectionChanged && multiResults.length > 0) || (!custom && checked.every(id => expired.includes(id)))
    : !allowed || (grouped ? !!batchError && !batchRetryable : !!runError && !runRetryable);
  const launchLabel = running ? 'Проверяем сценарии…' : invalidInput && custom ? 'Уточните описание' :
    !multiple && runError && !runRetryable ? 'Не рассчитано' : multiple ? 'Рассчитать выбранные' : grouped
    ? batchError && batchRetryable ? 'Повторить сравнение' : `Рассчитать ${variants.length} вариантов`
    : runError && runRetryable ? 'Повторить расчёт' : custom ? 'Рассчитать свой сценарий' : 'Рассчитать';

  return <Phone home={screen === 'home'}>
    <main ref={viewport} className={`phone-main ${screen === 'stress' ? 'stress-main' : `reference-${screen}`}${workbench ? ' event-workbench' : ''}`}>
      {screen !== 'stress' ? <ReferenceScreen screen={screen} go={go} back={back} account={account} setAccount={setAccount} period={period} setPeriod={setPeriod} group={group} setGroup={setGroup} stress={openStress} portfolio={portfolio} portfolioStatus={portfolioStatus} retryPortfolio={retryPortfolio} /> : pair ? <ShockComparison reports={pair} money={money} date={date} onBack={() => setPair(undefined)} /> : report ? <Result report={report} backToParameters={Boolean(parameterResults)} onBack={() => { if (!reading) { restoreFocus.current = true; setReport(undefined); setReadError(''); } }}>
        {!!report.passport?.comparisonKey && <section className="panel report-passport" aria-labelledby="compare-heading">
          <h2 id="compare-heading">Сравнить варианты шока</h2>
          {alternatives.length ? <><p className="muted">Выберите второй сохранённый расчёт на общих входах.</p>
            {alternatives.map(item => <button type="button" className="secondary" disabled={reading} key={item.runId} onClick={() => void reopen(item, report)}>{displayCopy(item.title)}</button>)}
          </> : <p className="muted">Рассчитайте другой допущенный вариант на том же снимке с теми же условиями сделки.</p>}
          {reading && <p role="status">Читаем отчёт…</p>}
          {readError && <p role="alert">{readError}</p>}
        </section>}
      </Result> : parameterResults ? <ParameterSummary batch={parameterResults} focusedRun={focusedParameterRun} onOpen={result => { setFocusedParameterRun(result.runId); setReport(result); }}
        onBack={() => { restoreFocus.current = true; setParameterResults(undefined); }} /> : <>
      <div className="app-toolbar stress-toolbar"><button type="button" disabled={running} aria-label="К аналитике" className="icon-button" onClick={back}><NavigationIcon /></button><span>Аналитика</span></div>
      <h1 tabIndex={-1} ref={heading}>Стресс-тест портфеля</h1>
      <div className="event-context">
        {catalog ? <><strong>{catalog.portfolioLabel}</strong><span>{catalog.demoTickers?.length === catalog.positionCount && catalog.positionCount <= 4
          ? catalog.demoTickers.join(' · ') : `Позиций: ${catalog.positionCount}`}</span></>
          : firstLoad && <><span className="event-placeholder" aria-hidden="true" /><span className="event-placeholder" aria-hidden="true" /></>}
      </div>
      {firstLoad && !catalog?.customScenarioSupported && <div className="app-card event-custom event-skeleton" aria-hidden="true">
        <span className="event-placeholder" /><div><span className="event-placeholder" /><span className="event-placeholder" /></div>
      </div>}
      {catalog?.customScenarioSupported && <section className="app-card event-custom">
        <button type="button" className="event-editor-toggle" aria-expanded={editorOpen} aria-controls="custom-editor"
          disabled={running || reading} onClick={toggleEditor}>
          <span><strong>Свой сценарий</strong><small>{hasRecommendation && includeDraft && hasDraft
            ? 'Включён в расчёт' : hasDraft && !editorOpen ? 'Есть черновик' : 'Опишите, что хотите проверить'}</small></span>
        </button>
        <div id="custom-editor" hidden={!editorOpen}>
          <label htmlFor="description">Описание сценария</label>
          <textarea ref={descriptionField} id="description" rows={3} maxLength={1000} value={description} disabled={running || reading}
            aria-invalid={invalidInput || undefined} aria-describedby={!running && custom && visibleRunError ? 'event-run-message' : undefined}
            placeholder="Например: акции МТС подешевеют на 7%" onChange={e => {
              const text = e.target.value;
              setDescription(text);
              if (!text.trim()) setIncludeDraft(false);
              setDraftIssue(undefined);
              if (!hasRecommendation || includeDraft) setRunError('');
            }} />
          {hasRecommendation && <button type="button" className="app-secondary event-include-draft"
            disabled={!hasDraft || running || reading} onClick={() => {
              setIncludeDraft(!includeDraft);
              setRunError('');
              setBatchError('');
            }}>
            {includeDraft ? 'Убрать свой из расчёта' : 'Включить свой сценарий'}
          </button>}
        </div>
      </section>}
      <section className="app-card event-picker" aria-labelledby="scenarios">
        <div className="event-list-heading">
          <h2 id="scenarios">Сценарии</h2>
          {(recommendations || firstLoad) && <button type="button" className="link event-refresh" aria-disabled={refreshDisabled}
            onClick={() => { if (!refreshDisabled) void load('new'); }}>
            <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M20 5v5h-5M4 19v-5h5M4.6 9a8 8 0 0 1 13.2-3L20 9M4 15l2.2 3a8 8 0 0 0 13.2-3" /></svg>
            Обновить
          </button>}
        </div>
        <p className="sr-only" role="status">{refreshing ? 'Ищем новые сценарии. Текущая подборка на экране.' :
          !loading && !catalogError && catalog ? `Сценариев в подборке: ${candidates.length}` : ''}</p>
        <div className="event-progress" data-active={loading} aria-hidden="true"><span /></div>
        {catalogNotice && <p className="event-empty muted" role="status">{catalogNotice}</p>}
        {catalogError && <div className="event-empty"><p role="alert">{catalogError}</p>
          {!catalog && <button type="button" className="link" disabled={running || reading} onClick={() => void load()}>Повторить загрузку</button>}</div>}
        {firstLoad ? <div className="event-list" aria-hidden="true">
          {[0, 1, 2, 3].map(i => <div className="event-skeleton" key={i}>
            <span className="event-placeholder" /><div><span className="event-placeholder" /><span className="event-placeholder" /></div>
          </div>)}
        </div> : <fieldset className="event-list" disabled={running || loading || reading}>
          <legend className="sr-only">Выбор сценария</legend>
          {(recommendations || expanded ? candidates : candidates.slice(0, 3)).map(item => {
            const stale = expired.includes(item.id);
            const status = stale ? 'Подборка устарела' : candidateStatus(item);
            return <div className="event-item" key={item.id}>
              <label className="event-choice">
                <input type={recommendations ? 'checkbox' : 'radio'} name={recommendations ? 'event' : 'scenario'}
                  aria-label={displayCopy(item.title)} checked={recommendations ? checked.includes(item.id) : !custom && selected === item.id}
                  disabled={!item.available || (stale && (!recommendations || !checked.includes(item.id)))} onChange={event => {
                    if (recommendations) {
                      const enabled = event.target.checked;
                      if (!enabled && checked.length === 1) setIncludeDraft(false);
                      setChecked(previous => enabled ? [...previous, item.id] : previous.filter(id => id !== item.id));
                    } else { setEditorOpen(false); setSelected(item.id); }
                    setRunError(''); setBatchError('');
                  }} />
                <span><strong>{displayCopy(item.title)}</strong>
                  {!item.pinned && !/^гипотеза рынка polymarket[.!?]?$/iu.test(item.reason.trim()) &&
                    <ScenarioTeaser title={displayCopy(item.title)} reason={displayCopy(item.reason)} />}
                  {status && <small className="event-availability">{status}</small>}
                </span>
              </label>
              <button type="button" className="event-details" aria-label={`Детали: ${displayCopy(item.title)}`} aria-haspopup="dialog"
                onClick={() => setInspect(item)}>Детали</button>
              {!stale && item.available && (recommendations ? checked.includes(item.id) : !custom && selected === item.id) &&
                <HorizonSlider item={item} value={chosenEndDate(item)} onChange={end => {
                  setEndDates(previous => ({ ...previous, [item.id]: end }));
                  setRunError('');
                  setBatchError('');
                }} />}
            </div>;
          })}
        </fieldset>}
        {!loading && !catalogError && catalog && !candidates.length && <p className="event-empty muted">В подборке пока нет сценариев.</p>}
        {catalog && !recommendations && !loading && candidates.length > 0 && !candidates.some(c => c.available) &&
          <button type="button" className="link" disabled={running || reading} onClick={() => void load()}>Проверить доступность</button>}
        {!recommendations && candidates.length > 3 && <button type="button" className="link" disabled={running} aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}>{expanded ? 'Свернуть' : 'Показать ещё'}</button>}
      </section>
      {catalog && (parameterCards.length > 0 || multiResults.length > 0) &&
        <section className="app-card event-run-details" aria-label="Условия и результаты расчёта">
          {parameterCards.map(card => <div key={card.id} className="parameter-picker">
            {multiple && <p><strong>{displayCopy(card.title)}</strong></p>}
            <p className="muted">Все эти значения будут рассчитаны и сопоставлены автоматически.</p>
            <ul className="parameter-values" aria-label="Значения параметра">
              {card.variants?.map(variant => <li key={variant.id}>{displayCopy(variant.variantLabel)}</li>)}
            </ul>
            {(card.variants?.length ?? 0) < 4 || card.variants?.some(variant => !variant.available)
              ? <p className="muted">Полный набор вариантов сейчас недоступен.</p> : null}
          </div>)}
          {candidate?.available && !candidate.planningRequired && catalog && !custom && <p className="muted">{candidate.instantaneous
            ? `Отметка на ${date(catalog.valuationDate)}. Моментальный стресс, дата сравнения ${date(candidate.endDate)}.`
            : `Расчёт до ${date(chosenEndDate(candidate) ?? candidate.endDate)}.`}</p>}
          {!!multiResults.length && <section className="scenario-result-panel" aria-label="Результаты выбранных сценариев">
            <h3>Последние результаты</h3>
            <div role="status" aria-atomic="true">
              <p className="sr-only">Рассчитано: {completedScenarios} · Без численной оценки: {processedScenarios - completedScenarios} · В работе: {batchSize - processedScenarios}</p>
              {!startingBatch && selectionChanged && <p className="muted">Результаты относятся к предыдущему выбору или описанию.</p>}
            </div>
            <ul className="scenario-results">
            {multiResults.map(result => <li key={result.id} tabIndex={-1}
              ref={row => { if (row) resultRows.current.set(result.id, row); else resultRows.current.delete(result.id); }}>
              <p className="scenario-result-row"><strong>{displayCopy(result.title)}</strong>
                {result.state !== 'ready' && <span className="muted">{{ queued: 'В очереди', planning: 'Считаем…', refused: 'Расчёт недоступен', failed: 'Временный сбой' }[result.state]}</span>}</p>
              {result.error ? <><PlanningExplanation message={result.error} />
                {result.retryable && matchesSelection(result) &&
                  <button type="button" className="secondary" disabled={running || reading || loading || (result.id === 'custom' && !customReady)}
                    onClick={() => void runSelected(result.id)}>Повторить только этот сценарий</button>}
              </> : result.state === 'ready' && <button type="button" className="secondary" disabled={reading}
                onClick={() => {
                  resultOrigin.current = result.id;
                  if (result.batch) { setFocusedParameterRun(undefined); setParameterResults(result.batch); }
                  else setReport(result.report);
                }}>Открыть отчёт</button>}
            </li>)}
          </ul></section>}
        </section>}
      {!!tracked.length && <section className="app-card event-saved" aria-label="Статусы запусков" aria-live="polite">
        <p><strong>Запуски</strong></p>
        <ul className="scenario-results">{tracked.map(item => <li key={item.key}>
          <p><strong>{displayCopy(item.title)}</strong> · {item.issue ? 'Не удалось получить состояние запуска' : statusLabel(item.status)}</p>
          {runProblem(item) && <PlanningExplanation message={item.issue ?? runFailure(item.status!, item.status!.state === 'failed').message} />}
          {(!runProblem(item) || item.status?.state === 'failed') &&
            <button type="button" className="secondary" onClick={() => {
              const next = runProblem(item) ? trackingEntry(item.selection, item.title) : item;
              void followRun(next).catch(() => { /* Job status remains visible. */ });
            }}>{runProblem(item) ? 'Запустить снова' : 'Проверить статус'}</button>}
          {(item.status?.state === 'blocked' || item.status?.state === 'failed') &&
            <button type="button" className="secondary" onClick={() => setTracked(saveTracked(item, true))}>Убрать из списка</button>}
        </li>)}</ul>
      </section>}
      {!!saved.length && <details className="app-card event-saved">
        <summary>Сохранённые расчёты · {saved.length}</summary>
        {saved.map(item => {
          const otherSnapshot = Boolean(catalog && item.portfolioSnapshotId && item.portfolioSnapshotId !== catalog.portfolioSnapshotId);
          return <button type="button" className="secondary" disabled={reading || running || otherSnapshot} key={item.runId}
            onClick={() => void reopen(item)}>{displayCopy(item.title)}{otherSnapshot && ' · другой снимок портфеля'}</button>;
        })}
        {reading && <p role="status">Открываем отчёт…</p>}
        {readError && <p role="alert">{readError}</p>}
      </details>}
    </>}</main>
    {workbench && <div className="event-dock">
      {!running && (visibleRunError || batchError) ? <p role="alert" id="event-run-message" className="event-run-message">
        {visibleRunError ? planningReason(visibleRunError) : batchError}
      </p> : <p role="status">{running ? (progress || 'Проверяем модель и данные') : loading ?
        (refreshing ? 'Обновляем подборку' : 'Подбираем сценарии') : !catalog || (catalogError && !candidates.length && !selectionCount) ? 'Подборка недоступна' :
        selectionLabel}</p>}
      <button type="button" className="primary" aria-disabled={blockLaunch} onClick={() => {
        if (blockLaunch) return;
        if (resultsList) void runSelected();
        else if (grouped) void runAll();
        else void run();
      }}>{launchLabel}</button>
    </div>}
    {workbench && inspect && <ScenarioPreview item={inspect} onClose={() => setInspect(undefined)} />}
  </Phone>;
}

createRoot(document.getElementById('root')!).render(<App />);
