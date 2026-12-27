import { useState } from 'react';
import { ImpactBars } from './result-visuals';
import './decision.css';

type Money = (rub: number, signed?: boolean, digits?: number) => string;
type Point = { date: string; holdRub: number; rebalanceRub: number; deltaRub: number; assetPricesRub?: number[] };
type World = {
  series: Point[]; worst: Point; holdDrawdownPct: number; rebalanceDrawdownPct: number;
  worstPositions: { ticker: string; deltaRub: number }[]; worstCashRub: number;
};
export type SensitivityPoint = {
  amplitudePct: number; feeBp: number; baseEndDeltaRub: number; stressEndDeltaRub: number;
  stressWorstDeltaRub: number; executionStatus: string;
};
export type Decision = {
  sellTicker: string; buyTicker: string; markDate: string; targetWeightBp: number; feeBp: number;
  sellLot: number; buyLot: number; base: World; stress: World; limitations: string[];
  execution: {
    status: string; reason: string; feesRub: number; cashRub: number; startRub: number;
    positions: { ticker: string; initialShares: number; shares: number; markRub: number; weightPct: number }[];
  };
  sensitivity: SensitivityPoint[];
  historicalRisk?: { horizonSessions: number; confidencePct: number; samples: number; holdVarRub?: number;
    rebalanceVarRub?: number; firstClose: string; lastClose: string; snapshotSha256: string };
  targetAllocation?: { id: string; version: number; policySha256: string; executionSha256: string;
    cashWeightBp: number; educational: boolean; weights: { ticker: string; weightBp: number; lot: number }[] };
};
const qty = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 8 });
const pct = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const weight = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 4 });
const statusLabel = (status: string) => ({ filled: 'Целевой вес достигнут', partial: 'Целевой вес не достигнут', skipped: 'Сделка не исполнена' })[status] ?? status;
const tone = (n: number) => n < 0 ? 'negative' : n > 0 ? 'positive' : '';

const axisRub = new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 2, signDisplay: 'exceptZero' });

function GapChart({ decision, date, money }: { decision: Decision; date: (s: string) => string; money: Money }) {
  const { base, stress } = decision;
  const low = Math.min(0, ...base.series.map(p => p.deltaRub), ...stress.series.map(p => p.deltaRub));
  const high = Math.max(0, ...base.series.map(p => p.deltaRub), ...stress.series.map(p => p.deltaRub));
  const padding = Math.max((high - low) * .1, 1);
  const y = (v: number) => 106 - 92 * (v - low + padding) / (high - low + 2 * padding);
  const epoch = (s: string) => Date.parse(`${s}T00:00:00Z`);
  const first = epoch(base.series[0].date), last = epoch(base.series.at(-1)!.date);
  const x = (s: string) => first === last ? 164 : 64 + 200 * (epoch(s) - first) / (last - first);
  const step = 10 ** Math.floor(Math.log10(Math.max(1, high - low) / 4));
  const tickStep = step * ([1, 2, 5, 10].find(n => step * n >= (high - low) / 4) ?? 10);
  const ticks = Array.from({ length: Math.floor(high / tickStep) - Math.ceil(low / tickStep) + 1 },
    (_, i) => (Math.ceil(low / tickStep) + i) * tickStep);
  const endpoints = first === last ? [base.series[0]] : [base.series[0], base.series.at(-1)!];
  return <section className="panel result-chart decision-chart" aria-labelledby="decision-path">
    <h2 id="decision-path">{endpoints.length === 1 ? 'Разница на дату сравнения' : 'Разница по датам'}</h2>
    <p className="muted">Ребаланс минус холд. Ниже нуля — ребаланс отстаёт.</p>
    {endpoints.length === 1 ? <ImpactBars rows={[
      { id: 'base', label: 'Без шока', value: base.series[0].deltaRub },
      { id: 'stress', label: 'При шоке', value: stress.series[0].deltaRub },
    ]} money={money} /> : <>
    <div className="legend"><span className="base-key">Без шока</span><span className="stress-key">При шоке</span></div>
    <svg viewBox="0 0 300 133" role="img" aria-label="Разница по всем расчётным отметкам. Сплошная линия без шока, пунктир при шоке.">
      {ticks.map(v => <g key={v}>
        <line className="grid-line" x1="64" x2="264" y1={y(v)} y2={y(v)} />
        <text x="58" y={y(v) + 3} textAnchor="end">{axisRub.format(v)}</text>
      </g>)}
      {[base, stress].map((w, index) => {
        const line = index ? 'stress-line' : 'base-line';
        return w.series.length > 1
          ? <polyline key={line} className={line} points={w.series.map(p => `${x(p.date)},${y(p.deltaRub)}`).join(' ')} />
          : <circle key={line} className={line} cx={x(w.series[0].date)} cy={y(w.series[0].deltaRub)} r="3" />;
      })}
      <circle className="stress-line" cx={x(stress.worst.date)} cy={y(stress.worst.deltaRub)} r="4" />
      {endpoints.map(p => <g key={p.date}>
        <line className="grid-line" x1={x(p.date)} x2={x(p.date)} y1="109" y2="114" />
        <text x={x(p.date)} y="128" textAnchor="middle">{date(p.date)}</text>
      </g>)}
    </svg>
    </>}
    <details className="decision-details">
      <summary>Значения по датам</summary>
      <table>
        <caption className="sr-only">Ребаланс минус холд, в рублях</caption>
        <thead><tr><th scope="col">Дата</th><th scope="col">Без шока</th><th scope="col">При шоке</th></tr></thead>
        <tbody>{base.series.map((p, index) => <tr key={p.date}>
          <th scope="row">{date(p.date)}</th><td>{money(p.deltaRub, true)}</td><td>{money(stress.series[index].deltaRub, true)}</td>
        </tr>)}</tbody>
      </table>
    </details>
  </section>;
}

function ValueChart({ decision, date, money }: { decision: Decision; date: (s: string) => string; money: Money }) {
  const worlds = [['Без шока', decision.base], ['При шоке', decision.stress]] as const;
  const dates = new Map(worlds[0][1].series.map(p => [p.date, p]));
  const epoch = (s: string) => Date.parse(`${s}T00:00:00Z`);
  const times = [...new Set(worlds.flatMap(([, world]) => world.series.map(p => p.date)))].sort();
  const first = epoch(times[0]), last = epoch(times.at(-1)!);
  const values = worlds.flatMap(([, world]) => world.series.flatMap(p => [p.holdRub, p.rebalanceRub]));
  const low = Math.min(...values), high = Math.max(...values);
  const padding = Math.max((high - low) * 0.1, 0.01);
  const min = low - padding, max = high + padding;
  const step = (max - min) / 3;
  const ticks = Array.from({ length: 4 }, (_, i) => min + i * step);
  const compact = new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 2 });
  const tickLabel = (v: number) => new Set(ticks.map(n => compact.format(n))).size === ticks.length
    ? `${compact.format(v)} ₽` : money(v, false, 2);
  const x = (s: string) => first === last ? 184 : 88 + 192 * (epoch(s) - first) / (last - first);
  const y = (v: number) => 105 - 91 * (v - min) / (max - min);
  const endpoints = first === last ? [times[0]] : [times[0], times.at(-1)!];
  const series = [['holdRub', 'hold'], ['rebalanceRub', 'rebalance']] as const;
  const stressByDate = new Map(decision.stress.series.map(p => [p.date, p]));
  return <section className="panel result-chart decision-chart decision-values" aria-labelledby="decision-values-heading">
    <h2 id="decision-values-heading">Стоимость с ребалансом и без</h2>
    <p className="muted">Абсолютная стоимость в рублях на всех расчётных отметках. У графиков общая шкала.</p>
    <div className="legend"><span className="decision-hold-key">Без ребаланса</span><span className="decision-rebalance-key">С ребалансом</span></div>
    {worlds.map(([label, world]) => <figure key={label}>
      <figcaption>{label}</figcaption>
      <svg viewBox="0 0 302 133" role="img" aria-label={`${label}: стоимость портфеля без ребаланса и с ребалансом`}>
        {ticks.map(v => <g key={v}><line className="grid-line" x1="88" x2="280" y1={y(v)} y2={y(v)} />
          <text x="82" y={y(v) + 3} textAnchor="end">{tickLabel(v)}</text></g>)}
        {series.map(([field, key], index) => world.series.length === 1
          ? <circle key={key} className={`decision-value-line ${key}`} cx={x(world.series[0].date)} cy={y(world.series[0][field])} r={index ? 2 : 5} />
          : <polyline key={key} className={`decision-value-line ${key}`} points={world.series.map(p => `${x(p.date)},${y(p[field])}`).join(' ')} />)}
        {endpoints.map((day, i) => <text key={day} x={x(day)} y="128"
          textAnchor={endpoints.length === 1 ? 'middle' : i ? 'end' : 'start'}>{date(day)}</text>)}
      </svg>
    </figure>)}
    <details className="decision-details"><summary>Стоимость по всем датам</summary>
      {worlds.map(([label, world], index) => <table key={label}>
        <caption>{label}</caption>
        <thead><tr><th scope="col">Дата</th><th scope="col">Без ребаланса</th><th scope="col">С ребалансом</th></tr></thead>
        <tbody>{times.map(day => {
          const p = (index ? stressByDate : dates).get(day);
          return <tr key={day}><th scope="row">{date(day)}</th><td>{p ? money(p.holdRub) : '—'}</td>
            <td>{p ? money(p.rebalanceRub) : '—'}</td></tr>;
        })}</tbody>
      </table>)}
    </details>
  </section>;
}

function Sensitivity({ decision, money }: { decision: Decision; money: Money }) {
  const [fee, setFee] = useState(decision.feeBp);
  const fees = [...new Set(decision.sensitivity.map(cell => cell.feeBp))];
  const cells = decision.sensitivity.filter(cell => cell.feeBp === fee);
  return <section className="panel" aria-labelledby="decision-sensitivity">
    <h2 id="decision-sensitivity">Чувствительность</h2>
    <p className="muted">100% — исходный стресс, 0% — база. Промежуточные значения масштабируют разницу цен на каждой отметке. Это не новые прогоны модели события.</p>
    <label className="decision-fee">Комиссия на сторону
      <select value={fee} onChange={event => setFee(Number(event.target.value))}>
        {fees.map(bp => <option key={bp} value={bp}>{bp} б.п.</option>)}
      </select>
    </label>
    <p className="muted" aria-live="polite">{statusLabel(cells[0].executionStatus)} · без шока: {money(cells[0].baseEndDeltaRub, true)} на конец</p>
    <table><thead><tr><th scope="col">Шок</th><th scope="col">На конец</th><th scope="col">Минимум по датам</th></tr></thead><tbody>
      {cells.map(cell => <tr key={cell.amplitudePct}><th scope="row">{cell.amplitudePct}%</th><td className={tone(cell.stressEndDeltaRub)}>{money(cell.stressEndDeltaRub, true)}</td><td>{money(cell.stressWorstDeltaRub, true)}</td></tr>)}
    </tbody></table>
  </section>;
}

export function DecisionResult(props: { decision: Decision; money: Money; date: (s: string) => string }) {
  const { decision } = props;
  const { base, stress, execution } = decision;
  const hasAlignedPrices = base.series.length > 0 && base.series.length === stress.series.length
    && base.series.every((p, i) => p.date === stress.series[i].date && p.assetPricesRub?.length === execution.positions.length
      && stress.series[i].assetPricesRub?.length === execution.positions.length);
  return hasAlignedPrices ? <DecisionDashboard {...props} /> : <LegacyDecisionResult {...props} />;
}

type Line = { name: string; values: number[]; style: 'hold' | 'rebalance' | 'difference'; dashed?: boolean };

// Split crossings so the fill switches sign exactly where the curves meet.
function bandSegments(above: number[], below: number[]) {
  return above.slice(1).flatMap((b, i) => {
    const a = above[i], c = below[i], d = below[i + 1];
    const first = a - c, last = b - d;
    if (first === 0 && last === 0) return [];
    const segment = (x1: number, x2: number, top1: number, top2: number, bottom1: number, bottom2: number, gain: boolean) =>
      ({ x1, x2, top1, top2, bottom1, bottom2, gain });
    if (first * last < 0) {
      const mix = first / (first - last);
      const crossing = a + mix * (b - a);
      return [segment(i, i + mix, a, crossing, c, crossing, first > 0),
        segment(i + mix, i + 1, crossing, b, crossing, d, last > 0)];
    }
    return [segment(i, i + 1, a, b, c, d, (first || last) > 0)];
  });
}

function TimeChart({ lines, days, index, select, date, label, unit = '₽', zero = false, range, band }: {
  lines: Line[]; days: string[]; index: number; select: (i: number) => void; date: (s: string) => string;
  label: string; unit?: string; zero?: boolean; range?: [number, number]; band?: [number[], number[]];
}) {
  const values = lines.flatMap(line => line.values);
  const low = range?.[0] ?? Math.min(...values, ...(zero ? [0] : []));
  const high = range?.[1] ?? Math.max(...values, ...(zero ? [0] : []));
  const pad = Math.max((high - low) * .1, unit === '%' ? .05 : 1);
  const x = (n: number) => 79 + 215 * n / Math.max(1, days.length - 1);
  const y = (v: number) => 111 - 97 * (v - low + pad) / (high - low + 2 * pad);
  const ticks = [...new Set(zero ? [low, 0, high] : [low - pad, (low + high) / 2, high + pad])]
    .filter(v => !zero || v === 0 || Math.abs(y(v) - y(0)) >= 15);
  const unsignedAxis = new Intl.NumberFormat('ru-RU', { notation: 'compact', maximumFractionDigits: 2 });
  return <svg className="weekly-plot" viewBox="0 0 310 140" role="img" aria-label={label}
    onPointerMove={event => {
      if (event.pointerType === 'touch') return;
      const box = event.currentTarget.getBoundingClientRect();
      const ratio = ((event.clientX - box.left) * 310 / box.width - 79) / 215;
      select(Math.max(0, Math.min(days.length - 1, Math.round(ratio * (days.length - 1)))));
    }}>
    {ticks.map(v => <g key={v}><line x1="79" x2="294" y1={y(v)} y2={y(v)} className={zero && v === 0 ? 'weekly-zero' : 'weekly-grid'} />
      <text x="74" y={y(v) + 4} textAnchor="end">{unit === '%' ? pct.format(v) : (zero ? axisRub : unsignedAxis).format(v)} {unit}</text></g>)}
    {band && bandSegments(...band).map((part, i) => <polygon key={i} className="weekly-band" data-tone={part.gain ? 'positive' : 'negative'}
      points={`${x(part.x1)},${y(part.top1)} ${x(part.x2)},${y(part.top2)} ${x(part.x2)},${y(part.bottom2)} ${x(part.x1)},${y(part.bottom1)}`} />)}
    <line x1={x(index)} x2={x(index)} y1="12" y2="112" className="weekly-cursor" />
    {lines.map(line => <g key={line.name} className={`weekly-line ${line.style}`}>
      <polyline strokeDasharray={line.dashed ? '5 3' : undefined}
        points={line.values.map((v, i) => `${x(i)},${y(v)}`).join(' ')} />
      <circle cx={x(index)} cy={y(line.values[index])} r="3" />
    </g>)}
    <text x={x(0)} y="132">{date(days[0])}</text>
    <text x={x(days.length - 1)} y="132" textAnchor="end">{date(days.at(-1)!)}</text>
  </svg>;
}

function DecisionDashboard({ decision, money, date }: { decision: Decision; money: Money; date: (s: string) => string }) {
  const { base, stress, execution, historicalRisk } = decision;
  const days = base.series.map(row => row.date);
  const [picked, setPicked] = useState(days.length - 1);
  const [worldKey, setWorldKey] = useState<'stress' | 'base'>('stress');
  const [strategy, setStrategy] = useState<'hold' | 'rebalance'>('hold');
  const index = Math.min(picked, days.length - 1);
  const left = base.series[index], right = stress.series[index];
  const fields = [['hold', 'Без ребаланса', 'holdRub'], ['rebalance', 'С ребалансом', 'rebalanceRub']] as const;
  const effects = fields.map(([style, name, key]) => ({ name, style, values: stress.series.map((p, i) => p[key] - base.series[i][key]) }));
  const values = (world: World) => fields.map(([style, name, key]) => ({ name, style, values: world.series.map(p => p[key]) }));
  const levels = [...values(base), ...values(stress)].flatMap(line => line.values);
  const commonValueRange: [number, number] = [Math.min(...levels), Math.max(...levels)];
  const drawdown = (world: World, dashed: boolean) => fields.map(([style, name, key]) => {
    let peak = execution.startRub;
    return { name: `${name} ${dashed ? 'при шоке' : 'в базе'}`, style, dashed,
      values: world.series.map(p => { peak = Math.max(peak, p[key]); return 100 * (1 - p[key] / peak); }) };
  });
  const contribution = execution.positions.map((p, i) => ({ id: p.ticker, label: p.ticker,
    value: (strategy === 'hold' ? p.initialShares : p.shares) * (right.assetPricesRub![i] - left.assetPricesRub![i]) }))
    .filter(p => Math.abs(p.value) >= .005).sort((a, b) => Math.abs(b.value) - Math.abs(a.value));
  const common = { days, index, select: setPicked, date };
  const world = worldKey === 'stress' ? stress : base;
  const current = world.series[index];
  const gap = world.series.map(p => p.deltaRub);
  const gapRange: [number, number] = [Math.min(0, ...base.series.map(p => p.deltaRub), ...stress.series.map(p => p.deltaRub)),
    Math.max(0, ...base.series.map(p => p.deltaRub), ...stress.series.map(p => p.deltaRub))];
  return <div className="decision-report weekly-dashboard">
    <section className="panel result-chart weekly-hero" aria-labelledby="weekly-gap">
      <div className="weekly-world" role="group" aria-label="Условия сценария">
        {([['stress', 'При шоке'], ['base', 'Без шока']] as const).map(([key, label]) =>
          <button type="button" key={key} aria-pressed={worldKey === key} onClick={() => setWorldKey(key)}>{label}</button>)}
      </div>
      <h2 id="weekly-gap">Ребаланс минус холд</h2>
      <p className="weekly-gap-value" data-tone={tone(current.deltaRub)}>{money(current.deltaRub, true)}</p>
      <div className="weekly-date"><strong>{date(days[index])}</strong>{days.length > 1 && <input type="range" min={0} max={days.length - 1}
        value={index} aria-label="Дата на графиках" aria-valuetext={date(days[index])} onChange={event => setPicked(Number(event.target.value))} />}</div>
      {days.length > 1 && <TimeChart {...common} lines={[{ name: 'Разница стратегий', style: 'difference', values: gap }]}
        label="Ребаланс минус холд по сессиям" zero range={gapRange} band={[gap, gap.map(() => 0)]} />}
      <dl className="weekly-kpis weekly-strategies">
        <div><dt className="weekly-hold-label">Холд</dt><dd>{money(current.holdRub)}</dd></div>
        <div><dt className="weekly-rebalance-label">Ребаланс</dt><dd>{money(current.rebalanceRub)}</dd></div>
      </dl>
    </section>
    <section className="panel result-chart weekly-dashboard-values" aria-labelledby="weekly-value">
      <h2 id="weekly-value">Стоимость портфеля, ₽</h2>
      <div className="legend"><span className="decision-hold-key">Холд</span><span className="decision-rebalance-key">Ребаланс</span></div>
      {days.length > 1 ? <TimeChart {...common} lines={values(world)} label={`Стоимость: ${worldKey === 'stress' ? 'при шоке' : 'без шока'}`}
        range={commonValueRange} band={[world.series.map(p => p.rebalanceRub), world.series.map(p => p.holdRub)]} />
        : <ImpactBars rows={fields.map(([color, label, key]) => ({ id: color, label, value: current[key], color }))} money={money} signed={false} />}
    </section>
    <details className="panel result-details"><summary>Эффект шока к базе</summary>
      <dl className="weekly-kpis weekly-strategies">
        {effects.map(line => <div key={line.style}><dt>{line.name}</dt><dd data-tone={tone(line.values[index])}>{money(line.values[index], true)}</dd></div>)}
      </dl>
      {days.length > 1 && <TimeChart {...common} lines={effects} label="Убыток и прирост от шока по сессиям" zero />}
    </details>
    <section className="panel result-chart" aria-labelledby="weekly-risk">
      <h2 id="weekly-risk">Доходность и риск</h2>
      <table><thead><tr><th scope="col">Стратегия</th><th scope="col">R без шока</th><th scope="col">R при шоке</th><th scope="col">VaR 95%</th></tr></thead>
        <tbody>{fields.map(([style, name, key]) => <tr key={style}><th scope="row">{name}</th>
          <td>{pct.format(100 * (left[key] / execution.startRub - 1))}%</td><td>{pct.format(100 * (right[key] / execution.startRub - 1))}%</td>
          <td>{historicalRisk ? money((style === 'hold' ? historicalRisk.holdVarRub : historicalRisk.rebalanceVarRub) ?? 0) : '—'}</td>
        </tr>)}</tbody></table>
      {historicalRisk && <small className="muted">VaR: {historicalRisk.horizonSessions} сессий · {historicalRisk.samples} окон</small>}
    </section>
    <section className="panel result-chart" aria-labelledby="weekly-contribution">
      <h2 id="weekly-contribution">Вклад бумаг, ₽</h2>
      <label className="weekly-control">Стратегия <select value={strategy} onChange={e => setStrategy(e.target.value === 'hold' ? 'hold' : 'rebalance')}>
        {fields.map(([style, name]) => <option key={style} value={style}>{name}</option>)}
      </select></label>
      <ImpactBars rows={contribution} money={money} />
      {!contribution.length && <span className="muted">0 ₽</span>}
    </section>
    {days.length > 1 && <section className="panel result-chart" aria-labelledby="weekly-drawdown">
      <h2 id="weekly-drawdown">Просадка, %</h2>
      <TimeChart {...common} lines={[...drawdown(base, false), ...drawdown(stress, true)]} unit="%" label="Просадка по сессиям" zero />
      <small className="muted">Пунктир — при шоке. Макс.: {pct.format(stress.holdDrawdownPct)}% / {pct.format(stress.rebalanceDrawdownPct)}%</small>
    </section>}
    <details className="panel result-details"><summary>Учебная сделка</summary>
      <p className="muted">{date(decision.markDate)} · комиссия {money(execution.feesRub)} · остаток {money(execution.cashRub)}</p>
      <table><thead><tr><th scope="col">Бумага</th><th scope="col">Было, шт.</th><th scope="col">Стало, шт.</th></tr></thead>
        <tbody>{execution.positions.filter(p => p.initialShares !== p.shares).map(p => <tr key={p.ticker}>
          <th scope="row">{p.ticker}</th><td>{qty.format(p.initialShares)}</td><td>{qty.format(p.shares)}</td>
        </tr>)}</tbody></table>
    </details>
  </div>;
}

function LegacyDecisionResult({ decision, money, date }: { decision: Decision; money: Money; date: (s: string) => string }) {
  const { base, stress, execution, buyTicker, sellTicker } = decision;
  const buy = execution.positions.find(p => p.ticker === buyTicker);
  const target = decision.targetAllocation;
  const targetByTicker = new Map(target?.weights.map(item => [item.ticker, item]));
  const baseEnd = base.series.at(-1), stressEnd = stress.series.at(-1);
  const shockIncrement = baseEnd && stressEnd && baseEnd.date === stressEnd.date
    && Number.isFinite(baseEnd.deltaRub) && Number.isFinite(stressEnd.deltaRub)
    ? stressEnd.deltaRub - baseEnd.deltaRub : NaN;
  const worlds = [['Без шока', base], ['При шоке', stress]] as const;
  const drawdowns = [...worlds].reverse().flatMap(([label, world]) => [
    { id: `${label}:hold`, label: `${label} · оставить как есть`, value: world.holdDrawdownPct, color: 'hold' as const },
    { id: `${label}:rebalance`, label: `${label} · ребаланс`, value: world.rebalanceDrawdownPct, color: 'rebalance' as const },
  ]);
  return <div className="decision-report">
    <section className="panel result-chart" aria-labelledby="decision-summary">
      <h2 id="decision-summary">Эффект разового ребаланса</h2>
      {target ? <p className="muted">Учебный профиль v{target.version} · {target.weights.length} акций · денежная цель {pct.format(target.cashWeightBp / 100)}% покрытой стоимости.</p>
        : <p className="muted">{sellTicker} → {buyTicker} · вес {weight.format(buy?.weightPct ?? 0)}% при цели {pct.format(decision.targetWeightBp / 100)}%.</p>}
      <p className="muted">Разница с вариантом «оставить как есть» на {date(base.series.at(-1)!.date)}.</p>
      <dl className="decision-pair decision-outcomes">
        {worlds.map(([label, world]) => {
          const value = world.series.at(-1)!.deltaRub;
          return <div key={label} data-tone={tone(value)}><dt>{label}</dt><dd>{money(value, true)}</dd></div>;
        })}
      </dl>
      {Number.isFinite(shockIncrement) && <div className="decision-shock-effect">
        <dl><dt>Что изменил сам шок для ребаланса относительно холда</dt>
          <dd><strong>{money(shockIncrement, true)}</strong></dd></dl>
        <p className="muted">Разница «ребаланс минус холд» при шоке минус та же разница без шока. Считаем до округления.</p>
      </div>}
      <p className="decision-worst">Минимум при шоке: <strong>{money(stress.worst.deltaRub, true)}</strong> · {date(stress.worst.date)}</p>
      <p className="muted">Комиссия учтена: {money(execution.feesRub)}. {target
        ? (execution.status === 'skipped' ? 'Нет изменений целыми лотами' : 'Учебные сделки смоделированы')
        : statusLabel(execution.status)}.</p>
    </section>
    <ValueChart decision={decision} money={money} date={date} />
    {target && baseEnd && stressEnd && baseEnd.date === stressEnd.date && <section className="panel result-chart" aria-labelledby="decision-stress-loss">
      <h2 id="decision-stress-loss">Убыток или прирост при шоке к базе</h2>
      <p className="muted">Одна и та же стратегия в двух условиях, на {date(baseEnd.date)}.</p>
      <dl className="decision-pair"><div><dt>Без ребаланса</dt><dd>{money(stressEnd.holdRub - baseEnd.holdRub, true)}</dd></div>
        <div><dt>С ребалансом</dt><dd>{money(stressEnd.rebalanceRub - baseEnd.rebalanceRub, true)}</dd></div></dl>
    </section>}
    {(!target || base.series.length > 1) && <section className="panel result-chart" aria-labelledby="decision-mdd">
      <h2 id="decision-mdd">Максимальная просадка</h2>
      <p className="muted">Падение от пика каждого варианта. Меньше — мягче просадка.</p>
      <ImpactBars rows={drawdowns} money={value => `${pct.format(value)}%`} signed={false} />
      <details className="decision-details">
        <summary>Стоимость на конец и минимум без шока</summary>
        <p className="muted">Минимум «ребаланс − холд» без шока: {money(base.worst.deltaRub, true)} · {date(base.worst.date)}.</p>
        <table><thead><tr><th scope="col">Условия</th><th scope="col">Холд</th><th scope="col">Ребаланс</th></tr></thead><tbody>
          {worlds.map(([label, w]) => <tr key={label}><th scope="row">{label}</th><td>{money(w.series.at(-1)!.holdRub)}</td><td>{money(w.series.at(-1)!.rebalanceRub)}</td></tr>)}
        </tbody></table>
      </details>
    </section>}
    <GapChart decision={decision} money={money} date={date} />
    <details className="panel result-details decision-technical">
      <summary>Сделка и чувствительность</summary>
    <section className="panel" aria-labelledby="decision-execution">
      <h2 id="decision-execution">Что исполнила модель</h2>
      <p><strong>{target ? (execution.status === 'skipped' ? 'Нет сделок целыми лотами' : 'Учебные сделки смоделированы') : statusLabel(execution.status)}</strong>{execution.reason === 'paired_lots_unavailable' && ': не хватает на парную сделку целыми лотами.'}{execution.reason === 'zero_target' && ': целевой вес равен нулю.'}{execution.reason === 'lots_or_sell_limit' && ': ограничение по лотам или доступному количеству бумаг.'}</p>
      <p className="muted">Отметка {date(decision.markDate)} · {decision.feeBp} б.п. на каждую сторону.
        {!target && ` Лоты ${sellTicker}: ${decision.sellLot}, ${buyTicker}: ${decision.buyLot}.`}</p>
      <dl className="decision-pair">{!target && <div><dt>Вес {buyTicker}</dt><dd>{weight.format(buy?.weightPct ?? 0)}%</dd></div>}
        <div><dt>Остаток денег</dt><dd>{money(execution.cashRub)}</dd></div></dl>
      {target && <p className="muted">Цели не оптимизированы под этот шок. Лоты профиля учебные.</p>}
      <details className="decision-details"><summary>Количество и веса позиций</summary>
        <table><thead><tr><th scope="col">Тикер</th><th scope="col">Было, шт.</th><th scope="col">Стало, шт.</th><th scope="col">Вес</th>{target && <th scope="col">Цель / лот</th>}</tr></thead><tbody>
          {execution.positions.map(p => <tr key={p.ticker}><th scope="row">{p.ticker}</th><td>{qty.format(p.initialShares)}</td><td>{qty.format(p.shares)}</td><td>{weight.format(p.weightPct)}%</td>
            {target && <td>{pct.format((targetByTicker.get(p.ticker)?.weightBp ?? 0) / 100)}% / {targetByTicker.get(p.ticker)?.lot}</td>}</tr>)}
        </tbody></table>
      </details>
    </section>
    <section className="panel" aria-labelledby="decision-attribution">
      <h2 id="decision-attribution">Вклад на худшую дату</h2>
      <p className="muted">Ребаланс минус холд при шоке, {date(stress.worst.date)}. Комиссия уже учтена в остатке денег.</p>
      <table><thead><tr><th scope="col">Источник</th><th scope="col">Вклад</th></tr></thead><tbody>
        {stress.worstPositions.filter(p => p.deltaRub !== 0).map(p => <tr key={p.ticker}><th scope="row">{p.ticker}</th><td>{money(p.deltaRub, true)}</td></tr>)}
        <tr><th scope="row">Деньги</th><td>{money(stress.worstCashRub, true)}</td></tr>
        <tr><th scope="row">Итого</th><td>{money(stress.worst.deltaRub, true)}</td></tr>
      </tbody></table>
    </section>
    {decision.sensitivity.length > 0 && <Sensitivity decision={decision} money={money} />}
    </details>
  </div>;
}
