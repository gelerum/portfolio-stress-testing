"""E2. Why are MVP oil betas ~0? Compare estimation designs on the same window.

Calibration window: 2024-01-03 .. 2026-02-23 (strictly before the MVP start date).
Designs:
  D_lag   daily, Brent lagged by one day (≈ MVP convention)
  D_same  daily, same-date Brent
  Dimson  daily, sum of betas on Brent t-1, t, t+1 (non-synchronous trading fix)
  W       weekly Fri→Fri, same-date Brent
  W_rub   weekly, Brent in rubles (Brent × USD/RUB)
  W_2f    weekly, two factors: Brent + IMOEX (partial oil beta)
Also: USD/RUB weekly beta to Brent, and rolling 26-week beta stability.
"""

import sys
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import (TICKERS, SECTOR, fridays, grid, load_all, md_table, ols,  # noqa: E402
                 returns, run_summary, save_json, weekdays)

S = load_all()
START, END = date(2024, 1, 3), date(2026, 2, 23)
dd, wd = weekdays(START, END), fridays(START, END)
brent_d = returns(grid(S["BRENT"], dd))
brent_d_lag = returns(grid(S["BRENT"], dd, lag_days=1))
brent_w = returns(grid(S["BRENT"], wd))
fx_w = returns(grid(S["USDRUB"], wd))
brent_rub_w = (1 + brent_w) * (1 + fx_w) - 1
imoex_w = returns(grid(S["IMOEX"], wd))
mvp = run_summary()["calibration"]

def dimson(y, x):
    X = np.column_stack([np.roll(x, 1), x, np.roll(x, -1)])[1:-1]
    coef, se, r2, *_ = ols(y[1:-1], X)
    return coef[1:].sum(), r2

rows, out = [], {}
for t in TICKERS:
    pd_ = returns(grid(S[t], dd))
    pw = returns(grid(S[t], wd))
    b_lag = ols(pd_, brent_d_lag[:, None])
    b_same = ols(pd_, brent_d[:, None])
    b_dim, r2_dim = dimson(pd_, brent_d)
    w = ols(pw, brent_w[:, None])
    w_rub = ols(pw, brent_rub_w[:, None])
    w2 = ols(pw, np.column_stack([brent_w, imoex_w]))
    # rolling 26-week weekly beta
    roll = [ols(pw[i - 26:i], brent_w[i - 26:i, None])[0][1] for i in range(26, len(pw) + 1)]
    res = dict(sector=SECTOR[t], mvp=mvp[t]["beta_oil"],
               d_lag=b_lag[0][1], d_same=b_same[0][1], dimson=b_dim,
               w=w[0][1], w_t=w[0][1] / w[1][1], w_r2=w[2], w_rub=w_rub[0][1],
               w2_oil=w2[0][1], w2_mkt=w2[0][2], w2_r2=w2[2],
               roll_min=min(roll), roll_max=max(roll), roll_std=float(np.std(roll)),
               resid_w_std=float(np.std(w[3])))
    out[t] = res
    rows.append((t, res["sector"], res["mvp"], res["d_lag"], res["d_same"], res["dimson"],
                 res["w"], res["w_t"], res["w_r2"], res["w2_oil"], res["w2_mkt"],
                 f"[{res['roll_min']:+.2f};{res['roll_max']:+.2f}]"))

imoex = ols(imoex_w, brent_w[:, None])
fx = ols(fx_w, brent_w[:, None])
fx_d = ols(returns(grid(S["USDRUB"], dd)), brent_d_lag[:, None])
extra = dict(
    n_daily=len(dd) - 1, n_weekly=len(wd) - 1,
    imoex_weekly_beta=imoex[0][1], imoex_weekly_t=imoex[0][1] / imoex[1][1], imoex_r2=imoex[2],
    usdrub_weekly_beta=fx[0][1], usdrub_weekly_t=fx[0][1] / fx[1][1],
    usdrub_daily_lag_beta=fx_d[0][1],
    corr_brent_daily_same_vs_lag=float(np.corrcoef(brent_d, brent_d_lag)[0, 1]),
)
save_json("e2_betas.json", {"tickers": out, "extra": extra})

print(f"E2. Бета к Brent, окно {START}..{END}: {extra['n_daily']} дн., {extra['n_weekly']} нед.")
print(md_table(["тикер", "сектор", "MVP", "D lag", "D same", "Dimson", "W", "t(W)", "R²(W)",
                "W2f oil", "W2f IMOEX", "rolling 26w"], rows))
print()
for k, v in extra.items():
    print(f"{k:32s} {v:+.3f}" if isinstance(v, float) else f"{k:32s} {v}")
