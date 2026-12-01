import { useLayoutEffect, useRef, type ReactNode } from "react";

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
const balance = "12 480,00 ₽";
const stock = "11 960,00 ₽";
const cash = "520,00 ₽";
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
    <div className="phone-stage" ref={stageRef}>
      <div className={`phone${home ? " phone-home" : ""}`} ref={phoneRef}>
        <div className="phone-display">
          <div className="android-status" aria-hidden="true">
            <span>12:34</span>
            <i />
            <span>◢ ▰</span>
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
    <svg aria-hidden="true" width="21" height="21" viewBox="0 0 24 24">
      <path fill="currentColor" d="M3 3h18v8c0 5-4 8-9 10-5-2-9-5-9-10V3Z" />
      <path fill="#171717" d="M7 7h10v2h-4v6h-2V9H7z" />
    </svg>
  );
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
  onClick,
}: {
  icon?: ReactNode;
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
    <button type="button" className="app-row" onClick={onClick}>
      {children}
    </button>
  ) : (
    <div className="app-row">{children}</div>
  );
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
      <span aria-hidden="true">{icon}</span>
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
function DemoChart({
  empty,
  period,
  expanded = false,
}: {
  empty: boolean;
  period: string;
  expanded?: boolean;
}) {
  const bottom = expanded ? 246 : 185;
  const top = expanded ? 33 : 16;
  const rise =
    {
      День: 40,
      Месяц: 24,
      "6 мес": 34,
      "12 мес": 45,
      "2026": 56,
      "Всё время": 29,
    }[period] ?? 24;
  return (
    <svg
      className="demo-chart"
      viewBox={`0 0 336 ${bottom + 21}`}
      role="img"
      aria-label="Иллюстрация стоимости демонстрационного портфеля, не рыночные данные"
    >
      <path
        d={`M43 ${top}V${bottom}M5 ${bottom - 6}H329`}
        fill="none"
        stroke="#4a4a4c"
        strokeDasharray="2 2"
      />
      <text x="48" y={top - 3}>
        {period === "День" ? "Сегодня" : "Ноябрь"}
      </text>
      <text x="327" y={bottom - 12} textAnchor="end">
        {empty ? "0 ₽" : "12 480 ₽"}
      </text>
      {!empty && (
        <>
          <path
            d={`M6 ${bottom}H327`}
            stroke="#414145"
            strokeWidth="6"
            strokeDasharray="8 3"
          />
          <path
            d={`M326 ${bottom}V${rise + (expanded ? 38 : 0)}`}
            stroke="#6ca8ff"
            strokeWidth="6"
            strokeLinecap="round"
          />
        </>
      )}
    </svg>
  );
}
const structures: Record<string, [string, string, string]> = {
  Активы: ["Акции", "Валюта и металлы", "95,8%"],
  Компании: ["Демо-акция", "Остальное", "95,8%"],
  Отрасли: ["Нефть и газ", "Валюта", "95,8%"],
  Валюта: ["Рубли", "Другие валюты", "100%"],
};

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
}) {
  const empty = account === "ИИС";
  const amount = empty ? "0 ₽" : balance;
  const nav = (chip?: string) => (
    <div className="app-toolbar">
      <button
        type="button"
        aria-label="Назад"
        className="icon-button"
        onClick={back}
      >
        {screen === "value" ? "×" : "‹"}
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
          <span aria-hidden="true">♙</span>
          <span className="brand-shield">
            <Bolt />
          </span>
          <span className="demo-label">Демо</span>
        </div>
        <div className="app-search">⌕ &nbsp; Бумага, инвестор, пост</div>
        <section className="app-card home-balance">
          <strong className="app-sum">{balance}</strong>
          <small className="dim">Демонстрационный портфель</small>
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
          <Row
            icon={<Coin />}
            title="Демо-акция"
            subtitle="Демонстрационные данные"
            amount={stock}
            onClick={() => go("asset")}
          />
          <Row icon={<Currency />} title="Рубль" amount={cash} />
          <div className="holding-hint">
            <span className="round-icon" aria-hidden="true">
              ↗
            </span>
            <span>Откройте актив, чтобы посмотреть подробности</span>
          </div>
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
              ‹
            </button>
            {hasAssets && (
              <button
                type="button"
                className="icon-button end"
                aria-label="Настройки счёта"
                onClick={() => go("settings")}
              >
                ⚙
              </button>
            )}
          </div>
          <h1>{hasAssets ? "Брокерский счёт" : "ИИС"}</h1>
          <strong className="app-sum">{hasAssets ? balance : "0 ₽"}</strong>
          <small className="dim">Демонстрационный счёт</small>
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
            <h2>Акции</h2>
            <Row
              icon={<Coin />}
              title="Демо-акция"
              subtitle="Демонстрационные данные"
              amount={stock}
              onClick={() => go("asset")}
            />
          </section>
        )}
        <section className="flat-block">
          <h2>Валюта и металлы</h2>
          <Row
            icon={<Currency />}
            title="Рубль"
            amount={hasAssets ? cash : "0 ₽"}
          />
        </section>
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
          <h1>Демо-акция</h1>
          <small>Демонстрационная бумага</small>
          <div className="market-tabs">
            {marketTabs.map((label) => (
              <span key={label}>{label}</span>
            ))}
          </div>
        </div>
        {screen === "asset" ? (
          <>
            <section className="flat-block">
              <strong className="app-sum">{stock}</strong>
              <svg
                className="demo-chart"
                viewBox="0 0 336 206"
                role="img"
                aria-label="Иллюстрация свечного графика, не рыночные данные"
              >
                {[30, 75, 120, 165].map((y) => (
                  <path key={y} d={`M0 ${y}h336`} stroke="#2c2c2d" />
                ))}
                {[
                  42, 34, 61, 56, 67, 95, 86, 119, 112, 104, 135, 124, 156, 145,
                  155, 163,
                ].map((y, i, values) => {
                  const previous = values[i - 1] ?? 49,
                    x = 7 + i * 21,
                    color = y > previous ? "#ff675e" : "#46ca68";
                  return (
                    <g key={x} stroke={color} fill={color}>
                      <path
                        d={`M${x} ${Math.min(y, previous) - 6}V${Math.max(y, previous) + 7}`}
                      />
                      <rect
                        x={x - 3}
                        y={Math.min(y, previous)}
                        width="6"
                        height={Math.abs(y - previous)}
                      />
                    </g>
                  );
                })}
              </svg>
              <Segment items={periods} selected={period} onSelect={setPeriod} />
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
          <DemoChart empty={empty} period={period} />
          <Segment items={periods} selected={period} onSelect={setPeriod} />
        </section>
        <section className="flat-block">
          <h2>Открытые позиции</h2>
          <p className="dim">Данные на демонстрационном счёте</p>
          {!empty && <Row icon={<Coin />} title="Демо-акция" amount={stock} />}
        </section>
      </>
    );
  const [kind1, kind2, share] = structures[group];
  return (
    <>
      {nav(account)}
      <h1>Аналитика</h1>
      <section className="app-card portfolio-chart">
        <span className="rub-chip">₽</span>
        <strong>{amount}</strong>
        <p>Стоимость портфеля</p>
        <DemoChart empty={empty} period={period} expanded />
        <Segment
          items={chartPeriods}
          selected={period}
          onSelect={setPeriod}
          onDetails={() => go("value")}
        />
        <p className="return-label">
          <span>Общий доход</span>
          <span className="dim">Нет данных</span>
        </p>
        <button className="app-secondary" onClick={() => go("value")}>
          Посмотреть все
        </button>
      </section>
      {!empty && (
        <section className="app-card stress-entry">
          <h2>Риск портфеля</h2>
          <Row
            icon={<span className="round-icon risk-icon">◕</span>}
            title="Стресс-тест портфеля"
            subtitle="Откройте сценарии для отдельного портфеля"
            onClick={stress}
          />
        </section>
      )}
      <section className="app-card">
        <h2>Будущие выплаты</h2>
        <div className="months">
          {months.map((m) => (
            <span key={m}>
              <i />
              {m}
            </span>
          ))}
        </div>
        <p className="dim payment-note">На демо-счёте нет будущих выплат</p>
      </section>
      <section className="app-card">
        <h2>Структура портфеля</h2>
        <Segment
          items={Object.keys(structures)}
          selected={group}
          onSelect={setGroup}
        />
        <div className={`portfolio-ring ${empty ? "empty-ring" : ""}`}>
          <div>
            <strong>{amount}</strong>
            <small>{empty ? "Нет активов" : "2 актива"}</small>
          </div>
        </div>
        {!empty && (
          <div className="structure-lines">
            <div>
              <span>{kind1}</span>
              <i style={{ width: share.replace(",", ".") }} />
              <b>{share}</b>
            </div>
            <div>
              <span>{kind2}</span>
              <i className="violet" />
              <b>{group === "Валюта" ? "0%" : "4,2%"}</b>
            </div>
          </div>
        )}
      </section>
    </>
  );
}
