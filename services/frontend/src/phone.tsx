import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

export type Screen =
  | "home"
  | "account"
  | "empty"
  | "analytics"
  | "value"
  | "filter"
  | "asset"
  | "consensus"
  | "settings"
  | "stress";
export type DemoPortfolio = {
  asOf: string;
  totalRub: number;
  history?: { date: string; valueRub: number }[];
  positions: { ticker: string; valueRub: number; type: 'share' | 'etf' | 'bond' }[];
};
const rub = (value: number) => value.toLocaleString('ru-RU', { style: 'currency', currency: 'RUB', maximumFractionDigits: 2 });
const pct = (value: number) => value.toLocaleString('ru-RU', { style: 'percent', maximumFractionDigits: 1 }).replace(/\s+(?=%)/, '');
// Local, decorative instrument badges; not issuer logos.
const instruments: Record<string, readonly [name: string, sector: string, mark: string, color: string]> = {
  SBER: ['Сбер', 'Финансы', 'СБ', '#216644'],
  T: ['Т-Технологии', 'Финансы', 'Т', '#a77300'],
  NLMK: ['НЛМК', 'Металлургия', 'НЛ', '#284e79'],
  SNGS: ['Сургутнефтегаз', 'Нефтегаз', 'СН', '#654344'],
  GAZP: ['Газпром', 'Нефтегаз', 'Г', '#1d5687'],
  SIBN: ['Газпром нефть', 'Нефтегаз', 'ГН', '#146777'],
  LKOH: ['Лукойл', 'Нефтегаз', 'Л', '#932b38'],
  TATN: ['Татнефть', 'Нефтегаз', 'ТН', '#2d654f'],
  MTSS: ['МТС', 'Телеком', 'М', '#942447'],
  NVTK: ['НОВАТЭК', 'Нефтегаз', 'НВ', '#2e5065'],
  TRNFP: ['Транснефть, привилегированная', 'Нефтегаз', 'ТР', '#383e78'],
  YDEX: ['Яндекс', 'Технологии', 'Я', '#a13229'],
  RU000A107RZ0: ['ГК Самолет БО-П13', 'Облигации', 'С', '#007cf0'],
  SU26238RMFS4: ['ОФЗ 26238', 'Облигации', 'ОФЗ', '#34629b'],
  SU26243RMFS4: ['ОФЗ 26243', 'Облигации', 'ОФЗ', '#34629b'],
};
const screenshotIcons = new Set(['NLMK', 'GAZP', 'MTSS', 'T', 'SBER', 'SIBN', 'TATN', 'NVTK', 'TRNFP', 'YDEX', 'LKOH', 'RU000A107RZ0']);
function InstrumentIcon({ ticker }: { ticker: string }) {
  if (screenshotIcons.has(ticker)) return <img className="round-icon instrument-icon" src={`/instruments/${ticker}.png`} alt="" />;
  const entry = instruments[ticker];
  return <span className="round-icon instrument-icon" aria-hidden="true"
    style={entry && { backgroundColor: entry[3] }}>{entry?.[2] ?? ticker.slice(0, 2)}</span>;
}
const periods = ["День", "Месяц", "6 мес", "12 мес", "2026"];
const months = ["Ноя", "Дек", "Янв", "Фев", "Мар", "Апр"];
const chartPeriods = [...periods, "Всё время"];
const tabs = [
  ["M3 7h18v13H3zM8 7V4h8v3M3 12h18M10 12v2h4v-2", "Портфель"],
  ["M16 16l5 5M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0z", "Что купить"],
  ["M2 12h4l3-7 5 14 3-7h5", "Пульс"],
  ["M3 4h18v13H9l-4 4v-4H3zM7 9h10M7 13h6", "Чат"],
  ["M4 21v-2a8 8 0 0 1 16 0v2M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0z", "Профиль"],
];
const marketTabs = ["Обзор", "Стакан", "Пульс", "Дивиденды", "Новости"];

export function Phone({
  children,
  home,
}: {
  children: ReactNode;
  home: boolean;
}) {
  const stageRef = useRef<HTMLDivElement>(null);
  const phoneRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const stage = stageRef.current;
    const phone = phoneRef.current;
    if (!stage || !phone) return;
    const fit = (width: number) => {
      stage.style.setProperty(
        "--phone-scale",
        String(width / phone.offsetWidth),
      );
    };
    fit(stage.getBoundingClientRect().width);
    const observer = new ResizeObserver(([entry]) =>
      fit(entry.contentRect.width),
    );
    observer.observe(stage);
    return () => observer.disconnect();
  }, []);
  return (
    <div className="phone-stage reference-stage" ref={stageRef}>
      <div className={`phone${home ? " phone-home" : ""}`} ref={phoneRef}>
        <div className="phone-display">
          <div className="android-status" aria-hidden="true">
            <span>09:28</span>
            <i />
            <span className="status-symbols"><svg viewBox="0 0 42 13" width="42" height="13" fill="none" stroke="currentColor">
              <path d="M1 4a8 8 0 0 1 11 0M3.3 6.5a5 5 0 0 1 6.4 0M6 9h1M16 9V7m3 2V5m3 4V3m3 6V1" />
              <rect x="30.5" y="3.5" width="9" height="6" rx="1"/><path d="M40 5.5h1v2h-1M32 5h4v3h-4z" fill="currentColor" />
            </svg></span>
          </div>
          {children}
          {home && (
            <nav className="app-tabbar" aria-label="Разделы приложения">
              {tabs.map(([path, label], i) => (
                <span
                  className={i === 0 ? "current" : ""}
                  key={label}
                  aria-current={i === 0 ? "page" : undefined}
                >
                  <svg aria-hidden="true" viewBox="0 0 24 24">
                    <path d={path} />
                  </svg>
                  {label}
                </span>
              ))}
            </nav>
          )}
          <div className="android-gesture" aria-hidden="true">
            <span />
          </div>
        </div>
      </div>
    </div>
  );
}

function Bolt() {
  return (
    <svg aria-hidden="true" width="34" height="34" viewBox="0 0 24 24">
      <path fill="currentColor" d="M3 3h18v8c0 5-4 8-9 10-5-2-9-5-9-10V3Z" />
      <path fill="#171717" d="M7 7h10v2h-4v6h-2V9H7z" />
    </svg>
  );
}
export function NavigationIcon({ settings = false }: { settings?: boolean }) {
  return <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
    {settings ? <path fill="currentColor" fillRule="evenodd" d="m12 1.5 9 5.2v10.6l-9 5.2-9-5.2V6.7zm0 6.7a3.8 3.8 0 1 0 0 7.6 3.8 3.8 0 1 0 0-7.6" />
      : <path d="M19 12H5m7-7-7 7 7 7" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />}
  </svg>;
}
function Currency() {
  return <span className="currency-icon" aria-hidden="true" />;
}
function Coin() {
  return (
    <span className="asset-icon" aria-hidden="true">
      ↗
    </span>
  );
}
function Row({
  icon,
  title,
  subtitle,
  amount,
  id,
  onClick,
}: {
  icon?: ReactNode;
  id?: string;
  title: string;
  subtitle?: string;
  amount?: string;
  onClick?: () => void;
}) {
  const children = (
    <>
      {icon}
      <span className="row-label">
        {title}
        {subtitle && <small>{subtitle}</small>}
      </span>
      {amount && <span className="row-amount">{amount}</span>}
      {onClick && (
        <span className="chevron" aria-hidden="true">
          ›
        </span>
      )}
    </>
  );
  return onClick ? (
    <button type="button" id={id} className={id ? 'app-row position-row' : 'app-row'} onClick={onClick}>
      {children}
    </button>
  ) : (
    <div className="app-row">{children}</div>
  );
}
function ActionGlyph({ icon }: { icon: string }) {
  if (icon === '★') return <svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="m12 1 3.2 7.1 7.8.8-5.8 5.2 1.6 7.7-6.8-3.9-6.8 3.9 1.6-7.7L1 8.9l7.8-.8Z" /></svg>;
  return <svg viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="11" fill="currentColor" />
    {icon === '+' && <path d="M7 12h10M12 7v10" stroke="white" strokeWidth="2.5" />}
    {icon === '◷' && <path d="M12 6v6l4 2" fill="none" stroke="white" strokeWidth="2" strokeLinecap="round" />}
    {icon === '◕' && <path d="M12 1a11 11 0 0 1 9.5 16.5L12 12Z" fill="#b5b7ba" />}
  </svg>;
}
function Action({
  icon,
  name,
  onClick,
}: {
  icon: string;
  name: string;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      className="app-action"
      onClick={onClick}
      disabled={!onClick}
    >
      <span aria-hidden="true"><ActionGlyph icon={icon} /></span>
      {name}
    </button>
  );
}
function Segment({
  items,
  selected,
  onSelect,
  onDetails,
}: {
  items: string[];
  selected: string;
  onSelect: (item: string) => void;
  onDetails?: () => void;
}) {
  return (
    <div className="segments">
      {onDetails && (
        <button
          type="button"
          className="chart-details"
          onClick={onDetails}
          aria-label="Открыть стоимость портфеля"
        >
          <svg aria-hidden="true" viewBox="0 0 16 16">
            <rect x="3.5" y="4" width="9" height="8" rx="1.5" />
            <path d="M4 7h8" />
          </svg>
        </button>
      )}
      {items.map((item) => (
        <button
          type="button"
          key={item}
          aria-pressed={selected === item}
          onClick={() => onSelect(item)}
        >
          {item}
        </button>
      ))}
    </div>
  );
}
function portfolioHistory(portfolio: DemoPortfolio | undefined, period: string) {
  const points = portfolio?.history ?? [];
  if (!points.length) return [];
  if (period === '2026') return points.filter(point => point.date.startsWith('2026-'));
  const sizes: Record<string, number> = { 'День': 2, 'Месяц': 30, '6 мес': 182, '12 мес': 365 };
  return sizes[period] ? points.slice(-sizes[period]) : points;
}

function ValueHistory({ points, empty }: { points: NonNullable<DemoPortfolio['history']>; empty: boolean }) {
  if (!points.length) return <div className="reference-chart reference-chart-empty" role="img"
    aria-label={empty ? 'Нет активов' : 'Нет истории оценки'}>{empty ? 'Нет активов' : 'Нет истории оценки'}</div>;
  const step = Math.max(1, Math.ceil(points.length / 30));
  const sample = points.filter((_, i) => (points.length - 1 - i) % step === 0);
  const maximum = Math.max(...points.map(p => p.valueRub));
  const dx = 320 / sample.length;
  return <svg className="reference-chart" viewBox="0 0 320 260" preserveAspectRatio="none" role="img"
    aria-label="История цены фиксированных учебных позиций, без учёта выплат">
    <path d="M0 40h320" stroke="#d5dbe2" strokeDasharray="2 2" />
    <text x="318" y="36" textAnchor="end">{rub(maximum)}</text>
    {sample.map(({ date, valueRub }, i) => {
      const height = maximum > 0 ? 216 * valueRub / maximum : 0;
      return <rect key={date} x={i * dx} y={257 - height} width={Math.max(1, dx - 2)} height={height} rx="2" fill="#78a9f6">
        <title>{date}: {rub(valueRub)}</title>
      </rect>;
    })}
  </svg>;
}

const structureGroups = ['Активы', 'Компании', 'Отрасли', 'Валюта'];
const allocationColors = ['#6cafff', '#b585fc', '#74d5ad', '#f4bd6a', '#f594b1', '#91bcef', '#e7dc83',
  '#67c8ca', '#e69770', '#a8d359', '#d2a4e8', '#bba48c', '#f4736c'];

export function ReferenceScreen({
  screen,
  go,
  back,
  account,
  setAccount,
  period,
  setPeriod,
  group,
  setGroup,
  stress,
  portfolio,
  portfolioStatus,
  retryPortfolio,
}: {
  screen: Exclude<Screen, "stress">;
  go: (screen: Screen) => void;
  back: () => void;
  account: string;
  setAccount: (account: string) => void;
  period: string;
  setPeriod: (period: string) => void;
  group: string;
  setGroup: (group: string) => void;
  stress: () => void;
  portfolio?: DemoPortfolio;
  portfolioStatus: 'loading' | 'ready' | 'error' | 'unsupported';
  retryPortfolio: () => void;
}) {
  const [ticker, setTicker] = useState('');
  const assetHeading = useRef<HTMLHeadingElement>(null);
  const origin = useRef<{ screen: Screen; id: string; top: number } | undefined>(undefined);
  useLayoutEffect(() => {
    const frame = requestAnimationFrame(() => {
      if (screen === 'asset' && origin.current) {
        assetHeading.current?.focus({ preventScroll: true });
      } else if (origin.current?.screen === screen) {
        const row = document.getElementById(origin.current.id);
        row?.focus({ preventScroll: true });
        row?.closest('main')?.scrollTo(0, origin.current.top);
        origin.current = undefined;
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [screen]);
  const holding = portfolio?.positions.find(item => item.ticker === ticker);
  const stock = holding ? rub(holding.valueRub) : '—';
  const empty = account === "ИИС";
  const balance = portfolio ? rub(portfolio.totalRub) : '—';
  const amount = empty ? "0 ₽" : balance;
  const status = portfolio ? `Учебный портфель · Оценка на ${portfolio.asOf.split('-').reverse().join('.')}`
    : portfolioStatus === 'loading' ? 'Загружаем учебный портфель…'
      : portfolioStatus === 'unsupported' ? 'В этом режиме состав портфеля не подключён.' : 'Учебный портфель недоступен.';
  const statusLine = <><small className="dim" role="status">{status}</small>
    {portfolioStatus === 'error' && <button type="button" className="link retry-portfolio" onClick={retryPortfolio}>Повторить загрузку</button>}</>;
  const rankedPositions = [...(portfolio?.positions ?? [])].sort((a, b) => b.valueRub - a.valueRub);
  const holdings = (screen === 'home' ? rankedPositions.slice(0, 3) : rankedPositions).map(item => {
    const id = `${screen}-position-${item.ticker}`;
    const company = instruments[item.ticker];
    return <Row key={item.ticker} id={id} icon={<InstrumentIcon ticker={item.ticker} />} title={company?.[0] ?? item.ticker}
      subtitle={company ? `${item.ticker} · ${company[1]}` : undefined}
      amount={rub(item.valueRub)} onClick={() => {
        origin.current = { screen, id, top: document.getElementById(id)?.closest('main')?.scrollTop ?? 0 };
        setTicker(item.ticker);
        go('asset');
      }} />;
  });
  const nav = (chip?: string) => (
    <div className="app-toolbar">
      <button
        type="button"
        aria-label="Назад"
        className="icon-button"
        onClick={back}
      >
        {screen === "value" ? "×" : <NavigationIcon />}
      </button>
      {chip && (
        <button
          type="button"
          className="account-chip"
          onClick={() => go("filter")}
        >
          {chip} ⌄
        </button>
      )}
    </div>
  );
  if (screen === "home")
    return (
      <>
        <div className="home-head">
          <span aria-hidden="true" className="home-gift">🎁</span>
          <span className="brand-shield">
            <Bolt />
          </span>
          <span className="home-bell" aria-hidden="true"><svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor">
            <path d="M12 2a7 7 0 0 1 7 7v5l2 3v2H3v-2l2-3V9a7 7 0 0 1 7-7zm-3 18h6a3 3 0 0 1-6 0z" />
          </svg></span>
        </div>
        <div className="app-search">
          <svg aria-hidden="true" viewBox="0 0 20 20"><circle cx="8" cy="8" r="5.1" /><path d="m12 12 4.5 4.5" /></svg>
          Бумага, инвестор, пост
          <svg aria-hidden="true" className="reference-mic" viewBox="0 0 20 20"><rect x="7.5" y="2" width="5" height="10" rx="2.5" fill="currentColor" stroke="none" /><path d="M5 8v2a5 5 0 0 0 10 0V8M10 15v3" /></svg>
        </div>
        <section className="app-card home-balance">
          <span className="home-currency" aria-hidden="true">$</span>
          <strong className="app-sum">{balance}</strong>
          {!portfolio && statusLine}
          <div className="app-actions four">
            <Action icon="+" name="Пополнить" />
            <Action icon="◷" name="Операции" />
            <Action
              icon="◕"
              name="Аналитика"
              onClick={() => {
                setAccount("Все счета");
                go("analytics");
              }}
            />
            <Action icon="★" name="Избранное" />
          </div>
        </section>
        <section className="app-card account-card">
          <button className="account-title" onClick={() => go("empty")}>
            <strong>0 ₽</strong>
            <small>ИИС ›</small>
          </button>
          <Row icon={<Currency />} title="Рубль" amount="0 ₽" />
        </section>
        <section className="app-card account-card">
          <button className="account-title" onClick={() => go("account")}>
            <strong>{balance}</strong>
            <small>Брокерский счёт ›</small>
          </button>
          {holdings}
          {portfolio && portfolio.positions.length > 3 && <button type="button" className="link" onClick={() => go('account')}>
            Все позиции ({portfolio.positions.length})
          </button>}
        </section>
        <section className="app-card">
          <h2>Хочу</h2>
          <Row
            icon={<span className="round-icon">◕</span>}
            title="Понять риск портфеля"
            subtitle="Открыть аналитику"
            onClick={() => {
              setAccount("Все счета");
              go("analytics");
            }}
          />
        </section>
      </>
    );
  if (screen === "account" || screen === "empty") {
    const hasAssets = screen === "account";
    return (
      <>
        <div className={`account-hero ${hasAssets ? "broker" : ""}`}>
          <div className="app-toolbar">
            <button
              type="button"
              aria-label="Назад"
              className="icon-button"
              onClick={back}
            >
              <NavigationIcon />
            </button>
            {hasAssets && (
              <button
                type="button"
                className="icon-button end"
                aria-label="Настройки счёта"
                onClick={() => go("settings")}
              >
                <NavigationIcon settings />
              </button>
            )}
          </div>
          <h1>{hasAssets ? "Брокерский счёт" : "ИИС"}</h1>
          <strong className="app-sum">{hasAssets ? balance : "0 ₽"}</strong>
          {hasAssets ? statusLine : <small className="dim">Демонстрационный счёт</small>}
          <div className="account-rule" />
          <div className="app-actions">
            <Action icon="◷" name="Операции" />
            <Action icon="+" name="Пополнить" />
            <Action
              icon="◕"
              name="Аналитика"
              onClick={() => {
                setAccount(hasAssets ? "Брокерский счёт" : "ИИС");
                go("analytics");
              }}
            />
          </div>
        </div>
        {hasAssets && (
          <section className="flat-block">
            <h2>{portfolio?.positions.every(item => item.type === 'share') ? 'Акции' : 'Позиции в портфеле'}</h2>
            {holdings}
          </section>
        )}
        {!hasAssets && <section className="flat-block">
          <h2>Валюта и металлы</h2>
          <Row icon={<Currency />} title="Рубль" amount="0 ₽" />
        </section>}
        {!hasAssets && (
          <section className="app-card">
            <h2>В портфеле пока нет активов</h2>
            <p className="dim">Это пустой демонстрационный счёт.</p>
          </section>
        )}
      </>
    );
  }
  if (screen === "asset" || screen === "consensus")
    return (
      <>
        <div className="asset-head">
          {nav()}
          {holding && <InstrumentIcon ticker={holding.ticker} />}
          <h1 ref={assetHeading} tabIndex={-1}>{holding?.type === 'bond'
            ? instruments[holding.ticker]?.[0] ?? holding.ticker : holding?.ticker ?? 'Позиция в портфеле'}</h1>
          <small>{holding?.type === 'bond' ? `${holding.ticker} · Облигации`
            : holding && instruments[holding.ticker] ? `${instruments[holding.ticker][0]} · ${instruments[holding.ticker][1]}` : 'Учебная позиция'}</small>
          <div className="market-tabs">
            {marketTabs.map((label) => (
              <span key={label}>{label}</span>
            ))}
          </div>
        </div>
        {screen === "asset" ? (
          <>
            <section className="flat-block">
              {holding?.type === 'bond' && <p>Условная стоимость позиции</p>}
              <strong className="app-sum">{stock}</strong>
              {holding?.type === 'bond' ? <p>Учебная оценка. Покрытие указано в условиях сценария.</p>
                : <p className="dim">Стоимость учебной позиции{portfolio ? ` на ${portfolio.asOf.split('-').reverse().join('.')}` : ''}.</p>}

            </section>
            <section className="app-card">
              <Row
                icon={<Coin />}
                title="Позиция в портфеле"
                subtitle="Брокерский счёт"
                amount={stock}
              />
            </section>
            <section className="app-card">
              <Row
                title="Консенсус-прогноз"
                subtitle="Нет данных для демонстрационной бумаги"
                onClick={() => go("consensus")}
              />
            </section>
          </>
        ) : (
          <>
            <h1>Прогнозы аналитиков</h1>
            <section className="app-card">
              <h2>Общий прогноз</h2>
              <p className="muted">Для демо-бумаги нет оценок аналитиков.</p>
              <div className="consensus-bar" aria-hidden="true">
                <i />
                <i />
                <i />
              </div>
            </section>
            <section className="app-card">
              <h2>Мнения аналитиков</h2>
              <p className="muted">Рыночные прогнозы в макете не подключены.</p>
            </section>
          </>
        )}
      </>
    );
  if (screen === "settings")
    return (
      <>
        {nav()}
        <h1>Настройки счёта</h1>
        <section className="app-card">
          {[
            "Пополнить",
            "Вывести",
            "Перевести активы",
            "Переименовать",
            "Отчёты",
          ].map((label) => (
            <Row
              key={label}
              title={label}
              icon={<span className="round-icon">≡</span>}
            />
          ))}
        </section>
        <p className="dim flat-block">Операции со счетами недоступны в демо.</p>
      </>
    );
  if (screen === "filter")
    return (
      <>
        {nav()}
        <h1>По каким счетам отобразить аналитику</h1>
        <section className="app-card">
          {["Все счета", "Брокерский счёт", "ИИС"].map((a) => (
            <label className="filter-row" key={a}>
              <span>{a}</span>
              <input
                type="radio"
                name="account"
                checked={a === account}
                onChange={() => setAccount(a)}
              />
            </label>
          ))}
        </section>
        <button className="primary apply-accounts" type="button" onClick={back}>
          Применить
        </button>
      </>
    );
  if (screen === "value")
    return (
      <>
        {nav()}
        <h1>Стоимость портфеля</h1>
        <section className="flat-block">
          <strong className="app-sum">{amount}</strong>
          <ValueHistory points={empty ? [] : portfolioHistory(portfolio, period)} empty={empty} />
          <Segment items={periods} selected={period} onSelect={setPeriod} />
        </section>
        <section className="flat-block">
          <h2>Открытые позиции</h2>
          <p className="dim">Данные на демонстрационном счёте</p>
          {!empty && holdings}
        </section>
      </>
    );
  const positions = portfolio?.positions ?? [];
  const chart = empty ? [] : portfolioHistory(portfolio, period);
  const variation = chart.length > 1 && chart[0].valueRub > 0 ? {
    sum: chart.at(-1)!.valueRub - chart[0].valueRub,
    ratio: chart.at(-1)!.valueRub / chart[0].valueRub - 1,
  } : undefined;
  const sectors = new Map<string, number>();
  for (const item of positions) {
    const sector = instruments[item.ticker]?.[1] ?? (item.type === 'etf' ? 'Прочие фонды' : 'Прочие отрасли');
    sectors.set(sector, (sectors.get(sector) ?? 0) + item.valueRub);
  }
  const structure: [string, number][] = group === 'Компании' ? positions.map(item => [item.ticker, item.valueRub])
    : group === 'Отрасли' ? [...sectors].sort((a, b) => b[1] - a[1])
    : group === 'Валюта' ? [['Оценка в рублях', portfolio?.totalRub ?? 0]]
    : ([['Акции', positions.filter(item => item.type === 'share').reduce((n, item) => n + item.valueRub, 0)],
      ['Фонды', positions.filter(item => item.type === 'etf').reduce((n, item) => n + item.valueRub, 0)],
      ['Облигации', positions.filter(item => item.type === 'bond').reduce((n, item) => n + item.valueRub, 0)]] as [string, number][])
      .filter(([, value]) => value > 0);
  const total = portfolio?.totalRub ?? 0;
  let offset = 0;
  const allocation = !empty && total > 0 ? structure.filter(([, value]) => value > 0).map(([label, value], i, rows) => {
    const ratio = value / total;
    const from = offset;
    offset += ratio * 100;
    return { label, ratio, color: allocationColors[i % allocationColors.length], from,
      to: i === rows.length - 1 ? 100 : offset };
  }) : [];
  const gradient = allocation.length ? `conic-gradient(${allocation.flatMap(row => {
    const gap = allocation.length > 1 ? Math.min(.13, (row.to - row.from) / 4) : 0;
    return gap > 0 ? [`#fff ${row.from}% ${row.from + gap}%`, `${row.color} ${row.from + gap}% ${row.to - gap}%`,
      `#fff ${row.to - gap}% ${row.to}%`] : [`${row.color} ${row.from}% ${row.to}%`];
  }).join(', ')})` : undefined;
  return (
    <>
      {nav(account)}
      <h1>Аналитика</h1>
      <section className="app-card portfolio-chart">
        <span className="rub-chip">₽</span>
        <strong>{amount}</strong>
        <p>Стоимость портфеля</p>
        <ValueHistory points={chart} empty={empty} />
        <Segment
          items={chartPeriods}
          selected={period}
          onSelect={setPeriod}
          onDetails={() => go("value")}
        />
        <p className="return-label">
          <span>Изменение оценки <span className="reference-info" title="Те же условные позиции; без дивидендов и операций">?</span></span>
          {variation ? <span className={variation.sum >= 0 ? 'positive' : 'negative'}>{rub(variation.sum)} · {pct(variation.ratio)}</span>
            : <span className="dim">Нет данных</span>}
        </p>
        <button className="app-secondary" onClick={() => go("value")}>
          Посмотреть все
        </button>
      </section>
      <section className="app-card reference-payouts">
        <span className="reference-info" aria-hidden="true">?</span>
        <h2>Будущие выплаты</h2>
        <p>Нет данных о выплатах</p>
        <div className="months">
          {months.map((m) => (
            <span key={m}>
              <i />
              {m}
            </span>
          ))}
        </div>
        <p className="dim payment-note">Календарь выплат не подключён</p>
        <button type="button" className="app-secondary" disabled>Все выплаты</button>
      </section>
      <section className="app-card">
        <h2>Структура портфеля</h2>
        <Segment
          items={structureGroups}
          selected={group}
          onSelect={setGroup}
        />
        <div className="portfolio-ring" style={{ backgroundImage: gradient }}>
          <div>
            <strong>{amount}</strong>
            <small>{empty ? 'Нет активов' : portfolio ? `${allocation.length} ${
              group === 'Компании' ? 'групп по компаниям' : group === 'Отрасли' ? 'отраслей' : group === 'Валюта' ? 'валюта' : 'класс активов'}` : 'Нет снимка'}</small>
          </div>
        </div>
        {!empty && portfolio && (
          <div className="structure-lines">
            {allocation.map(({ label, ratio, color }) => <div key={label}>
              <span>{label}</span><span className="allocation-track" aria-hidden="true"><i style={{ backgroundColor: color, width: `${ratio * 100}%` }} /></span><b>{pct(ratio)}</b>
            </div>)}
          </div>
        )}
        {!empty && portfolio && <button className="app-secondary" onClick={() => go('value')}>Посмотреть все</button>}
      </section>
      {!empty && <section className="app-card stress-entry">
        <h2>Риск портфеля</h2>
        <Row icon={<span className="round-icon risk-icon">◕</span>} title="Стресс-тест портфеля"
          subtitle="Оцените влияние событий на позиции" onClick={stress} />
      </section>}
    </>
  );
}
