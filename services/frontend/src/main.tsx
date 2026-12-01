import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { Phone, ReferenceScreen, type Screen } from './phone';
import './style.css';

type Candidate = { id: string; title: string; available: boolean; reason: string; endDate: string; kind?: 'portfolio' | 'global' };
type Catalog = {
  portfolioSnapshotId: string; portfolioLabel: string; positionCount: number;
  valuationDate: string; customScenarioSupported: boolean; candidates: Candidate[]; mode?: 'recommendations';
};
type Point = { date: string; baseRub: number; stressRub: number; deltaRub: number; deltaPct: number | null };
type Report = {
  title: string; startDate: string; endDate: string; series: Point[]; end: Point; worst: Point | null;
  contributionDate: string; positions: { ticker: string; deltaRub: number }[];
  coverage: { modeledPositions: number; totalPositions: number; comparisonDates: number };
  source: string; limitations: string[];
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
  scenario_catalog_unavailable: 'Не удалось загрузить список сценариев. Попробуйте ещё раз.',
};

async function request<T>(path: string, body?: object): Promise<T> {
  try {
    const response = await fetch(`/api/v1/${path}`, {
      signal: AbortSignal.timeout(body ? 30_000 : 610_000),
      ...(body && { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(errors[payload.code] ?? 'Сервис не смог обработать запрос. Попробуйте ещё раз.');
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

function Chart({ series }: { series: Point[] }) {
  const left = 54, right = 322, top = 18, bottom = 133;
  const values = series.flatMap(p => [p.baseRub, p.stressRub]);
  const low = Math.min(...values), high = Math.max(...values);
  const padding = Math.max((high - low) * .15, 1);
  const min = low - padding, max = high + padding;
  const x = (i: number) => left + i * (right - left) / Math.max(1, series.length - 1);
  const y = (n: number) => bottom - (n - min) * (bottom - top) / (max - min);
  const line = (key: 'baseRub' | 'stressRub') => series.map((p, i) => `${x(i)},${y(p[key])}`).join(' ');
  return <section className="panel chart" aria-labelledby="chart-heading">
    <h3 id="chart-heading">Стоимость портфеля</h3>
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

function Result({ report, onBack }: { report: Report; onBack: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.closest('main')?.scrollTo(0, 0);
    heading.current?.focus({ preventScroll: true });
  }, [report]);
  return <>
    <div className="app-toolbar stress-toolbar"><button type="button" className="icon-button" aria-label="К сценариям" onClick={onBack}>‹</button><span>Стресс-тест</span></div>
    <h1 tabIndex={-1} ref={heading}>Результат стресс-теста</h1>
    <p className="intro">{report.title} · {date(report.startDate)} — {date(report.endDate)}</p>
    <p className="muted result-scope">Расчёт на демопортфеле, не на вашем счёте.</p>
    <p className="notice">Условный расчёт: не прогноз, не торговая рекомендация, не вероятность потерь и не VaR.</p>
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
      <div className="result-actions"><button type="button" className="secondary rerun" onClick={onBack}>К выбору сценария</button></div>
      <Chart series={report.series} />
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
  const [catalog, setCatalog] = useState<Catalog>();
  const [loading, setLoading] = useState(true);
  const [catalogError, setCatalogError] = useState('');
  const [runError, setRunError] = useState('');
  const [selected, setSelected] = useState('');
  const [custom, setCustom] = useState(false);
  const [description, setDescription] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [running, setRunning] = useState(false);
  const [report, setReport] = useState<Report>();
  const heading = useRef<HTMLHeadingElement>(null);
  const restoreFocus = useRef(false);

  async function load() {
    setCatalogError('');
    setRunError('');
    setLoading(true);
    try {
      const next = await request<Catalog>('scenarios');
      setCatalog(next);
      setSelected(previous => next.candidates.some(c => c.id === previous && c.available)
        ? previous : next.candidates.find(c => c.available)?.id ?? '');
    } catch (error) {
      setCatalog(undefined);
      setCatalogError((error as Error).message);
    } finally { setLoading(false); }
  }
  useEffect(() => { viewport.current?.scrollTo(0, 0); }, [screen]);
  useEffect(() => {
    if (!report && restoreFocus.current) {
      restoreFocus.current = false;
      viewport.current?.scrollTo(0, 0);
      heading.current?.focus({ preventScroll: true });
    }
  }, [report]);

  function openStress() {
    setReport(undefined);
    go('stress');
    void load();
  }

  const candidate = catalog?.candidates.find(c => c.id === selected);
  const candidates = [...(catalog?.candidates ?? [])].sort((a, b) => Number(b.available) - Number(a.available));
  const recommendations = catalog?.mode === 'recommendations';
  const allowed = Boolean(catalog && !recommendations && !loading && !running && (custom
    ? catalog.customScenarioSupported && description.trim() : candidate?.available));

  async function run() {
    if (!catalog || !allowed) return;
    setRunning(true);
    setRunError('');
    try {
      setReport(await request<Report>('runs', {
        portfolioSnapshotId: catalog.portfolioSnapshotId,
        ...(custom ? { description: description.trim() } : { scenarioId: selected }),
      }));
    } catch (error) { setRunError((error as Error).message); }
    finally { setRunning(false); }
  }

  return <Phone home={screen === 'home'}>
    <main ref={viewport} className={`phone-main${screen === 'stress' ? ' stress-main' : ''}`}>
      {screen !== 'stress' ? <ReferenceScreen screen={screen} go={go} back={back} account={account} setAccount={setAccount} period={period} setPeriod={setPeriod} group={group} setGroup={setGroup} stress={openStress} /> : report ? <Result report={report} onBack={() => { restoreFocus.current = true; setReport(undefined); }} /> : <>
      <div className="app-toolbar stress-toolbar"><button type="button" disabled={running} aria-label="К аналитике" className="icon-button" onClick={back}>‹</button><span>Аналитика</span></div>
      <h1 tabIndex={-1} ref={heading}>Стресс-тест портфеля</h1>
      {catalog && <p className="intro">{recommendations ? 'Гипотезы для будущих стресс-тестов. Расчёт для этой подборки пока не подключён.' : 'Проверьте, как событие изменит стоимость портфеля относительно базы.'}</p>}
      {catalog && <p className="context"><strong>{catalog.portfolioLabel}</strong><span>{catalog.positionCount} позиций · Оценка на {date(catalog.valuationDate)}</span></p>}
      <div className="selection-grid">
        <section className="panel candidates" aria-labelledby="scenarios" aria-busy={loading}>
          <h2 id="scenarios">{recommendations ? 'Гипотезы для проверки' : 'Сценарии для проверки'}</h2>
          {catalog && <p className="muted">{recommendations ? 'Не подтверждённые события и не торговые рекомендации.' : 'Демонстрационная подборка, не персональные рекомендации.'}</p>}
          <fieldset disabled={running || loading}>
            <legend className="sr-only">Выбор готового сценария</legend>
            {loading && <p role="status">Загружаем сценарии…</p>}
            {catalogError && <div><p role="alert">{catalogError}</p><button className="secondary" onClick={load}>Повторить загрузку</button></div>}
            {catalog && !loading && !candidates.length && <p>{recommendations ? 'Подходящих гипотез пока нет.' : 'Нет доступных сценариев.'}</p>}
            {recommendations ? candidates.map(item => <article className="scenario" key={item.id}>
              <span><strong>{item.title}</strong><small>{item.kind === 'global' ? 'Глобальная гипотеза · Polymarket' : 'Гипотеза по портфелю'}</small>
                {item.kind !== 'global' && <small>{item.reason}</small>}</span>
            </article>) : (expanded ? candidates : candidates.slice(0, 3)).map(item => <label className="scenario" key={item.id}>
              <input type="radio" name="scenario" checked={!custom && selected === item.id} disabled={!item.available} onChange={() => {
                setCustom(false); setSelected(item.id); setRunError('');
              }} />
              <span><strong>{item.title}</strong><small>Допущение: {item.reason}</small><small>{item.available ? `До ${date(item.endDate)}` : 'Нет данных для расчёта'}</small></span>
            </label>)}
            {catalog && !recommendations && !loading && candidates.length > 0 && !candidates.some(c => c.available) &&
              <button type="button" className="secondary" onClick={load}>Проверить данные снова</button>}
          </fieldset>
          {catalog && !recommendations && <><button type="button" className="secondary custom" disabled={running} aria-expanded={custom} aria-controls="custom-editor" onClick={() => {
            setCustom(!custom); setRunError('');
          }}>Проверить свой сценарий <span aria-hidden="true">{custom ? '−' : '+'}</span></button>
          <div id="custom-editor" hidden={!custom}>
            <label htmlFor="description">Описание события</label>
            <textarea id="description" rows={3} maxLength={1000} value={description} disabled={running} aria-describedby="custom-note" placeholder="Например, снижение объёма экспорта нефти" onChange={e => setDescription(e.target.value)} />
            <p className="muted" id="custom-note">{catalog?.customScenarioSupported ? 'Опишите событие и предполагаемый горизонт.' : 'Свободный текст пока не поддерживается: он не будет отправлен и не заменится готовым сценарием.'}</p>
          </div>
          {candidates.length > 3 && <button className="link more" disabled={running} aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Свернуть' : 'Показать ещё'}</button>}</>}
        </section>
        {catalog && !recommendations && <section className="panel launch" aria-labelledby="launch">
          <h2 id="launch">Условия расчёта</h2>
          <p className="selected">{custom ? 'Свой сценарий' : candidate?.title ?? 'Сценарий не выбран'}</p>
          {candidate?.available && catalog && !custom && <p className="muted">Горизонт: {date(catalog.valuationDate)} — {date(candidate.endDate)}.</p>}
          {runError && <p className="notice error" role="alert">{runError}</p>}
          <button type="button" className="primary" disabled={!allowed} onClick={run}>{running ? 'Выполняем расчёт…' : runError ? 'Повторить расчёт' : 'Рассчитать'}</button>
          {running && <p className="muted launch-note" role="status">Считаем базовую и стрессовую траектории.</p>}
          <p className="muted launch-note">База — модель без выбранного события. Стресс — та же модель с событием. Расчёт не является прогнозом или торговой рекомендацией.</p>
        </section>}
      </div>
    </>}</main>
  </Phone>;
}

createRoot(document.getElementById('root')!).render(<App />);
