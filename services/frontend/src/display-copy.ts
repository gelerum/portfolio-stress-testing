// Remove stock disclaimer copy from API text at render time, not from saved reports or exports.
const qualifier = /прогноз(?: (?:события|исходного события|поставок|фактических поставок|на год|цены на эту дату|ставок, объ[её]мов экспорта или стоимости портфеля))?|факт(?: дефолта)?|наблюдение|(?:торговая|инвестиционная) рекомендация|вероятность потерь/;
const disclaimer = [
  `не (?:${qualifier.source})(?:(?:,\\s*| и | или )(?:не )?(?:${qualifier.source}|оценка вероятности|результаты расч[её]та))*`,
  /(?:результат )?не является прогнозом(?:, оценкой рыночной реакции или переоценкой портфеля)?|прогнозом не является|not a forecast/.source,
].join('|');
const intro = /это (?:(?:возможные варианты|симуляция|условие), а )?|условный (?:расч[её]т|стресс-тест), |условная оценка, /;
const disclaimerSentence = new RegExp(`(?:^|(?<=[.!?…])\\s+)(?:${intro.source})?(?:${disclaimer})(?:[.!?…](?=\\s|$)|$)`, 'giu');
const disclaimerAside = new RegExp(`\\s*(?:,\\s*(?:а )?|[;·—–]\\s*| -\\s*)(?:${disclaimer})(?=[.!?…;]|$)`, 'giu');

export function displayCopy(text = ''): string {
  return text.trim().replace(disclaimerSentence, '').replace(disclaimerAside, '').trim();
}

export const displayNotes = (notes: string[]) => notes.map(displayCopy).filter(Boolean);
