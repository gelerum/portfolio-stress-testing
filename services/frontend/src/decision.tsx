import { useState } from 'react';
import './decision.css';

type Money = (rub: number, signed?: boolean, digits?: number) => string;
type Point = { date: string; holdRub: number; rebalanceRub: number; deltaRub: number };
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
  return <section className="panel decision-chart" aria-labelledby="decision-path">
    <h2 id="decision-path">Разница по датам</h2>
    <p className="muted">Ребаланс минус холд, ₽. Ниже нуля — ребаланс отстаёт.</p>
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

export function DecisionResult({ decision, money, date }: { decision: Decision; money: Money; date: (s: string) => string }) {
  const { base, stress, execution, buyTicker, sellTicker } = decision;
  const buy = execution.positions.find(p => p.ticker === buyTicker);
  const worlds = [['Без шока', base], ['При шоке', stress]] as const;
  return <div className="decision-report">
    <section className="panel" aria-labelledby="decision-summary">
      <h2 id="decision-summary">Что меняет ребаланс</h2>
      <p className="muted">Холд — оставить позиции. Ребаланс — один перенос из {sellTicker} в {buyTicker}.</p>
      <p className="decision-target">Вес {buyTicker}: цель <strong>{pct.format(decision.targetWeightBp / 100)}%</strong> · в модели <strong>{weight.format(buy?.weightPct ?? 0)}%</strong><br /><span className="muted">{statusLabel(execution.status)}</span></p>
      <p className="muted">Разница «ребаланс − холд» на {date(base.series.at(-1)!.date)}:</p>
      <dl className="decision-pair">
        {worlds.map(([label, world]) => <div key={label}><dt>{label}</dt><dd className={tone(world.series.at(-1)!.deltaRub)}>{money(world.series.at(-1)!.deltaRub, true)}</dd></div>)}
      </dl>
      <dl className="decision-low"><dt>Минимум при шоке · {date(stress.worst.date)}</dt><dd className={tone(stress.worst.deltaRub)}>{money(stress.worst.deltaRub, true)}</dd></dl>
      <p className="muted">Комиссия уже учтена: {money(execution.feesRub)}.</p>
    </section>
    <GapChart decision={decision} money={money} date={date} />
    <section className="panel" aria-labelledby="decision-mdd">
      <h2 id="decision-mdd">Максимальная просадка</h2>
      <p className="muted">От собственного пика каждого варианта, начиная со стоимости до сделки.</p>
      <table><thead><tr><th scope="col">Условия</th><th scope="col">Холд</th><th scope="col">Ребаланс</th></tr></thead><tbody>
        {worlds.map(([label, w]) => <tr key={label}><th scope="row">{label}</th><td>{pct.format(w.holdDrawdownPct)}%</td><td>{pct.format(w.rebalanceDrawdownPct)}%</td></tr>)}
      </tbody></table>
      <details className="decision-details">
        <summary>Стоимость на конец и минимум без шока</summary>
        <p className="muted">Минимум «ребаланс − холд» без шока: {money(base.worst.deltaRub, true)} · {date(base.worst.date)}.</p>
        <table><thead><tr><th scope="col">Условия</th><th scope="col">Холд</th><th scope="col">Ребаланс</th></tr></thead><tbody>
          {worlds.map(([label, w]) => <tr key={label}><th scope="row">{label}</th><td>{money(w.series.at(-1)!.holdRub)}</td><td>{money(w.series.at(-1)!.rebalanceRub)}</td></tr>)}
        </tbody></table>
      </details>
    </section>
    <section className="panel" aria-labelledby="decision-execution">
      <h2 id="decision-execution">Что исполнила модель</h2>
      <p><strong>{statusLabel(execution.status)}</strong>{execution.reason === 'paired_lots_unavailable' && ': не хватает на парную сделку целыми лотами.'}{execution.reason === 'zero_target' && ': целевой вес равен нулю.'}{execution.reason === 'lots_or_sell_limit' && ': ограничение по лотам или доступному количеству бумаг.'}</p>
      <p className="muted">Отметка {date(decision.markDate)} · {decision.feeBp} б.п. на каждую сторону · лоты {sellTicker}: {decision.sellLot}, {buyTicker}: {decision.buyLot}.</p>
      <dl className="decision-pair"><div><dt>Вес {buyTicker}</dt><dd>{weight.format(buy?.weightPct ?? 0)}%</dd></div><div><dt>Остаток денег</dt><dd>{money(execution.cashRub)}</dd></div></dl>
      <details className="decision-details"><summary>Количество и веса позиций</summary>
        <table><thead><tr><th scope="col">Тикер</th><th scope="col">Было, шт.</th><th scope="col">Стало, шт.</th><th scope="col">Вес</th></tr></thead><tbody>
          {execution.positions.map(p => <tr key={p.ticker}><th scope="row">{p.ticker}</th><td>{qty.format(p.initialShares)}</td><td>{qty.format(p.shares)}</td><td>{weight.format(p.weightPct)}%</td></tr>)}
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
  </div>;
}
