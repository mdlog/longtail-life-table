# Long Tail life table

**How long do Solana launchpad tokens keep real liquidity?**

Of every token launched on a Solana launchpad, what share still has real
liquidity 7 and 30 days later, by launchpad, and what ended the rest: the
liquidity being removed, or trading stopping. One citable number per launchpad,
with its interval and sample size, rebuilt every day from stored CoinGecko API
responses.

Entry for the Analytics, Data & Media track of the Long Tail hackathon
(CoinGecko × Superteam). **Data by CoinGecko API.**

## Status

Page: <https://mdlog.github.io/longtail-life-table/>. The definitions and
tests were committed before any outcome data existed
([METHODS.md](METHODS.md)); every later change is a dated amendment that says
why it was made. Everything between the two markers below is rewritten by the
daily run from `results/results.json` and `checks/register.json`, so it always
matches the page.

<!-- status:start: written by `longtail readme` from results/results.json and checks/register.json; edits here are overwritten -->

**Snapshot: 2026-12-11 01:49 UTC.** One more round of data, the last, is pulled on 2026-12-15; the numbers below are rebuilt from what is stored until then.

> No launchpad has been followed for 7 days yet. Of every pump.fun launch, none sampled still had real liquidity after 30 days (at most 0.14%).

Alive a week after launch, per 10,000 launches: at least $5,000 of real liquidity and a trade in the last 24 hours (95% interval in brackets).

| | Launches analysed | Alive after 7 days |
|---|---|---|
| Bags | 680 | not yet followed that long |
| Letsbonk | 321 | not yet followed that long |
| Meteora DBC | 8,378 | not yet followed that long |
| pump.fun | 12,125 | not yet followed that long |
| Raydium LaunchLab | 2,102 | not yet followed that long |
| Stonk.fun | 2,037 | not yet followed that long |
| Other launchpads | 121 | not yet followed that long |
| **All launchpads together** | 25,764 | not yet followed that long |
| **Every pump.fun launch, counted on Solana** | 11,841 | 2.0 in 10,000 (0.5 to 6.7) |

Every pump.fun launch, after 30 days: none (95% bound: at most 14 in 10,000).

**Against the obvious recipe.** Call a token alive today when the total pool reserve CoinGecko reports for it is at least $5,000 and it traded in the last 24 hours. On the same tokens that gives 6.4 alive in 10,000; counting only money that can be taken out of the pools gives 3.4.

| | Tokens | Obvious recipe, per 10,000 | This study, per 10,000 | Ratio |
|---|---|---|---|---|
| Bags | 680 | 59 (23 to 150) | 0 (0 to 56) | this study counts none |
| Letsbonk | 321 | 0 (0 to 118) | 0 (0 to 118) | this study counts none |
| Meteora DBC | 8,378 | 37 (26 to 53) | 12 (6.2 to 22) | 3.2× |
| Other launchpads | 121 | 661 (339 to 1,251) | 0 (0 to 308) | this study counts none |
| pump.fun | 12,125 | 3.6 (1.4 to 9.3) | 2.7 (0.9 to 7.9) | 1.4× |
| Raydium LaunchLab | 2,102 | 62 (36 to 106) | 29 (13 to 62) | 2.2× |
| Stonk.fun | 2,037 | 25 (10 to 57) | 20 (7.6 to 50) | 1.2× |
| **All** | 25,764 | 6.4 (3.2 to 13) | 3.4 (1.4 to 8.5) | 1.9× |

**Checks.** None is marked by the people who built this; a failed check is listed as failed.

| | Check | State | Evidence |
|---|---|---|---|
| a | Launches counted on-chain against CoinGecko's count | passed | [`checks/6a_coverage.json`](checks/6a_coverage.json) |
| b | 50 random tokens verified by transaction signature | failed | [`checks/6b_handcheck.json`](checks/6b_handcheck.json) |
| c | Headline recomputed from Dune's decoded Solana tables | not run |  |
| d | A planted survival rate recovered from simulated data | passed | [`checks/6d_simulation.json`](checks/6d_simulation.json) |
| e | A prediction committed in advance, scored on 15 December | pending | [`checks/6e_prediction.json`](checks/6e_prediction.json) |
| f | Every number rebuilt from the frozen snapshot on a clean machine | passed | [run](https://github.com/mdlog/longtail-life-table/actions/runs/49114140968) |
| g | Bonding curves re-read on-chain at fixed ages | running |  |

<!-- status:end -->

## What it measures

The unit is the token, not the pool: moving from a bonding curve to a DEX pool
is not a death.

- **Real liquidity** is the dollar value of the outside money actually in the
  token's pools (SOL, stablecoins, other independent assets). The token's own
  side and a bonding curve's virtual reserves do not count. It is rebuilt from
  every trade and every deposit or withdrawal, never read from a reserve total.
- **Alive**: at least $5,000 of real liquidity and a trade not flagged as
  anomalous in the last 24 hours.
- **Ended**: not alive at the snapshot and never alive again before it. Tokens
  still alive are right-censored, so young tokens are never counted as having
  passed or failed a mark they have not reached.
- **Causes**: never reached the floor; sold down; liquidity pulled; liquidity
  gone with the cause not visible in the data; trading stopped.

Estimates are Kaplan-Meier curves per launchpad with 95% intervals, a log-rank
test between launchpads (Holm-corrected), and Aalen-Johansen cumulative
incidence by cause, all in `lifelines`. The whole analysis is rerun over 24
definitions (floor $1k/$5k/$10k/$50k × silence window 24 h/72 h/7 d × flagged
trades in or out). Two launchpads are called different only if they differ
under all of them. Full definitions, and every change made since with its date
and reason: [METHODS.md](METHODS.md).

## Setup

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                       # installs the locked dependencies
cp .env.example .env          # then put the CoinGecko key in COINGECKO_API_KEY
uv run pytest                 # the tests, no key needed
```

Without a key, everything that does not fetch works:

```bash
uv run python scripts/rehearse.py /tmp/rehearsal   # whole pipeline on simulated tokens
uv run longtail check-sim                          # check (d): planted survival rates recovered
uv run longtail site --out site                    # build the page from what exists
```

With the Analyst key:

```bash
uv run longtail probe         # what the API can and cannot do; writes probe/probe.json
uv run longtail plan --start 2026-11-01 --end 2026-12-13 --launchpads pump-fun,meteora-dbc,raydium-launchlab --per-day pump-fun=800
uv run longtail pull          # list launches, draw the sample, pull status and histories (resumable)
uv run longtail build         # token table and results/results.json, from stored responses only
uv run longtail check a       # on-chain creation counts against CoinGecko (also: b, e, g)
uv run longtail site          # the page
uv run longtail trace <mint>  # one token's outcome and the stored responses it came from
```

The daily rerun is `scripts/daily.sh` on a timer (rebuild, re-check, upload the token
tables, push; it pulled new data only in the rounds of 10 to 12 December and in the final
round on 15 December, METHODS.md Amendment 11). Recorders (unit files in [`deploy/`](deploy)):
`longtail stream` (the new-token WebSocket), `longtail poll` (public new-pools
list, a stopgap until the key arrived) and `longtail panel` (on-chain readings
for check g).

## How Coingecko API is used

It is the only source of every published number. Row-level records only; no
rankings or scores (top gainers, trending, GT Score, Coin Insights) are used.

| Endpoint | Used for |
|---|---|
| `GET /onchain/pools/megafilter` | The list of pools each launchpad created in the launch window (the cohort compared across launchpads). It keeps a pool for about a week after its last trade and never lists a pool that has not traded, so it is recorded while launches are 1 to 6.75 days old. |
| WebSocket `OnchainNewToken` (`wss://stream.coingecko.com/v1`) | A live record of every new launchpad token and graduation from 10 December on: the newest cohort, which cannot be backfilled. |
| `GET /onchain/networks/solana/tokens/multi/{addresses}` (`include=top_pools`, `include_composition`, `include_inactive_source`) | Each token's status at the snapshot: graduation details, destination pool, and the balance of the pools it lists. |
| `GET /onchain/networks/solana/pools/multi/{addresses}` | The balance of every pool a token traded on that its status did not list. |
| `GET /onchain/networks/solana/tokens/{address}/trades/range` (`include_anomalous=true`) | Every trade of every sampled token across all its pools, with the anomalous flag: the liquidity path and the trading record. |
| `GET /onchain/networks/solana/pools/{address}/liquidity_events` | Deposits and withdrawals (PumpSwap, Meteora DAMM v2): what separates "liquidity pulled" from "sold down". The deposit that opens a pool has no row; it is recovered from the rows that follow (METHODS, Amendment 7). |
| `GET /onchain/networks/solana/new_pools` | Public list, polled without a key before the Analyst key arrived. |
| `GET /onchain/networks/solana/dexes`, `GET /key` | Which launchpads exist; plan and credits. |

Every response is stored unchanged, with a SHA-256 hash, in an append-only
Parquet store (`data/raw/`, one row per HTTP call). `longtail build` reads only
that store. The hash of every file is in `snapshot/raw_manifest.json`; the
credits used are in `snapshot/budget.json`. The stored responses themselves are
not published, because CoinGecko's API terms do not allow redistributing the
data. What is published is the token tables built from them (one row per token
and definition), which the clean-machine job rebuilds every number from. Endpoint behaviour was taken from
the published OpenAPI document (`docs.coingecko.com/openapi-specs/pro-api.json`).
The API key is sent in a header and is never written to the store or to logs.

## How Solana is used

Solana launchpads are the subject: pump.fun, Meteora DBC, Raydium LaunchLab,
letsbonk.fun, Bags, Moonshot, Moonit, stonkfun and the others the probe found.
Solana itself is read directly for two things:

- **The pump.fun launch list** (the second cohort): every successful
  transaction signed by pump.fun's mint-authority address
  (`TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM`, the PDA with seed
  `mint-authority` of program `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`,
  from pump.fun's published interface definition) from 1 November on is
  listed with `getSignaturesForAddress`. 500 a day are drawn at random, and
  each one's `create` / `create_v2` instruction is decoded with
  `getTransaction` to get the mint and its curve. This list counts launches
  that never traded, which CoinGecko's pool list leaves out, and it reaches
  back far enough to answer the 30-day question.
- **Launch counts** (check a): successful transactions of pump.fun's
  mint-authority address (`TSLvdd1pWpHVjahSpsvCXUbgwsL3JAcvokwaKt1eokM`, the
  PDA with seed `mint-authority` of program
  `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`, from pump.fun's published
  interface definition) are counted for random hours and compared with
  CoinGecko's pool list; sampled transactions are opened and their `create` /
  `create_v2` instruction decoded.
- **Bonding-curve accounts** (check g): each curve's `real_quote_reserves` and
  `complete` fields are read at fixed ages and compared with the balance
  rebuilt from CoinGecko trade rows. This is also how we found that
  `reserve_in_usd` for a curve pool includes the token's own unsold supply.
- **The ledger, read twice** (check b): 283 tokens drawn by stratum (every
  token counted alive, every way of ending, migrated tokens, each launchpad),
  read from Solana alone by two programs written apart: pool creation, what
  each pool held after its last transaction before the snapshot, at 7 days
  and at the end, the last and next swap, and the most it ever held, each with
  the signature it was read from. SOL is priced from exchange candles, not
  from CoinGecko. The protocol and the rule for passing are in METHODS.md,
  Amendment 12; the first reading (50 random tokens, 10 December) is kept in
  `checks/6b_handcheck.json`.

The trades and the liquidity of every token still come from CoinGecko; Solana
supplies the list of launches for pump.fun and the checks.

Public RPC is enough (`SOLANA_RPC_URL`); every RPC response is stored in the
same raw store.

## Checks

None of these is marked by the people who built the tool. Current state of
each: [`checks/register.json`](checks/register.json), shown on the page.

| | Check | How |
|---|---|---|
| a | Launches on-chain against CoinGecko's count | `longtail check a` |
| b | Tokens read from the Solana ledger and set against the tables | `scripts/audit_sample.py`, `checks/6b_audit_spec.md`, `scripts/audit_compare.py` |
| c | Headline recomputed from Dune's decoded tables | `checks/dune/6c_pump_survival.sql`, `scripts/dune_compare.py` |
| d | Planted survival recovered from simulated data | `longtail check-sim`, `scripts/rehearse.py`, `tests/test_pipeline_e2e.py` |
| e | Prediction committed in advance, scored on 15 December | `longtail check e` |
| f | Every number rebuilt on a clean machine, and the survival figures recomputed in R | [`.github/workflows/rebuild.yml`](.github/workflows/rebuild.yml), `scripts/r_crosscheck.R` |
| g | Curves re-read on-chain at fixed ages | `longtail panel`, `longtail check g` |

## Rebuilding the published numbers

The token tables are attached to the `snapshot` release; their hashes are in
`snapshot/tables_manifest.json`. To verify without a key:

```bash
gh release download snapshot --dir tables
uv run longtail verify --tables tables              # every table against its hash in git
uv run longtail build --check --tables tables       # fails if any published number differs
```

The GitHub Actions job does exactly this on every change and once a day, then
publishes the page. The step before it, from the stored API responses to the
token tables, is rerun at each daily run on the machine that holds the
responses (`longtail build --check`) and compared with the same hashes. That
comparison is ours, not an outsider's: the responses cannot be published.

## Layout

```
METHODS.md            definitions and tests, fixed before data; amendments dated
src/longtail/         store, API client, recorders, adapters, pipeline, analysis, figure, page
tests/                tests, including a stand-in API with planted outcomes
checks/               results of the checks; register.json feeds the page
snapshot/             plan, hash manifest of the raw store, credits used
results/              results.json (every published number) and run history
deploy/               systemd units for the recorders and the daily run
```

## Limits

Listed on the page and in METHODS.md. The main ones: the result covers tokens
CoinGecko indexes; withdrawals are visible only for PumpSwap and Meteora DAMM
v2; a token paired with another launchpad coin holds no real liquidity under
these definitions; on-chain launch counts cover pump.fun only.

## Licence

MIT. Data by CoinGecko API.
