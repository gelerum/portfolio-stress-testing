import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { NavigationIcon, Phone, ReferenceScreen, type DemoPortfolio, type Screen } from './phone';
import { DecisionResult, type Decision } from './decision';
import { comparable, remember, ReportPassport, savedEntries, ShockComparison, type SavedEntry, type SavedReport } from './saved-reports';
import './style.css';
import './reference.css';

type Variant = { id: string; variantLabel: string; available: boolean; sourceIds: string[]; assumptions: string[] };
type Candidate = { id: string; title: string; available: boolean; pendingApproval?: boolean; instantaneous?: boolean; planningRequired?: boolean; reason: string; endDate: string; kind?: 'portfolio' | 'global'; sourceIds?: string[]; assumptions?: string[]; vetted?: boolean; historyKeys?: string[]; variants?: Variant[];
  eventContext?: string; outcomes?: { title: string; channel: string }[] };
type Catalog = {
  portfolioSnapshotId: string; portfolioLabel: string; positionCount: number;
  valuationDate: string; customScenarioSupported: boolean; candidates: Candidate[]; mode?: 'recommendations';
  demoTickers?: string[]; recommendationsUnavailable?: boolean;
};
const scenarioCatalogKey = 'ts.scenario-catalog.v2';
function readScenarioCatalog(): Catalog | undefined {
  try {
    const saved = JSON.parse(sessionStorage.getItem(scenarioCatalogKey) ?? 'null');
    if (saved?.mode === 'recommendations' && typeof saved.portfolioSnapshotId === 'string'
      && Array.isArray(saved.candidates)) return saved;
  } catch { /* Storage unavailable or invalid. */ }
  return undefined;
}

type ScenarioHistory = { portfolio: string; hidden: string[] };
const scenarioHistoryKey = 'ts.scenario-history.v2';
function readScenarioHistory(): ScenarioHistory | undefined {
  try {
    const saved = JSON.parse(sessionStorage.getItem(scenarioHistoryKey) ?? 'null');
    if (typeof saved?.portfolio === 'string' && saved.portfolio.length <= 128 && Array.isArray(saved.hidden)
      && saved.hidden.length <= 128 && saved.hidden.every((key: unknown) => typeof key === 'string' && /^[0-9a-f]{24}$/.test(key))) return saved;
  } catch { /* Storage unavailable. */ }
  return undefined;
}
type Point = { date: string; baseRub: number; stressRub: number; deltaRub: number; deltaPct: number | null };
type Report = SavedReport & {
  title: string; startDate: string; endDate: string; series: Point[]; end: Point; worst: Point | null;
  contributionDate: string; positions: { ticker: string; deltaRub: number }[];
  coverage: { modeledPositions: number; totalPositions: number; comparisonDates: number };
  source: string; limitations: string[]; decision?: Decision;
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
  recommendation_plan_unavailable: 'Для этой рекомендации пока нет проверенного расчётного плана. Расчёт не запускался.',
  recommendation_expired: 'Эта подборка устарела. Обновите список сценариев и выберите рекомендацию заново.',
  module_review_failed: 'Модуль не прошёл независимую проверку. Расчёт не выполнен.',
  report_not_found: 'Сохранённый отчёт недоступен для текущего снимка портфеля.',
  report_unavailable: 'Не удалось прочитать отчёт. Попробуйте ещё раз.',
};

async function request<T>(path: string, body?: object, receipt?: string): Promise<T> {
  try {
    const response = await fetch(`/api/v1/${path}`, {
      signal: AbortSignal.timeout(610_000),
      ...(body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
      ...(receipt && { headers: { 'X-Report-Receipt': receipt } }),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw Object.assign(new Error(errors[payload.code] ?? 'Сервис не смог обработать запрос. Попробуйте ещё раз.'), { code: payload.code });
    }
    return await response.json();
  } catch (error) {
    if (error instanceof DOMException && error.name === 'TimeoutError') {
      throw new Error('Расчёт или загрузка заняли слишком много времени. Попробуйте ещё раз.');
    }
    if (error instanceof TypeError || error instanceof SyntaxError) {
      throw new Error('Нет связи с сервисом. Проверьте подключение и попробуйте ещё раз.');
    }
    throw error;
  }
}

function Chart({ series, partial }: { series: Point[]; partial: boolean }) {
  const left = 54, right = 322, top = 18, bottom = 133;
  const values = series.flatMap(p => [p.baseRub, p.stressRub]);
  const low = Math.min(...values), high = Math.max(...values);
  const padding = Math.max((high - low) * .15, 1);
  const min = low - padding, max = high + padding;
  const x = (i: number) => left + i * (right - left) / Math.max(1, series.length - 1);
  const y = (n: number) => bottom - (n - min) * (bottom - top) / (max - min);
  const line = (key: 'baseRub' | 'stressRub') => series.map((p, i) => `${x(i)},${y(p[key])}`).join(' ');
  const title = partial ? 'Стоимость моделируемых позиций' : 'Стоимость портфеля';
  if (series.length === 1) {
    const point = series[0];
    return <section className="panel chart" aria-labelledby="chart-heading">
      <h3 id="chart-heading">{title}</h3>
      <p className="muted">Дата сравнения: {date(point.date)}</p>
      <dl><dt>База</dt><dd>{money(point.baseRub)}</dd><dt>Стресс</dt><dd>{money(point.stressRub)}</dd></dl>
    </section>;
  }
  return <section className="panel chart" aria-labelledby="chart-heading">
    <h3 id="chart-heading">{title}</h3>
    <div className="legend"><span className="base-key">База</span><span className="stress-key">Стресс</span></div>
    <svg viewBox="0 0 334 150" role="img" aria-label="Траектории стоимости портфеля: база — сплошная линия, стресс — пунктир">
      {[min, (min + max) / 2, max].map(tick => <g key={tick}>
        <line x1={left} x2={right} y1={y(tick)} y2={y(tick)} className="grid-line" />
        <text x={left - 6} y={y(tick) + 3} textAnchor="end">{money(tick, false, 0)}</text>
      </g>)}
      <polyline points={line('baseRub')} className="base-line" />
      <polyline points={line('stressRub')} className="stress-line" />
    </svg>
    <div className="chart-dates"><span>{date(series[0].date)}</span><span>{date(series.at(-1)!.date)}</span></div>
  </section>;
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
  return <>
    <div className="app-toolbar stress-toolbar"><button type="button" className="icon-button" aria-label={backToParameters ? backLabel : 'К сценариям'} onClick={onBack}><NavigationIcon /></button><span>Стресс-тест</span></div>
    <h1 tabIndex={-1} ref={heading}>{report.decision ? 'Холд или ребаланс' : 'Результат стресс-теста'}</h1>
    <p className="intro">{report.title} · {date(report.startDate)} — {date(report.endDate)}</p>
    <p className="muted result-scope">Расчёт на демопортфеле, не на вашем счёте.</p>
    <p className="notice">Условный расчёт: не прогноз, не торговая рекомендация, не вероятность потерь и не VaR.</p>
    {report.coverage.modeledPositions < report.coverage.totalPositions && <p className="notice">
      Суммы и проценты рассчитаны только для {report.coverage.modeledPositions} из {report.coverage.totalPositions} позиций.
    </p>}
    {report.decision ? <>
      <DecisionResult decision={report.decision} money={money} date={date} />
      <section className="panel coverage">
        <h2>Покрытие и допущения</h2>
        <p className="muted">{report.source} · {report.coverage.comparisonDates} отметок</p>
        <ul>{[...report.decision.limitations, ...report.limitations].map((item, index) => <li key={index}>{item}</li>)}</ul>
      </section>
      <button type="button" className="secondary rerun" onClick={onBack}>{backLabel}</button>
    </> : <>
    <div className="results-grid">
      <section className="panel metrics" aria-label="Эффект и худшее отставание">
        <h3>Эффект к базе на {date(report.end.date)}</h3>
        <p className={`number ${tone(report.end.deltaRub)}`}>{money(report.end.deltaRub, true)} <small>{percent(report.end.deltaPct)}</small></p>
        <p className="muted result-explainer">{report.end.deltaRub === 0 ? 'На эту дату стоимость одинакова в моделях с событием и без него.' : `На эту дату модель с событием оценивает портфель на ${money(Math.abs(report.end.deltaRub))} ${report.end.deltaRub < 0 ? 'дешевле' : 'дороже'}, чем модель без события.`}</p>
        <dl className="pair"><div><dt>База</dt><dd>{money(report.end.baseRub)}</dd></div><div><dt>Стресс</dt><dd>{money(report.end.stressRub)}</dd></div></dl>
        <p className="muted rounding-note">Эффект рассчитан до округления сумм.</p>
        <h3>Худшее отставание</h3>
        {report.worst ? <p className="worst"><strong className="negative">{money(report.worst.deltaRub, true)}</strong> <span>{percent(report.worst.deltaPct)} · {date(report.worst.date)}</span></p> : <p className="muted">На горизонте стресс не отставал от базы.</p>}
      </section>
      <div className="result-actions"><button type="button" className="secondary rerun" onClick={onBack}>{backLabel}</button></div>
      <Chart series={report.series} partial={report.coverage.modeledPositions < report.coverage.totalPositions} />
    </div>
    <div className="results-grid lower">
      <section className="panel">
        <h2>Вклад позиций</h2>
        <p className="muted">Разница «стресс − база» на {date(report.contributionDate)}.</p>
        <table><thead><tr><th scope="col">Тикер</th><th scope="col">Вклад</th></tr></thead><tbody>
          {report.positions.map(p => <tr key={p.ticker}><th scope="row">{p.ticker}</th><td className={tone(p.deltaRub)}>{money(p.deltaRub, true)}</td></tr>)}
        </tbody></table>
      </section>
      <section className="panel coverage">
        <h2>Покрытие и допущения</h2>
        <p><strong>{report.coverage.modeledPositions} из {report.coverage.totalPositions}</strong> позиций · <strong>{report.coverage.comparisonDates}</strong> дат сравнения</p>
        <p className="muted">{report.source}</p>
        <ul>{report.limitations.map(item => <li key={item}>{item}</li>)}</ul>
      </section>
    </div>
    </>}
    {report.passport && <ReportPassport report={report} date={date} />}
    {children}
  </>;
}

type ParameterResults = { title: string; rows: { label: string; report: Report }[] };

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
    <p className="intro">{batch.title} · {date(batch.rows[0].report.endDate)}</p>
    <section className="panel parameter-results" aria-label="Эффект при разных параметрах">
      <p className="muted">Справа — изменение стоимости учебного портфеля относительно расчёта без шока. Каждый вариант рассчитан отдельно на общем рыночном снимке. Не прогноз.</p>
      <table><thead><tr><th scope="col">{batch.title}</th><th scope="col">Портфель, ₽</th><th scope="col">Портфель, %</th></tr></thead>
        <tbody>{batch.rows.map(({ label, report }) => <tr key={report.runId}>
          <th scope="row">{label}<button type="button" className="link parameter-report-link" id={`parameter-report-${report.runId}`}
            aria-label={`Открыть отчёт: ${label}`} onClick={() => onOpen(report)}>Отчёт ›</button></th>
          <td className={tone(report.end.deltaRub)}>{money(report.end.deltaRub, true)}</td>
          <td className={tone(report.end.deltaRub)}>{percent(report.end.deltaPct)}</td>
        </tr>)}</tbody>
      </table>
    </section>
  </>;
}

function App() {
  const [stack, setStack] = useState<Screen[]>(['home']);
  const screen = stack.at(-1)!;
  const [account, setAccount] = useState('Все счета');
  const [period, setPeriod] = useState('Месяц');
  const [group, setGroup] = useState('Активы');
  const viewport = useRef<HTMLElement>(null);
  const go = (next: Screen) => setStack(prev => [...prev, next]);
  const back = () => setStack(prev => prev.length > 1 ? prev.slice(0, -1) : prev);
  const [catalog, setCatalog] = useState<Catalog | undefined>(readScenarioCatalog);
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
  const [catalogError, setCatalogError] = useState('');
  const [runError, setRunError] = useState('');
  const [expired, setExpired] = useState<string[]>([]);
  const [retryCatalogMode, setRetryCatalogMode] = useState<'initial' | 'new' | 'restore'>('initial');
  const [batchError, setBatchError] = useState('');
  const [invalidInput, setInvalidInput] = useState(false);
  const [selected, setSelected] = useState('');
  const [checked, setChecked] = useState<string[]>([]);
  const [multiResults, setMultiResults] = useState<{ id: string; title: string; input?: string; report?: Report; batch?: ParameterResults; error?: string; retryable: boolean }[]>([]);
  const [batchSize, setBatchSize] = useState(0);
  const [startingBatch, setStartingBatch] = useState(false);
  const resultRows = useRef(new Map<string, HTMLLIElement>());
  const [completionFocus, setCompletionFocus] = useState<{ rowId?: string }>();
  const resultOrigin = useRef<string | undefined>(undefined);
  const [custom, setCustom] = useState(false);
  const [description, setDescription] = useState('');
  const descriptionField = useRef<HTMLTextAreaElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [running, setRunning] = useState(false);
  const [report, setReport] = useState<Report>();
  const [parameterResults, setParameterResults] = useState<ParameterResults>();
  const [focusedParameterRun, setFocusedParameterRun] = useState<string>();
  const [progress, setProgress] = useState('');
  const [saved, setSaved] = useState(savedEntries);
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
  const scenarioHistory = useRef(readScenarioHistory());
  const hidden = [...new Set([...(scenarioHistory.current?.portfolio === catalog?.portfolioSnapshotId
    ? scenarioHistory.current?.hidden ?? [] : []), ...(catalog?.candidates.flatMap(card => card.historyKeys ?? []) ?? [])])];

  async function load(mode: 'initial' | 'new' | 'restore' = 'initial') {
    setCatalogError('');
    setRetryCatalogMode(mode);
    setLoading(true);
    try {
      const queryHistory = mode === 'restore' ? undefined
        : mode === 'new' && catalog ? { portfolio: catalog.portfolioSnapshotId, hidden } : scenarioHistory.current;
      const params = new URLSearchParams();
      if (queryHistory?.hidden.length) {
        params.set('forPortfolio', queryHistory.portfolio);
        for (const key of queryHistory.hidden) params.append('exclude', key);
      }
      const next = await request<Catalog>(params.size ? `scenarios?${params}` : 'scenarios');
      if (next.recommendationsUnavailable) {
        if (!catalog) setCatalog(next);
        throw new Error('Не удалось получить рекомендации. Попробуйте загрузить подборку ещё раз.');
      }
      const nextHistory = mode === 'restore' ? scenarioHistory.current : queryHistory;
      scenarioHistory.current = nextHistory?.portfolio === next.portfolioSnapshotId ? nextHistory : undefined;
      try {
        if (scenarioHistory.current) sessionStorage.setItem(scenarioHistoryKey, JSON.stringify(scenarioHistory.current));
        else sessionStorage.removeItem(scenarioHistoryKey);
        if (next.mode === 'recommendations') sessionStorage.setItem(scenarioCatalogKey, JSON.stringify(next));
        else sessionStorage.removeItem(scenarioCatalogKey);
      } catch { /* Storage unavailable. */ }
      setRunError('');
      setBatchError('');
      setExpired([]);
      if (mode !== 'initial') {
        setSelected('');
        setChecked([]);
        setMultiResults([]);
      }
      setExpanded(false);
      setCatalog(next);
      setSelected(previous => next.candidates.some(c => c.id === previous && c.available)
        ? previous : next.mode === 'recommendations' ? '' : next.candidates.find(c => c.available)?.id ?? '');
    } catch (error) {
      setCatalogError((error as Error).message);
    } finally { setLoading(false); }
  }
  useEffect(() => { viewport.current?.scrollTo(0, 0); }, [screen]);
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
    chooseMode(false);
    resultOrigin.current = undefined;
    setReport(undefined);
    setParameterResults(undefined);
    go('stress');
    if (!catalog) void load();
  }

  const candidate = catalog?.candidates.find(c => c.id === (catalog.mode === 'recommendations' ? checked.at(-1) : selected));
  const variants = candidate?.variants?.filter(item => item.available) ?? [];
  const multiple = checked.length + Number(custom) > 1;
  const grouped = !multiple && !custom && Boolean(candidate?.variants);
  const candidates = [...(catalog?.candidates ?? [])].sort((a, b) => Number(b.available) - Number(a.available));
  const recommendations = catalog?.mode === 'recommendations';
  const parameterCards = multiple ? candidates.filter(card => checked.includes(card.id) && card.variants)
    : grouped && candidate ? [candidate] : [];
  const customReady = !custom || Boolean(description.trim() && !invalidInput);
  const completedScenarios = multiResults.filter(row => row.report || row.batch).length;
  const selectionChanged = multiResults.length !== checked.length + Number(custom) || multiResults.some(row =>
    row.id === 'custom' ? !custom || row.input !== description.trim() : !checked.includes(row.id.slice(5)));
  const allowed = Boolean(catalog && !loading && !running && !reading && (custom
    ? catalog.customScenarioSupported && description.trim() && !invalidInput
    : candidate?.available && !expired.includes(candidate.id) && (!grouped || (variants.length >= 4 && variants.length === candidate.variants?.length))));

  useEffect(() => {
    if (!completionFocus || running) return;
    if (completionFocus.rowId) resultRows.current.get(completionFocus.rowId)?.querySelector('button')?.focus();
    else descriptionField.current?.focus();
    setCompletionFocus(undefined);
  }, [completionFocus, running]);

  function chooseMode(next: boolean) {
    setCustom(next);
    setSelected('');
    setInvalidInput(false);
    setRunError('');
    setBatchError('');
  }

  async function calculate(selection: { description: string } | { scenarioId: string }, portfolioSnapshotId: string) {
    const { reportReceipt, ...result } = await request<Report & { reportReceipt?: string }>('runs', {
      portfolioSnapshotId, ...selection,
    });
    if (reportReceipt) setSaved(remember(result, reportReceipt));
    return result;
  }

  async function calculateVariants(card: Candidate, portfolioId: string): Promise<ParameterResults> {
    const variants = card.variants?.filter(item => item.available) ?? [];
    if (variants.length < 4 || variants.length !== card.variants?.length) throw new Error('Полный набор вариантов недоступен.');
    const rows: ParameterResults['rows'] = [];
    let failedLabel = '';
    let completed = 0;
    try {
      const concurrency = 2; // The deployed Simulation Service accepts at most two concurrent RPCs.
      for (let i = 0; i < variants.length; i += concurrency) {
        const wave = variants.slice(i, i + concurrency);
        setProgress(`Готово: ${completed} из ${variants.length}. Считаем следующие ${wave.length}…`);
        const results = await Promise.allSettled(wave.map(variant => calculate({ scenarioId: variant.id }, portfolioId)));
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
      throw new Error(`Не удалось завершить сравнение: вариант ${failedLabel}. ${(error as Error).message}${completed ? ' Готовые отчёты доступны в сохранённых расчётах.' : ''}`);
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
    } catch (error) { setBatchError((error as Error).message); }
    finally { setRunning(false); setProgress(''); }
  }

  function showCustomError(failure: Error & { code?: string }) {
    const needsEdit = ['custom_needs_parameters', 'custom_shock_out_of_range', 'custom_model_unavailable'].includes(failure.code ?? '');
    setInvalidInput(needsEdit);
    setRunError(failure.message);
    return needsEdit;
  }

  async function runSelected(only?: string) {
    if (!catalog || running || loading || reading || (!only && (!multiple || !customReady))) return;
    const portfolioId = catalog.portfolioSnapshotId;
    const selectedCards = candidates.filter(card => checked.includes(card.id) && !expired.includes(card.id));
    const jobs: { id: string; title: string; input?: string; retryable: boolean;
      run: () => Promise<{ batch?: ParameterResults; report?: Report }> }[] = selectedCards.map(card => ({
      id: `card:${card.id}`, title: card.title,
      retryable: card.available && (!card.variants || (card.variants.length >= 4 && card.variants.every(variant => variant.available))),
      run: async () => {
        if (!card.available) throw new Error(card.vetted ? 'Для этого сценария недоступны данные.' : 'Для этой гипотезы пока нет подключённой модели.');
        return card.variants ? { batch: await calculateVariants(card, portfolioId) }
          : { report: await calculate({ scenarioId: card.id }, portfolioId) };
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
      setMultiResults([]);
    }
    if (scheduled.some(job => job.id === 'custom')) setRunError('');
    let focus: { rowId?: string } | undefined = only ? { rowId: only } : undefined;
    try {
      for (const [i, job] of scheduled.entries()) {
        const { id, title, input, retryable } = job;
        const update = (result: { report?: Report; batch?: ParameterResults; error?: string; retryable?: boolean }) => {
          const row = { id, title, input, retryable, ...result };
          setMultiResults(previous => previous.some(item => item.id === id)
            ? previous.map(item => item.id === id ? row : item) : [...previous, row]);
        };
        setProgress(`${i + 1} из ${scheduled.length}: ${title}`);
        try { update(await job.run()); }
        catch (error) {
          const failure = error as Error & { code?: string };
          const stale = id.startsWith('card:') && failure.code === 'recommendation_expired';
          if (stale) setExpired(previous => [...previous, id.slice(5)]);
          update({ error: failure.message, retryable: retryable && !stale });
          if (id === 'custom' && showCustomError(failure)) focus = {};
        }
      }
    } finally { setStartingBatch(false); setCompletionFocus(focus); setRunning(false); setProgress(''); }
  }

  async function run() {
    if (!catalog || !allowed || grouped) return;
    setRunning(true);
    setRunError('');
    setBatchError('');
    try {
      const result = await calculate(custom ? { description: description.trim() }
        : { scenarioId: candidate!.id }, catalog.portfolioSnapshotId);
      setReadError('');
      setReport(result);
    } catch (error) {
      const failure = error as Error & { code?: string };
      if (custom) {
        if (showCustomError(failure)) setCompletionFocus({});
      } else {
        if (failure.code === 'recommendation_expired' && candidate) setExpired(previous => [...previous, candidate.id]);
        setRunError(failure.message);
      }
    } finally { setRunning(false); }
  }

  return <Phone home={screen === 'home'}>
    <main ref={viewport} className={`phone-main ${screen === 'stress' ? 'stress-main' : `reference-${screen}`}`}>
      {screen !== 'stress' ? <ReferenceScreen screen={screen} go={go} back={back} account={account} setAccount={setAccount} period={period} setPeriod={setPeriod} group={group} setGroup={setGroup} stress={openStress} portfolio={portfolio} portfolioStatus={portfolioStatus} retryPortfolio={retryPortfolio} /> : pair ? <ShockComparison reports={pair} money={money} date={date} onBack={() => setPair(undefined)} /> : report ? <Result report={report} backToParameters={Boolean(parameterResults)} onBack={() => { if (!reading) { restoreFocus.current = true; setReport(undefined); setReadError(''); } }}>
        {!!report.passport?.comparisonKey && <section className="panel report-passport" aria-labelledby="compare-heading">
          <h2 id="compare-heading">Сравнить варианты шока</h2>
          {alternatives.length ? <><p className="muted">Выберите второй сохранённый расчёт на общих входах.</p>
            {alternatives.map(item => <button type="button" className="secondary" disabled={reading} key={item.runId} onClick={() => void reopen(item, report)}>{item.title}</button>)}
          </> : <p className="muted">Рассчитайте другой допущенный вариант на том же снимке с теми же условиями сделки.</p>}
          {reading && <p role="status">Читаем отчёт…</p>}
          {readError && <p role="alert">{readError}</p>}
        </section>}
      </Result> : parameterResults ? <ParameterSummary batch={parameterResults} focusedRun={focusedParameterRun} onOpen={result => { setFocusedParameterRun(result.runId); setReport(result); }}
        onBack={() => { restoreFocus.current = true; setParameterResults(undefined); }} /> : <>
      <div className="app-toolbar stress-toolbar"><button type="button" disabled={running} aria-label="К аналитике" className="icon-button" onClick={back}><NavigationIcon /></button><span>Аналитика</span></div>
      <h1 tabIndex={-1} ref={heading}>Стресс-тест портфеля</h1>
      {catalog && <p className="intro">{catalog.customScenarioSupported ? 'Выберите один или несколько сценариев. Можно добавить свой.' : recommendations ? 'Выберите гипотезу, для которой настроен расчёт. Остальные доступны для просмотра.' : 'Проверьте, как событие изменит стоимость портфеля относительно базы.'}</p>}
      {catalog && <p className="context"><strong>{catalog.portfolioLabel}</strong><span>{catalog.demoTickers?.length === catalog.positionCount && catalog.positionCount <= 4
        ? catalog.demoTickers.join(' · ') : `Позиций: ${catalog.positionCount}`} · Оценка на {date(catalog.valuationDate)}</span></p>}
      {!!saved.length && <section className="panel report-passport" aria-labelledby="saved-heading">
        <h2 id="saved-heading">Сохранённые расчёты</h2><p className="muted">В этой вкладке. Открываются без нового расчёта.</p>
        {saved.map(item => <button type="button" className="secondary" disabled={reading || running} key={item.runId} onClick={() => void reopen(item)}>{item.title} · {item.runId.slice(0, 8)}</button>)}
        {reading && <p role="status">Читаем отчёт…</p>}
        {readError && <p role="alert">{readError}</p>}
      </section>}
      <div className="selection-grid">
        <section className="panel candidates" aria-labelledby="scenarios">
          <h2 id="scenarios">Сценарии для проверки</h2>
          {catalog && <p className="muted">{recommendations ? 'Не подтверждённые события и не торговые рекомендации.' : 'Демонстрационная подборка, не персональные рекомендации.'}</p>}
          {loading && <div className="catalog-loading" role="status">
            <strong>{catalog ? 'Обновляем сценарии…' : 'Загружаем сценарии…'}</strong>
            <div className="catalog-progress" aria-hidden="true"><span /></div>
            <p className="muted">Подбираем сценарии для вашего портфеля.</p>
          </div>}
          <fieldset disabled={running || loading || reading} aria-busy={loading}>
            <legend className="sr-only">Выбор сценария</legend>
            {catalogError && <div><p role="alert">{catalogError}</p><button className="secondary" onClick={() => void load(retryCatalogMode)}>Повторить загрузку</button></div>}
            {catalog && !catalog.recommendationsUnavailable && !loading && !candidates.length && <p role="status">{recommendations && scenarioHistory.current?.hidden.length
              ? 'Новых сценариев пока нет. Уже показанные не повторяются.' : 'Нет доступных сценариев.'}</p>}
            {recommendations && !loading && candidates.length > 0 && candidates.length < 4 && <p className="muted" role="status">Это все новые сценарии, которые сейчас доступны.</p>}
            {recommendations ? candidates.map(item => {
              const content = <span><strong>{item.title}</strong>
                <small>{item.kind === 'global' ? 'Глобальная гипотеза · Polymarket' : item.reason}</small>
                {!item.available && <small className="view-only">{item.vetted ? 'Архив расчёта недоступен' : 'Модель расчёта не подключена'}</small>}
              </span>;
              return <div className="scenario-option" key={item.id}>
                <label className="scenario">
                  <input type="checkbox" name="scenario" checked={checked.includes(item.id)} onChange={event => {
                    const enabled = event.target.checked;
                    setChecked(previous => enabled ? [...previous, item.id] : previous.filter(id => id !== item.id));
                    setRunError(''); setBatchError('');
                  }} />{content}
                </label>
                {checked.includes(item.id) && item.variants && <button className="link scenario-jump" type="button"
                  onClick={() => document.getElementById('launch')?.focus()}>К условиям расчёта ↓</button>}
                {!!item.outcomes?.length && <details className="scenario-details">
                  <summary>Возможные исходы ({item.outcomes.length})</summary>
                  <p><strong>Контекст по публикациям:</strong> {item.eventContext}</p>
                  <p>Это гипотезы, не прогноз. Численный расчёт этих исходов пока не настроен.</p>
                  <ul>{item.outcomes.map(outcome => <li key={outcome.title}><strong>{outcome.title}.</strong> {outcome.channel}</li>)}</ul>
                </details>}
                {!!(item.vetted || item.available || item.assumptions?.length || item.sourceIds?.length) && <details className="scenario-details">
                  <summary>Допущения и источники</summary>
                  {item.vetted && <p>Сохранённая гипотеза</p>}
                  {item.planningRequired ? <p>При запуске проверим, есть ли расчётный план для этой рекомендации.</p>
                    : item.available && <p>Расчёт до {date(item.endDate)}</p>}
                  {item.variants && <p>Допущенные параметры: {item.variants.filter(v => v.available).map(v => v.variantLabel).join(', ') || 'нет доступных'}</p>}
                  {item.assumptions?.map((assumption, index) => <p key={index}>Допущение: {assumption}</p>)}
                  {!!item.sourceIds?.length && <p>Идентификаторы источников: {item.sourceIds.join(', ')}</p>}
                </details>}
              </div>;
            }) : (expanded ? candidates : candidates.slice(0, 3)).map(item => <label className="scenario" key={item.id}>
              <input type="radio" name="scenario" checked={!custom && selected === item.id} disabled={!item.available} onChange={() => {
                setCustom(false); setSelected(item.id); setRunError('');
              }} />
              <span><strong>{item.title}</strong><small>Допущение: {item.reason}</small><small>{item.available ? `До ${date(item.endDate)}` : item.pendingApproval ? 'Ожидает допуска' : 'Нет данных для расчёта'}</small></span>
            </label>)}
            {catalog && !recommendations && !loading && candidates.length > 0 && !candidates.some(c => c.available) &&
              <button type="button" className="secondary" onClick={() => void load()}>{candidates.some(c => c.pendingApproval) ? 'Проверить доступность' : 'Проверить данные снова'}</button>}
            {catalog?.customScenarioSupported && <label className="scenario custom-option">
              <input type={recommendations ? 'checkbox' : 'radio'} name="scenario" checked={custom} onChange={event => chooseMode(event.target.checked)} />
              <span><strong>Свой сценарий</strong><small>Опишите свою гипотезу</small></span>
            </label>}
          </fieldset>
          {recommendations && <button type="button" className="secondary refresh-scenarios"
            disabled={running || reading || loading || hidden.length > 128}
            onClick={() => void load('new')}>Обновить сценарии</button>}
          {expired.length > 0 && <button type="button" className="secondary" disabled={running || reading || loading}
            onClick={() => void load('restore')}>Загрузить подборку заново</button>}
          {custom && catalog?.customScenarioSupported && <div id="custom-editor">
            <label htmlFor="description">Описание сценария</label>
            <textarea ref={descriptionField} id="description" rows={3} maxLength={1000} value={description} disabled={running || reading} aria-invalid={invalidInput || undefined} aria-describedby={runError ? 'custom-note custom-error' : 'custom-note'} placeholder="Например: что будет с портфелем, если ЦБ поднимет ставку?" onChange={e => { setDescription(e.target.value); setInvalidInput(false); setRunError(''); }} />
            {runError && <p className="notice error" role="alert" id="custom-error">{runError}</p>}
            <p className="muted" id="custom-note">Укажите событие и важные допущения. Расчёт начнётся только при наличии подходящей модели и данных.</p>
          </div>}
          {catalog && !custom && !recommendations && candidates.length > 3 && <button className="link more" disabled={running} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Свернуть' : 'Показать ещё'}</button>}
        </section>
        {catalog && <section className="panel launch" aria-labelledby="launch">
          <h2 id="launch" tabIndex={-1}>Условия расчёта</h2>
          <p className="selected">{multiple ? `Выбрано сценариев: ${checked.length + Number(custom)}` : custom ? 'Свой сценарий' : candidate?.title ?? 'Сценарий не выбран'}</p>
          {parameterCards.map(card => <div key={card.id} className="parameter-picker">
            {multiple && <p><strong>{card.title}</strong></p>}
            <p className="muted">Все эти значения будут рассчитаны и сопоставлены автоматически.</p>
            <ul className="parameter-values" aria-label="Значения параметра">
              {card.variants?.map(variant => <li key={variant.id}>{variant.variantLabel}</li>)}
            </ul>
            {(card.variants?.length ?? 0) < 4 || card.variants?.some(variant => !variant.available)
              ? <p className="muted">Полный набор вариантов сейчас недоступен.</p> : null}
            <details className="decision-details">
              <summary>Допущения и источники вариантов</summary>
              {card.variants?.map(variant => <div key={variant.id}><p><strong>{variant.variantLabel}</strong></p>
                {variant.assumptions.map(item => <p key={item}>{item}</p>)}
                {!!variant.sourceIds.length && <p>Источники: {variant.sourceIds.join(', ')}</p>}
              </div>)}
            </details>
          </div>)}
          {candidate?.available && !candidate.planningRequired && catalog && !custom && <p className="muted">{candidate.instantaneous
            ? `Отметка на ${date(catalog.valuationDate)}. Моментальный стресс, дата сравнения ${date(candidate.endDate)}.`
            : `Горизонт: ${date(catalog.valuationDate)} — ${date(candidate.endDate)}.`}</p>}
          {!custom && runError && <p className="notice error" role="alert">{runError}</p>}
          {multiple ? <button type="button" className="primary" disabled={running || reading || loading || !customReady || (!custom && checked.every(id => expired.includes(id)))} onClick={() => void runSelected()}>
            Рассчитать выбранные сценарии
          </button> : !custom && candidate && !candidate.available ? <p className="muted launch-note" role="status">
            {candidate.vetted ? 'Для этого сценария недоступны данные.' : 'Сценарий выбран. Расчёт пока недоступен: для этой гипотезы нет подключённой модели.'}
          </p> : grouped ? <>
            {batchError && <p className="notice error" role="alert">{batchError}</p>}
            <button type="button" className="primary" disabled={!allowed} onClick={() => void runAll()}>
              {running ? 'Рассчитываем варианты…' : batchError ? 'Повторить расчёт всех вариантов' : `Рассчитать все варианты (${candidate?.variants?.length})`}
            </button>
          </> : candidate && !custom && expired.includes(candidate.id) ? null : <button type="button" className="primary" disabled={!allowed} onClick={run}>{running ? 'Проверяем сценарий…' : runError && !invalidInput ? 'Повторить расчёт' : custom ? 'Проверить и рассчитать' : 'Рассчитать'}</button>}
          {!!multiResults.length && <section className="scenario-result-panel" aria-label="Результаты выбранных сценариев">
            <h3>Последние результаты</h3>
            <div role="status" aria-atomic="true">
              <p className="scenario-result-summary">Готово: {completedScenarios} из {batchSize}</p>
              {!startingBatch && selectionChanged && <p className="muted">Результаты относятся к предыдущему выбору или описанию.</p>}
            </div>
            <ul className="scenario-results">
            {multiResults.map(result => <li key={result.id}
              ref={row => { if (row) resultRows.current.set(result.id, row); else resultRows.current.delete(result.id); }}>
              <p className="scenario-result-row"><strong>{result.title}</strong>
                <span className="muted">{result.error ? 'Не рассчитано' : 'Готово'}</span></p>
              {result.input && <p className="muted">Отправленное описание: {result.input}</p>}
              {result.error ? <><p>{result.error}</p>
                {result.retryable && (result.id === 'custom' ? custom : checked.includes(result.id.slice(5))) &&
                  <button type="button" className="secondary" disabled={running || reading || loading || (result.id === 'custom' && !customReady)}
                    onClick={() => void runSelected(result.id)}>Повторить только этот сценарий</button>}
              </> : <button type="button" className="secondary" disabled={running || reading}
                onClick={() => {
                  resultOrigin.current = result.id;
                  if (result.batch) { setFocusedParameterRun(undefined); setParameterResults(result.batch); }
                  else setReport(result.report);
                }}>Открыть результат</button>}
            </li>)}
          </ul></section>}
          {running && <p className="muted launch-note" role="status">{progress || 'Считаем базовую и стрессовую траектории.'}</p>}
          <p className="muted launch-note">База — модель без выбранного события. Стресс — та же модель с событием. Расчёт не является прогнозом или торговой рекомендацией.</p>
        </section>}
      </div>
    </>}</main>
  </Phone>;
}

createRoot(document.getElementById('root')!).render(<App />);
