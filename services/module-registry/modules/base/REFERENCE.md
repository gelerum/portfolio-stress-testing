# Economic and resource modules

The [machine-readable catalog](../catalog.json) lists versions, digests, fields, contributions and checks. `definition.inputs` names prepared observations and `definition.outputs` contains Engine expressions. The sources below describe data definitions for preparing snapshots, **not** a claim that every provider has a live loader. [Registry](../README.md) decides whether a particular version may execute.

## Direct conditional calculations

- `equity_shock_leader@1` reprices SBER, `equity_shock_followers@1` covers NLMK and YDEX, and `equity_price_level@1` covers NLMK, SBER, T and YDEX. Each multiplies an opening mark by a supplied factor. Do not combine modules that write the same output. None predicts that factor.
- `lending_rate_sensitivity@1` multiplies a fixed balance by a signed annual rate change (`−0.01` means minus one percentage point). The result is a gross interest-income change, not profit or equity value.
- `transit@1` reads `eia.hormuz_oil_flow` one day before the start and returns zero when `closed=true`. The scenario sets the closure interval. The result is in million barrels/day.

## Price and volume definitions

Module names in the table omit the `base_` prefix. Match commodity form, geography, date and unit before using a volume to explain a price. USGS `W` means withheld, not zero. Keep unallocated country groups separate.

| Commodity | Price reference | Physical measure |
| --- | --- | --- |
| Electricity | `electricity_price`: regional wholesale day-ahead USD/MWh. [ENTSO-E](https://transparency.entsoe.eu/), [JEPX](https://www.jepx.jp/electricpower/market-data/spot/), [IEX](https://www.iexindia.com/market-data/day-ahead-market/market-snapshot), [PJM](https://dataminer2.pjm.com/feed/da_hrl_lmps/definition), [CENACE](https://www.cenace.gob.mx/Paginas/SIM/Reportes/PreEnerServConMDA.aspx) | `electricity_generation`: annual TWh summed across countries, [Ember](https://ember-energy.org/data/yearly-electricity-data/). |
| Oil | `brent`: monthly USD/barrel, [World Bank Pink Sheet](https://www.worldbank.org/en/research/commodity-markets). Supplies `base_brent_usd`. | `crude_oil_production`: [EIA crude including lease condensate](https://www.eia.gov/international/data/world). Multiply annual average thousand barrels/day by days in year and divide by 1,000 for million barrels/year. |
| Gold and silver | `gold`, `silver`: monthly USD/troy ounce, Pink Sheet. | `mined_gold`, `mined_silver`: tonnes of metal/year, [BGS](https://www.bgs.ac.uk/mineralsuk/statistics/world-mineral-statistics/). |
| Rare earths | `rare_earth_prices`: separate annual USD/kg prices for at least 99.5% pure Nd₂O₃ and Dy₂O₃. | `rare_earth_mine_output`: tonnes of oxide equivalent/year, [USGS](https://pubs.usgs.gov/periodicals/mcs2025/mcs2025-rare-earths.pdf). Do not arbitrarily allocate Other countries. |
| Food | `food_index`: nominal monthly [FAO index](https://www.fao.org/worldfoodsituation/foodpricesindex/en/), 2014–2016 = 100. | `cereal_harvest`: primary cereals in tonnes/year, [FAOSTAT QCL](https://www.fao.org/faostat/en/#data/QCL). Only part of the food basket. |
| Coffee | `coffee_price`: [ICO composite indicator](https://ico.org/resources/public-market-information/), US cents/lb. | `coffee_harvest`: green coffee in tonnes/year, FAOSTAT QCL, including remaining regions. |
| Platinum and palladium | `platinum_price`, `palladium_price`: separate annual USD/troy ounce prices, [USGS](https://pubs.usgs.gov/periodicals/mcs2026/mcs2026-platinum-group.pdf). | `mined_platinum`, `mined_palladium`: corresponding metal columns, kg divided by 1,000 for tonnes/year. |
| Lithium | `lithium_price`: annual US contract price per tonne of battery-grade lithium carbonate. | `mined_lithium`: tonnes of **contained lithium** per year, [USGS](https://pubs.usgs.gov/periodicals/mcs2026/mcs2026-lithium.pdf). |
| Coal | `coal_price`: Australian thermal coal, USD/tonne, Pink Sheet. | `coal_production`: all grades, annual million tonnes converted to tonnes, [Energy Institute](https://energyinst.org/statistical-review/resources-and-data-downloads). |
| Steel | `steel_price`: monthly [LME HRC FOB China (Argus) final settlement](https://www.lme.com/market-data/reports-and-data/historical-data-for-cash-settled-futures), USD/tonne. | `crude_steel_production`: tonnes/year by country, [World Steel Association](https://worldsteel.org/data/steel-data-viewer/). |
| Nickel | `nickel_price`: monthly USD/tonne, Pink Sheet. | `mined_nickel`: tonnes of contained nickel/year, [USGS](https://pubs.usgs.gov/periodicals/mcs2026/mcs2026-nickel.pdf). |
| Timber | `timber_price`: monthly Logs, Africa, USD/m³, Pink Sheet. | `industrial_roundwood`: annual m³, [FAOSTAT Forestry](https://data.fao.org/catalog/iso/0f95f45b-029f-46dc-b3cd-49bed7690ca9). |
| Wheat | `wheat_price`: monthly US hard red winter wheat, USD/tonne, Pink Sheet. | `wheat_harvest`: tonnes/year, FAOSTAT QCL. Already included in cereals. |

## Regional statistics and preparation

- `base_military_spending`: calendar-year expenditure, including operations and procurement. Aggregate countries and convert millions to current USD from [SIPRI](https://www.sipri.org/databases/milex).
- `base_nominal_gdp`: annual current USD, [WDI NY.GDP.MKTP.CD](https://data.worldbank.org/indicator/NY.GDP.MKTP.CD). Match the expenditure year and country universe.
- `base_mean_monthly_earnings`: gross employee earnings, converted at annual average exchange rates and weighted by covered employees. See [ILOSTAT](https://ilostat.ilo.org/topics/wages/) and [WDI exchange rates](https://data.worldbank.org/indicator/PA.NUS.FCRF).
- `base_crude_death_rate`: 1,000 times total annual deaths divided by combined midyear population. Use the same year, convert source scales to persons and select estimates from [UN World Population Prospects](https://population.un.org/wpp/).

Use disjoint [UN M49](https://unstats.un.org/unsd/methodology/m49/) groups: `europe_ex_russia` (150 excluding 643), `asia` (142), `americas` (019), `africa` (002) and `russia` (643). `other_regions` covers the remainder, including Oceania. Count countries once. Rebuild means and rates from weights, numerators and denominators rather than subtracting averages. Earlier fixtures retain `europe` and coffee `rest` identifiers.

Prepare `asof.*` values for the day before simulation. Use one published reporting year across annual aggregates and record release identity, coverage and availability. For regional electricity, weight day-ahead prices by purchases in the same intervals. Prices may be negative. Additional references: [Russian market operator](https://www.so-ups.ru/functioning/markets/) and [Southern African Power Pool](https://www.sapp.co.zw/market-reports).

## Output-to-price assumptions

`<commodity>_output_change_<region>` is relative to the **same annual baseline** on each active day. A value of `−0.25` reduces that region's output by 25%; it does not compound daily. Coffee v1/v2 use a positive `coffee_loss_fraction_<region>` for a loss instead.

For regional volumes $Q_i$ and relative changes $d_i$, the world supply change is $g=\sum_i Q_i d_i/\sum_i Q_i$. Include the residual region in the denominator. The linear commodity models use $P=P_0\max(0,1-kg)$ for a supplied sensitivity $k$. This is an assumption, not a fitted coefficient.

- Gold, silver, platinum, palladium, lithium, nickel and coal use changes in world mine output. Steel links crude steel to HRC; timber links industrial roundwood to African log prices. These are proxies.
- Rare earths use separate oxide sensitivities to one aggregate. An oxide-specific shock needs its own production data. Wheat affects HRW; cereals proxy the FAO food basket. Scale a wheat-only shock by its cereal share before using that aggregate.
- `base_oil_supply_impact` converts annual volumes to million barrels/day using 365 or 366 days. It supplies `world_baseline_supply` and a change to `available_oil_supply`. The [Brent formula](../../../review-agent/scenarios/HORMUZ.en.md) requires positive supply. Avoid counting the same disruption as both production and transit loss. Use `closure_active=false` without a transport shock.
- `base_electricity_supply_impact` applies a regional price change equal to minus the local generation change in TWh/year times the regional coefficient in USD/MWh per TWh/year.

Newer regional contracts limit nonzero volumes to `1e-9`–`1e18`, relative changes to −1 through +100 with minimum nonzero magnitude `1e-9`, and nonzero sensitivities to `1e-9`–`1e6`. Zero is permitted. Mortality v4 uses 1 to 20,000,000,000 persons for positive counts; spending-share v4 uses `0.01`–`1e20` USD/year for positive amounts. Both permit zero numerators. These are numerical domains for binary64 calculations, not confidence intervals. Check the exact YAML version.

## Reproduce a synthetic chain

Declare outputs as `fields`, not duplicate drivers. For nickel, regional changes and `nickel_usd_per_t_sensitivity` are inputs; `nickel_usd_per_t_change` has one producer. Inspect the [nickel](../../../review-agent/scenarios/base-nickel-supply-impact/v1/suite.json), [oil and transit](../../../review-agent/scenarios/base-oil-supply-impact/v1/suite.json) and [electricity](../../../review-agent/scenarios/base-electricity-supply-impact/v1/suite.json) suites for pinned inputs and dependencies.

From `services/review-agent`:

```bash
uv run --locked python scenario_runner.py ../module-registry/modules/base/base_nickel_supply_impact.v1.yaml scenarios/base-nickel-supply-impact/v1/suite.json
uv run --locked python scenario_runner.py ../module-registry/modules/base/base_coffee_price.v1.yaml scenarios/base-coffee-chain/v2/suite.json
```

[Coffee v1](../../../review-agent/scenarios/base-coffee-chain/v1/suite.json) removes 10% of 6 million tonnes in the Americas from a world total of 10 million. At sensitivity two, a 6% shortfall raises the synthetic price from 200 to 224 cents/lb. [Coffee v2](../../../review-agent/scenarios/base-coffee-chain/v2/suite.json) removes 25% of 800,000 tonnes in Africa: a 2% global shortfall raises the price to 208. See also the spending-share chains [v1](../../../review-agent/scenarios/base-military-chain/v1/suite.json) and [v2](../../../review-agent/scenarios/base-military-chain/v2/suite.json).
