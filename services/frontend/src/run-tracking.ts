export type Selection = { portfolioSnapshotId: string } & ({ description: string } | { scenarioId: string; preparedTicket?: string; endDate?: string });
export type Guidance = { kind: 'searching_data' | 'data_search_exhausted' | 'retry_data_later' |
  'missing_parameter' | 'ambiguous_instrument' | 'awaiting_module_admission' };
export type Status = {
  runId: string;
  reportReceipt: string;
  state: 'queued' | 'preparing' | 'executing' | 'complete' | 'partial' | 'blocked' | 'failed';
  lane: 'ready' | 'agent';
  attempt: number;
  code?: string;
  detail?: string;
  guidance?: Guidance;
};
export type TrackedRun = { key: string; selection: Selection; title: string; status?: Status; issue?: string };
const storageKey = 'ts.run-tracking.v1';
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const receipt = /^[a-f0-9]{64}$/;
const states = ['queued', 'preparing', 'executing', 'complete', 'partial', 'blocked', 'failed'];
let memory: TrackedRun[] = [];

export function trackedRuns(): TrackedRun[] {
  try {
    const raw = localStorage.getItem(storageKey);
    if (!raw) return memory;
    const entries = JSON.parse(raw);
    if (!Array.isArray(entries)) return memory;
    return entries.filter(item => item && uuid.test(item.key) && typeof item.title === 'string'
      && typeof item.selection?.portfolioSnapshotId === 'string'
      && (typeof item.selection.scenarioId === 'string' || typeof item.selection.description === 'string')
      && (!item.status || (uuid.test(item.status.runId) && receipt.test(item.status.reportReceipt) && states.includes(item.status.state))));
  } catch { return memory; }
}

export function saveTracked(item: TrackedRun, remove = false): TrackedRun[] {
  const rest = trackedRuns().filter(row => row.key !== item.key);
  memory = remove ? rest : [item, ...rest];
  // Retain every in-flight handoff; bound only the local history of failed/blocked runs.
  let terminal = 0;
  memory = memory.filter(row => !runProblem(row) || ++terminal <= 30);
  try { localStorage.setItem(storageKey, JSON.stringify(memory)); } catch { /* In-memory only. */ }
  return memory;
}

export function runProblem(item: TrackedRun) {
  return Boolean(item.issue || item.status?.state === 'blocked' || item.status?.state === 'failed');
}

export function trackingEntry(selection: Selection, title: string): TrackedRun {
  const same = trackedRuns().find(item => !runProblem(item)
    && item.selection.portfolioSnapshotId === selection.portfolioSnapshotId
    && ('scenarioId' in selection ? 'scenarioId' in item.selection && item.selection.scenarioId === selection.scenarioId
      && item.selection.preparedTicket === selection.preparedTicket && item.selection.endDate === selection.endDate
      : 'description' in item.selection && item.selection.description === selection.description));
  if (same) return same;
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('');
  const key = `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  return { key, selection, title };
}

export function statusLabel(status?: Status): string {
  if (!status) return 'Отправляем запрос…';
  if ((status.state === 'queued' || status.state === 'preparing' || status.state === 'executing') &&
      (status.guidance?.kind === 'searching_data' || status.code === 'market_data_recovery_pending')) return 'Ищем и проверяем данные';
  if (status.state === 'failed' && (status.guidance?.kind === 'data_search_exhausted' ||
      status.code === 'market_data_recovery_pending')) return 'Поиск данных завершён без результата';
  if (status.state === 'blocked') {
    if (status.guidance?.kind === 'awaiting_module_admission') return 'Модуль ждёт допуска';
    if (status.guidance?.kind === 'missing_parameter' || status.guidance?.kind === 'ambiguous_instrument') return 'Нужно уточнение';
  }
  switch (status.state) {
    case 'queued': return status.attempt ? 'Ждём повторной попытки' : 'В очереди';
    case 'preparing': return status.lane === 'ready' ? 'Проверяем готовый план' : 'Готовим план, проверяем данные и модули';
    case 'executing': return 'Считаем базу и стресс';
    case 'complete': return 'Отчёт готов';
    case 'partial': return 'Частичный отчёт готов';
    case 'blocked': return 'Расчёт недоступен';
    case 'failed': return 'Технический сбой';
  }
}
