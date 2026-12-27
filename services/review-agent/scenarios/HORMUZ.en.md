# Hormuz stress scenario

The Hormuz fixtures connect [shared calculation modules](../../module-registry/modules/base/REFERENCE.md) through scenario drivers and a frozen market snapshot. `oil_price` takes a supply ratio; it does not infer a closure from news. The full-closure mechanism below is distinct from a partial loss of insured tanker traffic.

## Transmission mechanism

| Module | Calculation |
| --- | --- |
| `oil_supply` | Set transit to zero during closure. Subtract lost flow net of compensation from world supply. The original fixture assumes no extra compensation. |
| `oil_price` | For positive demand elasticity $e$ and supply ratio $s$, set Brent to $P=P_0s^{-1/e}$ and compute its change from the prior calendar day. |
| `oil_demand` | Compute $D=D_0(P/P_0)^{-e}$ from baseline consumption and the price ratio. |
| `asset_response` | On a valuation session, use the fitted intercept plus oil sensitivity times the Brent return since the previous valuation. SBMM uses a mean session return and zero Brent exposure. |
| `portfolio` | Value fixed quantities in RUB and compute daily and cumulative P&L by holding and in aggregate. |

These are conditional assumptions. In particular, substituting the price formula into the demand equation gives $D/D_0=s$ in exact arithmetic. The modeled demand response is not an independent empirical check of the supply shock.

The [archived MVP scenario](../../../legacy/research_v2/core/scenarios/hormuz_mvp.json) uses 13 explicitly named instruments. Their scalar fields are reflected in the corresponding asset and portfolio modules. Changing the universe requires compatible definitions. Purchase cost, actual future prices and legacy input loaders are not part of this fixture.

## Assemble the specification

- Resolve exact module references through Registry and place each `definition` under `modules.<id>`. The Engine orders computations by dependencies, not file order. A representative fixture family uses `oil_supply@1`, `oil_price@5`, `oil_demand@3`, `asset_response@2` and `portfolio@3`. Other suites pin different dependencies; check the selected `suite.json`, not a presumed latest version.
- The initial valuation is not a repricing step. List subsequent valuation dates in `timeline.sessions`. Keep `closure_active` false in the baseline and override its calendar interval, including weekends, only under stress.
- Supply world baseline production and consumption, Brent, positive elasticity, `quantity_<ticker>` and `starting_asset_price_<ticker>` as constant drivers. Prepare marks at the same cutoff as the snapshot. The Engine cannot verify the provenance of manually supplied constants.
- Use `mode: baseline` with `base: {op: current, name: world_baseline_supply}` for `available_oil_supply`. Apply the absolute loss against that base each day, not recursively against yesterday's reduced supply.
- Mark `valuation_sequence`, `last_traded_brent_usd` and `asset_price_<ticker>` as session-only. Carry the last traded Brent mark across closed dates. The next session uses the previous **valuation** mark, not yesterday's calendar price. Outside a session, `valuation_step` is false and the applied stock return is zero.
- Initialize `valuation_sequence` with `[0]`, both Brent fields with baseline Brent and each asset price with its starting mark. Portfolio v1 and v2 also need initial `portfolio_rub`. For later versions check the suite's `additional_fields` and lag requirements.

Flows and demand use `million_bbl/day`, Brent uses `USD/bbl`, asset prices use `RUB/share`, quantities use `share` and values and P&L use `RUB`. Returns, ratios, elasticity and the sequence counter are dimensionless. Closure and valuation flags are Boolean. Require positive prices, supply, supply ratio and elasticity, nonnegative flows and demand, and stock returns strictly above −100%. A closure-only ratio cap of one would exclude positive supply shocks.

## Snapshot and training data

Match module inputs to `observed` fields and exact `dataset` identities in `snapshot.series`. For `hormuz_flow`, lag one refers to the day before the start. If a quarterly publication is carried forward, record its period and revision and label it a baseline assumption, not a measured daily flow. Every observation must predate the start and be available at the cutoff. The start day's closing price is not available at midnight.

For the historical equity fit, use dates from 2024-01-01 inclusive to the simulation start exclusive. A start of 2026-02-24 admits observations only through 2026-02-23, subject to publication time. This fixture fits once per run and does not train on simulated prices.

1. Compute `train_asset_<ticker>` as the ratio of successive MOEX closes minus one.
2. For `train_brent_<ticker>`, take the last eligible Brent spot strictly before each boundary session. If no new Brent mark intervenes, omit both returns. Date the pair at the later session. Derived availability cannot precede any input's availability.
3. Require exact date alignment and at least 30 pairs per equity. SBMM needs only its own return series and at least one observation. Insufficient data, misalignment or a degenerate fit prevents execution.

The optional legacy archive under `legacy/research_v2/core/snapshots/2026-11-20` is not shipped with Git. Raw closes require [snapshot preparation](../../market-data/README.md), not a direct format substitution.

## Why fixture versions matter

Older v1 dependency suites pin Brent v4; later suites exercise Brent v5. The asset-response v3 suite adds range and small-previous-mark cases for `asset_response@6`. The selected deployment's Registry, not this guide, determines admission.

- Brent v5 limits base price to `1e-6`–`1e6` USD/barrel, supply ratio to `0.01`–`100`, elasticity to `0.1`–`10` and previous price to `1e-27`–`1e27`. Demand v3 limits both prices to `1e-6`–`1e6` and baseline consumption to `1e-9`–`1e6` million barrels/day. Portfolio v2/v3 bound absolute quantities at `1e12` and prices at `1e-9`–`1e12` RUB/share.
- Brent v1 can overflow in an intermediate power. V2 combines the scales in log space but can introduce spurious small returns. V3 uses direct multiplication when the log multiplier is at most 700. V4 differences prices before dividing by the previous mark. Demand v2 differences logarithms and handles equal prices directly; near-equal logs can still round together.
- Portfolio v4 uses `fsum` on signed position changes. [Portfolio suite v5](hormuz-portfolio/v5/suite.json) checks that cancelling contributions of ±10²³ RUB preserve a 1 RUB residual. Portfolio v5 also sums current and starting values directly with `fsum`. [Suite v6](hormuz-portfolio/v6/suite.json) adds a rounding-correction regression. These checks cover specific numerical cases, not arbitrary precision.
