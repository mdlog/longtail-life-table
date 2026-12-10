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

**First results: snapshot of 10 December 2026, 08:07 UTC** (`results/results.json`;
page: <https://mdlog.github.io/longtail-life-table/>). The definitions and tests
were committed before any outcome data existed ([METHODS.md](METHODS.md)).
Every later change is a dated amendment that says why it was made. Amendment
10 came after the first results were seen: it fixes how sampling weights
entered the intervals and tests, and it changes no definition.

What the first snapshot says, at a $5,000 floor of real liquidity and a 24-hour
silence window:

- **Every pump.fun launch, counted on Solana (1 Nov to 9 Dec, 882 sampled at
  random from 1,616,682).** None of the sampled tokens was still alive after 7
  days (95% upper bound 0.58%) or after 30 days (upper bound 2.1%). 98.7% never
  held $5,000 of real liquidity at all. Of the rest, most ended because trading
  stopped (1.2%) and a few were sold down (0.1%).
- **Tokens that traded at least once, 8 launchpads (3 to 9 Dec, 27,709 tokens
  standing for 234,262).** No launch in this list has had 7 days of follow-up
  yet. The 7-day column fills in from the 12 December run.
  - Share that ever held $5,000: pump.fun 0.8%, Raydium LaunchLab 1.8%,
    Stonk.fun 1.9%, Letsbonk 1.9%, Bags 0.6%, Meteora DBC 33.7%.
  - Meteora DBC's high share comes from pools that are funded and then drained
    within minutes (median life 6.6 minutes; 949 ended by a liquidity
    withdrawal).
  - Alive one day after launch: 0% (Letsbonk, 321 tokens) to 0.74% (Stonk.fun); pump.fun 0.09%.
- **Checks so far.** Check a (passed): in 24 random hours Solana shows 43,178
  pump.fun launches and CoinGecko's pool list carries 40,815. Of 325 launches
  drawn from those hours, the list misses 19: 13 never traded, 6 did. It
  carries 98.1% of launches that traded (95% interval 95.9% to 99.1%).
  Check b: launch time agreed with the creation transaction
  for 48 of 50 random tokens. The two disagreements are real. One letsbonk
  token was created on-chain in July 2025 and first listed as a pool in
  December 2026. One Meteora DBC launch is 30 s off. Status and end agreed for
  all 24 tokens checkable from RPC; 26 need the explorer. Check e's prediction
  for 15 December is committed. Check f (passed): every run of the
  clean-machine job on the current results rebuilt every number from the
  frozen token tables and matched. Check g is running: the on-chain panel
  follows 17,810 pump.fun curves, none of them yet among the tokens analysed.
  Check c needs a Dune key and has not been run.

| Screenshot | What it shows |
|---|---|
| ![The headline figure, snapshot 10 Dec 2026](docs/screenshots/page-headline.png) | The headline figure from the first real snapshot (10 Dec 2026 08:07 UTC). The launchpad rows fill in once their launches have been followed 7 days (from the 12 December run); the pump.fun row from Solana is already answered at 7 and 30 days. |
| ![The register of checks](docs/screenshots/page-checks.png) | The checks as published, passed and failed alike. |
| ![Layout rehearsal on simulated data](docs/screenshots/figure-simulated-rehearsal.png) | The headline figure drawn from **simulated** tokens (the red band on the image says so). It shows the form the result will take, not a result. |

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
uv run pytest                 # 95 tests, no key needed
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

The daily rerun is `scripts/daily.sh` on a timer (pull, rebuild, re-check, upload the
stored responses, push). Recorders that run until the deadline (unit files in [`deploy/`](deploy)):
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
- **Hand check** (check b): 50 random tokens, launch time and status against
  the chain by transaction signature, with explorer links.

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
| b | 50 random tokens by transaction signature | `longtail check b` |
| c | Headline recomputed from Dune's decoded tables | `checks/dune/6c_pump_survival.sql`, `scripts/dune_compare.py` |
| d | Planted survival recovered from simulated data | `longtail check-sim`, `scripts/rehearse.py`, `tests/test_pipeline_e2e.py` |
| e | Prediction committed in advance, scored on 15 December | `longtail check e` |
| f | Every number rebuilt on a clean machine | [`.github/workflows/rebuild.yml`](.github/workflows/rebuild.yml) |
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
tests/                95 tests, including a stand-in API with planted outcomes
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
