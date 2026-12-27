import { useEffect, useRef } from 'react';
import type { Decision } from './decision';
import { NavigationIcon } from './phone';
import { displayCopy, displayNotes } from './display-copy';

export type Passport = {
  selectionReason: string; sourceIds: string[]; scenarioAssumptions: string[]; marketCutoff: string;
  marketObservations: string[]; snapshotSha256: string; modules: { id: string; version: number; sha256: string }[];
  comparisonKey: string; stressSha256: string; shockOverrides: string[];
};
export type SavedReport = { runId?: string; scenarioId?: string; title: string; passport?: Passport; decision?: Decision };
export type SavedEntry = { runId: string; receipt: string; title: string; scenarioId?: string; key?: string; stress?: string;
  portfolioSnapshotId?: string };
const storageKey = 'ts.saved-reports.v1';

export function savedEntries(): SavedEntry[] {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(storageKey) ?? '[]');
    if (!Array.isArray(value)) return [];
    const seen = new Set<string>();
    return value.filter((item): item is SavedEntry => {
      if (!item || typeof item.runId !== 'string' || seen.has(item.runId)
        || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(item.runId)
        || typeof item.receipt !== 'string' || !/^[0-9a-f]{64}$/.test(item.receipt)
        || typeof item.title !== 'string' || !item.title.length || item.title.length > 2000
        || ['scenarioId', 'key', 'stress', 'portfolioSnapshotId'].some(key => item[key] !== undefined && typeof item[key] !== 'string')) return false;
      seen.add(item.runId);
      return true;
    }).slice(0, 20);
  } catch { return []; }
}

export function remember(report: SavedReport, receipt: string, portfolioSnapshotId: string): SavedEntry[] {
  if (!report.runId || !report.passport) return savedEntries();
  const entry = { runId: report.runId, title: report.title, receipt, scenarioId: report.scenarioId,
    key: report.passport.comparisonKey, stress: report.passport.stressSha256, portfolioSnapshotId };
  const next = [entry, ...savedEntries().filter(item => item.runId !== entry.runId)].slice(0, 20);
  try { sessionStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* Browser storage disabled. */ }
  return next;
}

function downloadJson(filename: string, value: unknown, replacer?: (key: string, value: unknown) => unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, replacer, 2) + '\n'], { type: 'application/json' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function exportReport(report: SavedReport) {
  downloadJson(`stress-report-${report.runId}.json`, report);
}

function exportComparison(reports: [SavedReport, SavedReport]) {
  if (!comparable(...reports)) return;
  downloadJson('stress-shock-comparison.json', { kind: 'shock-comparison', schemaVersion: 1, reports },
    (key, value) => key === 'reportReceipt' ? undefined : value);
}

export function ReportPassport({ report, date, usesMarketData = true }: {
  report: SavedReport; date: (value: string) => string; usesMarketData?: boolean;
}) {
  const p = report.passport!;
  const assumptions = displayNotes([...p.scenarioAssumptions, ...p.shockOverrides]);
  const observations = displayNotes(p.marketObservations);
  return <section className="panel report-passport" aria-labelledby="passport-heading">
    <h2 id="passport-heading">Паспорт расчёта</h2>
    <h3>Почему выбран сценарий</h3><p>{displayCopy(p.selectionReason) || 'Причина не указана.'}</p>
    <h3>Источники гипотезы</h3>
    {p.sourceIds.length ? <><ul>{p.sourceIds.map((source, i) => <li key={i}>{source}</li>)}</ul>
      <p className="muted">Источники описывают событие. Они не подтверждают размер модельного шока.</p>
    </> : <p>Внешних источников гипотезы нет.{usesMarketData && ' Рыночные данные указаны отдельно.'}</p>}
    <h3>Что задано в модели</h3>
    {assumptions.length ? <ul>
      {assumptions.map((item, i) => <li key={i}>{item}</li>)}
    </ul> : <p>Отдельные допущения не указаны.</p>}
    <h3>Рыночные данные</h3><p>{usesMarketData ? `Срез данных на ${date(p.marketCutoff)}.`
      : 'Рыночные данные не использовались.'}</p>
    {!!observations.length && <ul>{observations.map((item, i) => <li key={i}>{item}</li>)}</ul>}
    {(p.snapshotSha256 || p.modules.length > 0) && <details><summary>Версии и контрольные суммы</summary>
      {p.snapshotSha256 && <p>Снимок: <code>{p.snapshotSha256}</code></p>}
      {p.modules.length > 0 && <ul>{p.modules.map(m => <li key={m.id}>{m.id} · версия {m.version}<br /><code>{m.sha256}</code></li>)}</ul>}
    </details>}
    <button type="button" className="secondary" onClick={() => exportReport(report)}>Скачать отчёт (JSON)</button>
  </section>;
}

export function comparable(left: SavedReport, right: SavedReport) {
  return Boolean(left.decision && right.decision && left.scenarioId !== right.scenarioId && left.passport?.comparisonKey
    && left.passport.comparisonKey === right.passport?.comparisonKey
    && left.passport.snapshotSha256 === right.passport.snapshotSha256
    && left.passport.stressSha256 !== right.passport.stressSha256
    && JSON.stringify(left.passport.shockOverrides) !== JSON.stringify(right.passport.shockOverrides));
}

function shockLabel(value: string) {
  const match = /^supply_ratio \(1\): \{"default":([0-9]+(?:\.[0-9]+)?)\}$/.exec(value);
  if (!match) return value;
  const delta = Number(match[1]) - 1;
  const magnitude = new Intl.NumberFormat('ru-RU', { style: 'percent', maximumFractionDigits: 4 }).format(Math.abs(delta));
  return `Предложение нефти: ${delta < 0 ? '−' : delta > 0 ? '+' : ''}${magnitude}`;
}

export function ShockComparison({ reports, money, date, onBack }: { reports: [SavedReport, SavedReport];
  money: (n: number, signed?: boolean) => string; date: (value: string) => string; onBack: () => void }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.closest('main')?.scrollTo(0, 0); heading.current?.focus(); }, []);
  return <>
    <div className="app-toolbar stress-toolbar"><button type="button" className="icon-button" aria-label="К отчёту" onClick={onBack}><NavigationIcon /></button><span>Стресс-тест</span></div>
    <h1 tabIndex={-1} ref={heading}>Два варианта шока</h1>
    <p className="intro">Один портфель, снимок и условия сделки. Каждый шок рассчитан отдельно.</p>
    {comparable(...reports) && <button type="button" className="secondary" onClick={() => exportComparison(reports)}>
      Скачать сравнение (JSON)
    </button>}
    <div className="report-comparison">
      {reports.map((report, i) => {
        const world = report.decision!.stress;
        return <section className="panel" key={report.runId} aria-labelledby={`shock-${i}`}>
          <h2 id={`shock-${i}`}>{displayCopy(report.title)}</h2>
          <p className="muted">{displayNotes(report.passport!.shockOverrides.map(shockLabel)).join('; ')}</p>
          <p>Ребаланс минус холд на {date(world.series.at(-1)!.date)}: <strong>{money(world.series.at(-1)!.deltaRub, true)}</strong></p>
          <p>Минимум разницы на {date(world.worst.date)}: <strong>{money(world.worst.deltaRub, true)}</strong></p>
          <details><summary>Вклад на дату минимума</summary>
            <table><tbody>{world.worstPositions.map(p => <tr key={p.ticker}><th scope="row">{p.ticker}</th><td>{money(p.deltaRub, true)}</td></tr>)}
              <tr><th scope="row">Остаток денег</th><td>{money(world.worstCashRub, true)}</td></tr>
            </tbody></table>
          </details>
        </section>;
      })}
    </div>
  </>;
}
