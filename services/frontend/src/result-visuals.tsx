import type { ReactNode } from 'react';
import './result-visuals.css';

export type ResultPoint = { date: string; baseRub: number; stressRub: number; deltaRub: number; deltaPct: number | null };
type Money = (value: number, signed?: boolean, digits?: number) => string;
type Bar = { id: string; label: string; value: number; color?: 'base' | 'stress' | 'hold' | 'rebalance'; detail?: string; action?: ReactNode };
const direction = (value: number) => value < 0 ? 'loss' : value > 0 ? 'gain' : 'flat';

export function ImpactBars({ rows, money, signed = true }: { rows: Bar[]; money: Money; signed?: boolean }) {
  const extent = rows.reduce((max, row) => Math.max(max, Math.abs(row.value)), 0) || 1;
  const negative = rows.some(row => row.value < 0);
  const positive = rows.some(row => row.value > 0);
  const mixed = positive && negative;
  const scale = mixed ? 50 : 100;
  return <ul className="impact-bars" data-mixed={mixed}>
    {rows.map(row => {
      const length = Math.abs(row.value) / extent * scale;
      return <li key={row.id} data-tone={row.color ?? direction(row.value)}>
        <div className="impact-bar-label"><strong>{row.label}</strong>
          <span><strong>{money(row.value, signed)}</strong>{row.detail && <small>{row.detail}</small>}</span>
        </div>
        <div className="impact-bar-track" aria-hidden="true">
          <span style={{ insetInlineStart: `${mixed ? (row.value < 0 ? 50 - length : 50) : 0}%`, inlineSize: `${length}%` }} />
        </div>
        {row.action}
      </li>;
    })}
  </ul>;
}

export function PortfolioPlot({ series, end, worst, partial, money, date }: {
  series: ResultPoint[]; end: ResultPoint; worst: ResultPoint | null; partial: boolean; money: Money; date: (value: string) => string;
}) {
  if (series.length <= 1) return <section className="panel result-chart" aria-labelledby="result-value-heading">
    <h2 id="result-value-heading">Стоимость на дату сравнения</h2>
    {partial && <p className="muted">Только учтённые бумаги</p>}
    <ImpactBars rows={[{ id: 'base', label: 'Без сценария', value: end.baseRub, color: 'base' },
      { id: 'stress', label: 'Со сценарием', value: end.stressRub, color: 'stress' }]} money={money} signed={false} />
  </section>;
  const left = 78, right = 320, top = 14, bottom = 132;
  const values = series.flatMap(point => [point.baseRub, point.stressRub]);
  const low = Math.min(...values), high = Math.max(...values);
  const pad = Math.max((high - low) * .12, 1);
  const first = Date.parse(series[0].date), last = Date.parse(series.at(-1)!.date);
  const x = (date: string) => left + (Date.parse(date) - first) / (last - first || 1) * (right - left);
  const y = (value: number) => top + (high + pad - value) / (high - low + 2 * pad) * (bottom - top);
  const points = (key: 'baseRub' | 'stressRub', rows = series) => rows.map(p => `${x(p.date)},${y(p[key])}`).join(' ');
  return <section className="panel result-chart" aria-labelledby="result-value-heading">
    <h2 id="result-value-heading">{partial ? 'Стоимость учтённых бумаг' : 'Стоимость портфеля'}</h2>
    <dl className="result-branches" aria-label="Стоимость на последнюю дату">
      <div data-tone="base"><dt>Без сценария</dt><dd>{money(end.baseRub)}</dd></div>
      <div data-tone="stress"><dt>Со сценарием</dt><dd>{money(end.stressRub)}</dd></div>
    </dl>
    <svg className="result-line-plot" viewBox="0 0 330 155" role="img" aria-label="Траектории стоимости: без сценария — сплошная линия, со сценарием — пунктир">
      {(low === high ? [low] : [low, (low + high) / 2, high]).map(value => <g key={value}>
        <line x1={left} x2={right} y1={y(value)} y2={y(value)} className="result-plot-grid" />
        <text x={left - 7} y={y(value) + 4} textAnchor="end">{money(value, false, high - low < 2 ? 2 : 0)}</text>
      </g>)}
      <polygon className="result-plot-gap" points={`${points('baseRub')} ${points('stressRub', [...series].reverse())}`} />
      <polyline className="result-plot-base" points={points('baseRub')} />
      <polyline className="result-plot-stress" points={points('stressRub')} />
      {worst && <circle className="result-plot-worst" cx={x(worst.date)} cy={y(worst.stressRub)} r="4" />}
    </svg>
    <div className="result-plot-dates"><span>{date(series[0].date)}</span><span>{date(series.at(-1)!.date)}</span></div>
  </section>;
}
