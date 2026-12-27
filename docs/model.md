# Interpreting a stress report

[Project overview](../README.md) · [Report schema](../proto/result_delivery/v1/report.proto) · [Historical replay](research/rebalance-replay.md)

## What changed relative to what?

A shock changes a driver. A rebalance changes quantities. The portfolio comparison holds the model versions and input snapshot fixed, so the two questions can be asked separately.

| Question | Subtraction on date $t$ |
| --- | --- |
| What is the shock's effect on the original positions? | Stressed hold minus baseline hold |
| What is the effect of trading under stress? | Stressed rebalance minus stressed hold |
| What would the trade have cost or earned without the shock? | Baseline rebalance minus baseline hold |

The [synthetic allocation test](../services/simulation-service/tests/test_target_allocation.py) makes the distinction concrete. With 100 RUB initially and 1 RUB in fees, the same trade costs 1 RUB without the shock and improves the stressed outcome by 37 RUB:

| Test world | Hold | Rebalance | Rebalance minus hold |
| --- | ---: | ---: | ---: |
| Baseline | 100 RUB | 99 RUB | −1 RUB |
| Stress | 50 RUB | 87 RUB | +37 RUB |

The shock still costs the rebalanced allocation 12 RUB relative to its own baseline. The 37 RUB difference is not a profit.

A decision report has four value series, **not four independent market simulations**. The service runs the two market branches and values both allocations on each one. The same execution is used in both worlds. Other reports may contain only the original allocation or a narrower, non-portfolio metric.

### Portfolio effect and attribution

For baseline and stressed portfolio values $B_t$ and $S_t$ in RUB, [compare_branches](../services/simulation-service/src/t_simulation_service/result_delivery.py) computes

$$
\Delta_t = S_t - B_t, \qquad \Delta_t^{\%} = 100\,\Delta_t/B_t \quad (B_t > 0).
$$

The worst shortfall is the first minimum of the signed difference if it is negative. Otherwise there is no worst-loss date. Position contributions use that date, or the final date if there was no shortfall. Consequently the contribution bars need not sum to the **final** effect. At the attribution date, the sum of stressed minus baseline position values must match the portfolio difference (`math.fsum`, relative tolerance `1e-12`, absolute tolerance `1e-7` RUB).

**Coverage is part of the result.** A position count is not a value fraction. The service sets `end_base_value_share` to 1 only when no positions are excluded and all modeled end-date baseline marks are positive, finite and reconcile to the positive baseline total. An absent value is unknown, not zero. Neither complete coverage nor successful execution establishes that the economic response is correct.

## One trade before the shock

[Decision comparison](../services/simulation-service/src/t_simulation_service/decision.py) supports an explicit transfer between two instruments and a separate educational target profile. An explicit transfer takes precedence. The profile path requires the pinned portfolio identity and digest, ticker set, excluded count and common mark date. It does not infer optimal weights from future performance.

For the [target allocator](../services/simulation-service/src/t_simulation_service/target_allocation.py), let $q_i$ be initial shares, $p_i$ the common positive opening marks, $w_i$ the target weights as fractions and $f$ the fee rate. Opening wealth is $W=\sum_i q_i p_i$; desired shares are $Ww_i/p_i$. Weights including cash must sum to 10,000 basis points.

1. Sell only whole lots of excess shares. Net proceeds, not the initial portfolio value, fund purchases.
2. Reserve the cash target where possible. Scale requested buy lots by the available budget divided by fee-inclusive demand, capped at one. Round each scaled lot count down. There is no second pass to spend residual cash.
3. For final quantities $q'_i$ and residual cash $C$, check nonnegative holdings and cash and the self-financing identity:

$$
\sum_i q'_i p_i + C = W - f\sum_i |q'_i-q_i|p_i.
$$

The allocator uses Python `Fraction` for this check; reported values and path calculations use floating point. Fees are already paid from proceeds. Subtracting them again from daily portfolio values would double-count them. Rounding can leave a target unmet. The execution status `partial` for a traded target profile is distinct from a run's coverage status.

For example, the [allocation tests](../services/simulation-service/tests/test_target_allocation.py) check that changing the stress path does not change the pre-shock trade. This guards against one source of look-ahead; it does not prove that the profile itself was chosen out of sample. Execution does not model spreads, market impact, order queues, taxes or dividend reinvestment.

## Three different risk measures

- **Loss from initial value** compares the lowest observed value with starting wealth, floored at zero. It ignores later peaks. See the [Risk library](../services/risk/README.md).
- **Maximum drawdown** in each decision path is the largest percentage decline from its own running peak, including the pre-fee opening value. A path from 100 to 120 to 108 has zero loss from start but 10% drawdown.
- **Historical VaR** is a separate estimate for eligible five-point target-profile comparisons. It is not the worst stress difference, a forecast of the event or the largest possible loss.

### Historical simulation

`historical_var` aligns positive MOEX share closes across the covered tickers, verifies units and opening marks and excludes weekends. It uses overlapping pairs five common observations apart, discarding pairs more than ten calendar days apart. This is a weekday approximation, not an exchange calendar. For historical closes $P_{i,j}$, mark $p_i$ and allocation $a_i$ in shares, the joint loss sample is

$$
L_j(a)=-\sum_i a_i p_i\left(\frac{P_{i,j+5}}{P_{i,j}}-1\right).
$$

For at least 60 retained windows, take the element at one-based rank $\lceil0.95n\rceil$ of the sorted losses and floor it at zero. The same historical moves apply to both allocations. Cash has no modeled return and the post-trade VaR excludes the one-time fee. Missing or inadequate history means an unavailable estimate, not zero risk.

The windows overlap, so the sample count is not a count of independent observations. Historical co-movement can change, missing dates can bias the sample, and the estimator does not model the severity of losses beyond the quantile. The generic `calculate_var` helper takes a different input: an already prepared sample of nonnegative loss fractions.

## Data and interpretation limits

The [snapshot adapter](../services/market-data/engine_snapshot.py) separates observation day from publication availability. For date-only archive availability it uses midnight UTC on the following day. The [Engine](../services/simulation-engine/GUIDE.md) checks supplied timestamps; it cannot establish that the source really published that vintage at the stated time. Preserving a hash proves identity against a known digest, not publication history.

A tanker-flow change in barrels, a sensitivity per unit of lending exposure and a price change in RUB have different denominators. A further validated transmission model and covered holdings would be needed to convert the first two to portfolio effects. Illustrative parameter grids explore assumptions; they are not fitted probabilities. No scenario frequency or expected return follows from these reports.
