# Methods

Written and committed on 10 December 2026, before any outcome data was pulled.
The definitions below do not change after that. Anything that has to be decided
later (which fields carry a quantity, how large each sample is) is recorded in
the dated **Amendments** section at the end; the original text stays as it is.

## The question

Of tokens launched on Solana launchpads, what share still has real liquidity 7
and 30 days later, by launchpad, and what ends the rest: liquidity removed, or
trading stopping?

The reader is a Solana trader or newsletter writer who wants one number per
launchpad that they can cite and check.

## Unit

The unit is the **token**: one SPL mint (Token or Token-2022 program) on Solana
mainnet. It is never the pool. A token's pools are all pools in which it is one
of the two assets.

## Definitions

### Launchpad

A program that lets anyone create a token together with its first market, where
that first market is a pool the program itself creates and prices (a bonding
curve or a launch pool).

A token belongs to the launchpad whose pool was its **first** pool. It keeps
that launchpad for life, wherever it trades later. Attribution is taken from
CoinGecko's launchpad identifier for that first pool and audited against the
program that signed the creating transaction on-chain (checks 6a and 6b).

A token whose first pool is an ordinary DEX pool is not a launchpad launch. It
is left out of every rate and counted separately.

### Launch

The block time of the transaction that created the token's first pool, when
that pool is a launchpad pool. This is `t0`. Age is `t - t0`.

### Graduation and migration

Moving from a launchpad pool to a DEX pool is **not** a death and does not
restart the clock. Liquidity and trades are always summed over all of a token's
pools, so a token is followed across the move as one continuous life.

### Real liquidity

`L(t)` is the US dollar value, at time `t`, of the **quote-asset reserves
actually held** in all of the token's pools.

- Quote assets are assets whose value does not depend on the token: SOL
  (including wrapped SOL) and US dollar stablecoins (USDC, USDT, USD1, PYUSD,
  USDS). The list is fixed in `config/quote_assets.json`; any addition is logged
  as an amendment.
- The token's own side of a pool is excluded. Its dollar value is set by the
  pool it sits in, so counting it would be circular.
- Virtual reserves on bonding curves are excluded. They are a pricing parameter,
  not money.
- Pools paired against anything other than a quote asset contribute zero.

In words: real liquidity is the outside money that holders could, between them,
take out by selling.

### Liquidity floor

`F = $5,000` is the headline floor. At that depth a $500 sale moves the price
by less than about 10%. The pre-set alternatives are `$1,000`, `$10,000` and
`$50,000`.

### Qualifying trade

A swap in any of the token's pools that CoinGecko has not flagged as anomalous.
Runs that include flagged trades are a pre-set sensitivity check, not the
headline.

### Silence window

`W = 24 hours` is the headline window. The pre-set alternatives are 72 hours and
7 days.

### Alive

A token is **alive at time `t`** when both hold:

1. `L(t) >= F`, and
2. there is at least one qualifying trade in `(t - W, t]`. In the first `W`
   after launch, the launch itself counts.

### Ended, and when

A token has **ended** when it is not alive at the snapshot and never became
alive again before it. Its end time `T` is the last moment it was alive. A
token that drops below the test and later recovers has not ended.

A token that was never alive (its real liquidity never reached the floor) has
`T = 0`. It ended at launch.

### Causes of ending

Every ended token gets exactly one cause.

| Cause | Rule |
|---|---|
| **Never reached the floor** | `L(t) < F` at every moment observed. `T = 0`. |
| **Liquidity pulled** | The token last fell below `F` while still trading, and liquidity-provider withdrawals account for more than half of the fall in quote reserves over the 24 hours before `T` (or since launch, if younger). |
| **Sold down** | The token last fell below `F` while still trading, and net selling through swaps accounts for more than half of that fall. |
| **Liquidity gone, mechanism not observed** | The token last fell below `F` while still trading, swaps do not account for more than half of the fall, and the pool is on a DEX where withdrawals cannot be seen in the source data. |
| **Trading stopped** | The last qualifying trade happened while `L >= F`, and no qualifying trade followed within `W`. `T` is the time of that last trade. |

The question's two-way split maps onto this as follows. "Liquidity removed" is
*liquidity pulled* plus *sold down* plus *mechanism not observed*, always shown
with the three parts separate. "Trading stopping" is *trading stopped*. *Never
reached the floor* is reported on its own, because a token that never had real
liquidity cannot lose it.

## Observation and censoring

- Each run has a **snapshot time** `C` (UTC), the moment the data was frozen.
- The **analysis cut-off** is `C* = C - W`. A silence of length `W` can only be
  confirmed up to `C*`, so no end is counted after it.
- A token alive at `C*` is **right-censored** at age `C* - t0`. It contributes
  to every age it was observed alive and to none beyond.
- A token too young to have reached 30 days is therefore never counted as
  having failed or passed the 30-day mark.

## What is estimated

For each launchpad:

1. **Survival** `S(7 d)` and `S(30 d)`: the probability that a token launched
   there is still alive, as defined above, 7 and 30 days after launch. The
   denominator is all launches on that launchpad.
2. **Cumulative incidence by cause** at 7 and 30 days: the probability of
   having ended by each cause.

Because end time is the *last* moment alive, `S(t)` reads as "still has real
liquidity at `t`, or will have it again later in the observation period". The
share of tokens for which those two readings differ (tokens that dropped out
and came back) is reported.

## Statistical methods

- Kaplan-Meier estimator with right-censoring, one curve per launchpad, 95%
  intervals on the log-log scale, numbers at risk shown under each curve.
- Log-rank test across all launchpads, then pairwise tests with Holm
  correction. The threshold is 0.05.
- Cumulative incidence by cause with the Aalen-Johansen estimator, treating the
  causes as competing risks.
- Bootstrap intervals (2,000 resamples of tokens within launchpad) for the two
  headline numbers.
- A launchpad gets its own curve when at least 200 of its tokens are in the
  analysed set. Smaller ones are pooled as "other" and listed by name.
- Software: Python, `lifelines`.

## Sampling

Where a full count of launches is affordable inside the API budget, it is a
full count. Otherwise the tokens are a random sample drawn with a recorded seed
from the complete list of launches, stratified by launchpad and launch day. If
sampling fractions differ between strata, estimates are weighted by the inverse
of the fraction. Which cohorts are counted in full and which are sampled, the
launch window, the seed and the sample sizes are fixed after the probe and
before any outcome is pulled, and recorded as an amendment.

## Pre-set sensitivity checks

The whole analysis is rerun over this grid:

| Setting | Values (headline first) |
|---|---|
| Liquidity floor `F` | $5,000; $1,000; $10,000; $50,000 |
| Silence window `W` | 24 h; 72 h; 7 d |
| Trades flagged anomalous | excluded; included |

For each of the 24 cells the page reports the 7-day and 30-day survival per
launchpad, the ordering of launchpads, and the log-rank result, and states
where the conclusion changes.

## What would count as "no difference"

If the log-rank test across launchpads is not significant at 0.05, or the
ordering of launchpads at 30 days flips inside the sensitivity grid, the
published finding is that the data does not separate the launchpads. That
result is published with the same prominence as a difference would be.

## Sources and provenance

- The primary source is the CoinGecko API's on-chain endpoints, row-level
  records only: new-token events, pool records, trades, liquidity events,
  minute OHLCV with empty intervals, and top holders.
- Rankings and scores (top gainers, trending, GT Score, Coin Insights) are not
  used as evidence.
- Every raw response is stored unchanged with a SHA-256 hash in an append-only
  store. Every published number traces to stored rows.
- Solana RPC, a block explorer and Dune are used only to check the result,
  never to produce it.

## Checks

| | Check | What is published |
|---|---|---|
| a | Pool creations counted on-chain for a random sample of hours, against the CoinGecko count for the same hours | Coverage rate per launchpad, with interval |
| b | 50 tokens drawn at random, launch time, status and cause verified on a block explorer by transaction signature | Agreement rate, and every disagreement |
| c | Headline recomputed from Dune's decoded Solana tables | The gap |
| d | The estimator run on simulated data with a known survival rate | Whether it recovers it |
| e | A prediction for the newest cohort's state on 15 December, committed on the first pipeline run | The score on 15 December |
| f | Every figure rebuilt from the frozen snapshot on a clean machine | Pass or fail |

A check that fails is published as a failure.

## Limits known before starting

- The result describes tokens CoinGecko indexes. Check (a) measures how far
  that falls short of the chain.
- Liquidity-provider withdrawals are only visible in the source for some DEXes
  and only from May 2026. Where they are not visible, the cause is reported as
  "mechanism not observed" and not guessed.
- Where a pool record gives only a two-sided reserve, the quote side is taken
  as half for constant-product pools. For concentrated-liquidity pools that is
  an approximation and is flagged as one. Check (b) compares against vault
  balances on-chain.
- One Kaplan-Meier curve per launchpad pools tokens launched on different days
  and assumes the risk of ending at a given age did not shift across the launch
  window. Curves by launch week are shown to test that.

## Amendments

Everything below was written on 10 December 2026, **before any outcome data
was pulled**. At that point the only data in hand was: lists of newly created
pools from the public endpoint (which pool, which DEX, which quote asset, when),
a few bonding-curve accounts read from Solana RPC, and simulated tokens. None
of it says how any real token fared. The original text above is unchanged.

### Amendment 1 — quote assets are set by a rule, not a list of six

**What was seen.** Of 322 new pump.fun pools recorded on 10 December, 80% were
paired with SOL, 15% with WBTC, about 1% each with USDC and DJT, and the rest
with tokenized stocks (NVDAx, SPCX), TRUMP and a few pump.fun coins. Under the
six-asset list a fifth of pump.fun launches could never hold real liquidity by
definition, whatever happened to them.

**The rule.** A quote asset is one whose value does not depend on the token or
on any other launchpad token. Operationally: the six assets already listed,
plus any asset a launch pool is paired with that (i) CoinGecko lists as a coin
(`coingecko_coin_id` present) and (ii) was not itself launched on a launchpad
(no `launchpad_details`). Each is valued at its USD price in the same trade or
liquidity row. Pairs against anything else, including other launchpad coins,
still contribute zero, as first written.

**How it is applied.** After the probe, the rule is run once over the quote
assets seen in the launch windows; the resulting additions go into
`config/quote_assets.json` with the API response that justified each. The
headline is also recomputed with the original six only, and both are published.

### Amendment 2 — how the definitions are computed from rows (clarifications)

The definitions above do not change. These are the readings the code applies.

1. **Rebuilding `L(t)`.** Real liquidity is rebuilt from rows, never read from
   a reserve total: a buy of the token adds its quote amount to the pool, a sell
   removes it, a liquidity event adds or removes its quote amount. A bonding
   curve starts with zero real quote. This is necessary: for a pump.fun curve
   CoinGecko's `reserve_in_usd` also counts the value of the token's own unsold
   supply. A coin with no buys at all showed about $1,355 there while the
   on-chain account held `real_quote_reserves = 0` (18 curves compared on 10
   December). The limit above about "taking the quote side as half" is
   therefore not used.
2. **Valuation.** `L` is evaluated at each row and held until the next. Quote
   units are valued at the quote asset's USD price in the latest row.
3. **Graduation.** When a curve completes, the quote it holds leaves the curve.
   If the destination pool's opening deposit appears as a liquidity row, that
   row is used; if not, the units the curve held are carried to the destination
   pool. Either way the token's `L` is continuous across the move.
4. **Pools with no liquidity rows.** Liquidity events exist only for PumpSwap
   and Meteora DAMM v2. For a pool on any other DEX the rebuilt balance is
   compared with the balance reported at the snapshot. A surplus is an unseen
   deposit and is dated at the pool's first row. A shortfall is an unseen
   withdrawal and is dated at the pool's **last trade**, the latest it can have
   happened, so such a token is never declared dead earlier than the rows can
   support. Its cause can only be *sold down*, *trading stopped* or *mechanism
   not observed*. The number of tokens treated this way is published.
5. **"The fall" in the cause rule** is measured from the highest `L` in the 24
   hours before `T` (or since launch) down to `L` just after `T`. If neither
   withdrawals nor net selling account for more than half, the larger of the
   two decides and the token is flagged; the count of flagged tokens is
   published.
6. **Incomplete histories.** A token whose trade history could not be pulled in
   full up to the snapshot is left out and counted, by reason.
7. **Launch time** is the creation time of the token's first launchpad pool as
   CoinGecko reports it; check (b) compares it with the creation transaction.

- **A horizon is reported only when it was observed.** Survival at 7 or 30 days
  is published for a launchpad only if at least one of its tokens was followed
  that long, whether it had ended by then or was still alive. Otherwise the
  figure is shown as not available; the curve is never extended past the
  longest follow-up. (In the code since the survival module was first
  committed; written down here on 10 December 2026.)

### Amendment 3 — the "no difference" rule is applied pair by pair

As first written, the rule is all-or-nothing: one swap of places anywhere in the
ranking at 30 days would make the published finding "the data does not separate
the launchpads", even if one launchpad stood clearly apart from the rest. A
rehearsal on simulated launchpads showed exactly that: two launchpads planted
with identical survival swapped places in 6 of 24 cells, and a third, planted
three times higher, would have been reported as indistinguishable from them.

**As applied:** two launchpads are reported as different only if (i) their
pairwise log-rank test is significant at 0.05 after Holm correction in the
headline cell and (ii) their order at 30 days is the same in all 24 cells. If
no pair meets both, the finding is "the data does not separate the launchpads".
The all-or-nothing verdict is still computed and published next to it.

### Amendment 4 — one more check

| | Check | What is published |
|---|---|---|
| g | Every pump.fun curve seen in the public new-pools list from 10 December is re-read on-chain at 10 minutes, 1, 6, 24 and 72 hours of age (`real_quote_reserves`, `complete`) | Agreement between "has reached the floor" from CoinGecko rows and from the chain, for thousands of tokens |

Check (d) is also run through the whole pipeline, not only the estimator: a
stand-in API serves simulated tokens with planted outcomes and the pipeline has
to return them.

### Amendment 5 — where the launch lists come from, and what cannot be answered (10 December 2026)

Written after the probe with the hackathon key and **before the outcome pull**.
The definitions of launch, alive, real liquidity, ended and each cause are
unchanged.

**What was known about outcomes when this was written.** The probe looked up
about 100 pump.fun tokens (last trade time, launchpad state, a few first
trades, curve accounts on-chain) to learn how the endpoints behave, and saw
which pools the pool list still carries at each age. One thing it showed is
outcome-like: of 40 pump.fun launches 30 days old that the pool list no longer
carried, none had completed its curve and 37 held next to nothing. No survival
rate was computed, and nothing below was chosen with one in view. The probe
files are `probe/probe.json` and `probe/probe_followup.json`.

**What the probe showed.**

1. *The pool list forgets.* `/onchain/pools/megafilter` carries a pool for
   about seven days after its last trade and never carries a pool that has not
   traded. Against pump.fun creations counted on-chain in the same six minutes
   it listed 95% at one day of age, 84% at two, 93% at three, 96% at five, 86%
   at seven, then 5% at ten, none at 14 and 1% at 30. For the other launchpads,
   one-hour windows 14 and 30 days old returned no pool at all. The OpenAPI
   spec has no parameter that brings inactive pools back.
2. *Token-level endpoints do not forget.* For 40 pump.fun launches 30 days old
   that the pool list had dropped, the token and pool lookups answered for all
   40, and trades and liquidity events are served for them.
3. *The stream is not a full list either.* In 339 seconds `OnchainNewToken`
   sent 139 `launchpad_new` events (25 a minute) while about 30 pump.fun tokens
   a minute were created on-chain.
4. *Trades.* `/tokens/{address}/trades/range` times out (HTTP 408) on spans
   much over a week that contain rows.

**What follows.** The API offers no list of launches older than about a week.
So for a 30-day horizon the denominator "all launches" cannot be taken from
CoinGecko for any launchpad, and for launchpads other than pump.fun there is no
second source in this project that lists them. **The 30-day question for
launchpads other than pump.fun is not answered here.** It is not estimated
from the launches the list still happens to carry: those are, by construction,
the ones that kept trading.

**What is done instead: two cohorts.**

*Cohort A — pump.fun, every launch, 7 and 30 days.*

- The launch list is taken from Solana itself: every successful transaction
  signed by pump.fun's mint authority (the program-derived address with seed
  `mint-authority` of program `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`),
  1 November to 13 December 2026, whole UTC days. That address signs nothing
  but token creation. Every page of signatures is stored like any other raw
  response, and a day counts only when its window is covered from end to end.
- From each UTC day a simple random sample of 500 launches is taken: the 500
  transactions with the lowest keyed hash (BLAKE2b of `seed|signature`, seed
  20261210). Each sampled transaction is fetched and stored; the mint and the
  bonding curve are read from the create instruction (accounts 0 and 2). Launch
  time is that transaction's block time. Each token is weighted by its day's
  launch count over the day's sample.
- Outcomes come from CoinGecko's token-level endpoints, as for every other
  token. A sampled launch CoinGecko returns no record for is counted and
  reported, and the headline is also given with all such launches taken as
  never having reached the floor.
- This changes one sentence of "Sources and provenance": Solana RPC now
  supplies *which pump.fun launches exist and when*. It still supplies no
  outcome.

*Cohort B — all launchpads, 7 days.*

- Launches from 3 December 18:00 UTC to 13 December 00:00 UTC that the pool
  list carried when it was recorded at an age between 1 and 6.75 days. The list
  is recorded in slices (10 minutes for pump.fun, one hour for Meteora DBC, six
  hours for the rest), each slice paged to its end. A slice counts only if its
  listing ended on an empty page and was recorded inside those ages.
- This is **launches that had traded at least once by the time the list was
  recorded**, not all launches. The figure says so. For pump.fun the two
  cohorts overlap in time, so the difference between them can be shown.
- The DEX ids listed, as CoinGecko names them: `pump-fun`, `meteora-dbc`,
  `raydium-launchlab`, `letsbonk-fun`, `stonkfun`, `bags-fm`, `boop-fun`,
  `moonit`, `moonshot`, `heaven`, `token-mill`, `virtuals-solana`, `daos-fun`,
  `wavebreak`, `memefun`, `printr-v2`, `zora`, `clanker-solana`,
  `easya-kickstart`, `metadao`. A token belongs to the id of its earliest
  listed launchpad pool.
- Per launch day: 2,000 tokens for pump.fun, 1,500 each for Meteora DBC and
  Stonk.fun, every token for the others. Seed 20261210.
- No token in this cohort can be 30 days old by 15 December. The 30-day column
  is reported as not observed.

**The rule for calling two launchpads different** (Amendment 3) reads the order
of the launchpads at 30 days where at least two of them were followed that
long, and at 7 days otherwise. For cohort B that is 7 days.

**A cross-check the two lists allow.** For pump.fun launches of the same days,
the share alive at 7 days is computed from cohort B and from cohort A
restricted to launches with at least one trade row. Both are published.

**How trades are pulled.** In spans of at most seven days; a span that times
out is halved, down to six hours. Trades are asked for up to one hour past the
token's reported last trade, and for the first week of a token with no reported
trade. A token whose rows do not reach its reported last trade is left out and
counted. As a test of that shortcut, one token in fifty (by a hash of its
address) is pulled right up to the snapshot; the number of those with a trade
later than the reported last trade is published.

**Quote assets (Amendment 1, applied once).** The rule was run on 10 December
over the 68,250 launches listed by then: 338 different quote assets, of which
102 are added to the six first listed. 87.7% of launches are paired with one of
the six, 94.9% with a counted asset. 2.8% are paired with an asset that was
itself launched on a launchpad (PUMP is the largest) and 2.3% with an asset
CoinGecko does not list as a coin; both still count as zero. The decision and
the stored response behind each asset are in `probe/quote_rule.json`. Assets
that first appear after this date are not added.

**Budget.** About 70,000 tokens: roughly 160,000 calls for the first round,
then a few thousand a day for status and new trades, and about 3,000 a day to
record the launch lists. The cap stays at 480,000 of the 500,000 calls.

**Checks.** Check (a) now measures what the pool list misses for cohort B's
launch hours. Checks (b), (e) and (g) are unchanged. Check (c), if a Dune key
is available, recomputes cohort A's headline.

### Amendment 6 — what a small pilot pull showed, and what a clean machine rebuilds from (10 December 2026)

Written after a pilot pull of 357 tokens (12 per launchpad and launch day) and
before the main pull. The pilot was run to exercise the parsers on real
responses. It is outcome data for those tokens, so what it changed is listed
here in full. No definition changed.

**The reported last trade stops at the launch pool.** Amendment 5 pulled trades
up to one hour past `last_trade_timestamp`. In the pilot, 15 of the first 164
tokens built had trade rows later than that field, and all 15 had left their
launch pool: the field stayed at the migration while the token went on trading
on its DEX pool (in one control token, for five more days). Cut at that field,
those tokens would have been recorded as silent when they were not. None of
the 124 tokens still on their launch pool had a later trade.

**As applied from the main pull on:**

- A token is pulled right up to the snapshot if its launch curve is complete,
  if it has a destination pool, if it has any number of pools other than one,
  or if it reports volume in the last day that its last-trade time cannot
  account for. Only a token still on its single launch pool is cut one hour
  past its reported last trade.
- The control sample is raised from one token in fifty to one in twenty. It is
  reported by launchpad, counting only control tokens that would otherwise have
  been cut. If any launchpad shows control tokens with a later trade, that
  launchpad's tokens are all pulled to the snapshot and the change is recorded
  here.

**Check (f): what the clean machine rebuilds from.** The plan was to publish
the stored API responses and rebuild from them on a clean machine. CoinGecko's
API terms (version of 5 September 2025, sections 4.1.6 and 6.2) do not permit
redistributing the data, so the stored responses are not published. What is
published instead:

- the SHA-256 of every stored part file (`snapshot/raw_manifest.json`);
- the token tables built from them: one row per token and definition with its
  launch time, whether and when it ended and why, and one row of bookkeeping
  per token. Their hashes are in `snapshot/tables_manifest.json`.

The clean machine downloads the token tables, checks them against the hashes in
git, rebuilds every published number and the figure from them, and fails if any
differs. The step before that, from stored responses to token tables, is rerun
on the machine that holds the responses at every daily run and compared with
the same hashes. That second comparison is ours, not an outsider's, and the
page says so.

### Amendment 7 — what the pilot showed about balances, and how liquidity is rebuilt from here on (10 December 2026)

Written after three pilot rounds (605 tokens sampled, 12 per launchpad and launch
day; 451 built) and before the main pull. Like Amendment 6, this was learned
from outcome data for those tokens, so every change is listed. The definitions
of launch, alive, real liquidity and the causes of death do not change. What
changes is how real liquidity is computed from rows: items 3 and 4 of
Amendment 2 are replaced by the rules below.

**What the pilot showed**

1. *A token's status names only some of its pools.* One token's status listed
   only its emptied launch pool while it traded on two others. Each pool's
   balance can be asked for by address, and every one asked for was answered.
2. *The move from a curve to its DEX pool has no row, and a deposit row on the
   new pool is someone else's money.* Amendment 2 used a deposit row in place of
   the carried units when there was one. Of 62 destination pools with a reported
   balance, the curve had held something in 55. Carried units plus rows came
   within 4% of the carried amount in 51 of the 55; rows alone in none, and in
   53 they were short by 90% or more of it.
3. *The deposit that opens a pool has no row.* 36 of 451 tokens had a pool that
   paid out over $100 more than its rows ever brought in (25 of them among 61
   Meteora DBC launches, median $5,477): a pool created with a deposit, traded,
   then emptied by withdrawals that do have rows.
4. *Trade rows report what the trader paid or received, not what the pool kept.*
   On curves still in use, the sum of rows runs ahead of the reported balance by
   a steady share of traded volume: 1.26% on letsbonk.fun (43 curves) and
   Raydium LaunchLab (37), 1.01% on stonkfun (31), 0.39% on Moonshot (6), 0.00%
   on pump.fun (20), and 50% on one Meteora DBC curve with a launch-time fee.
   Left alone, a busy curve was rebuilt at $855 when it held $165.
5. *The reported last trade is not always the last trade, even on the launch
   pool.* Of 20 control tokens still on their launch pool, one had a trade (a
   dust sell) two hours after it.

**As applied from the main pull on**

- **Balances.** The balance of every pool a token traded on is asked for at
  each round: from the token's status where it is listed, by address otherwise.
  Trades are asked for up to the moment the balances were reported, so rows and
  balances describe the same instant; only what happened up to the snapshot is
  judged.
- **Migration.** When a curve completes, the units it holds move to the
  destination pool, always. Deposit rows on that pool count on top. Rows on the
  curve stamped in the second it completed are counted before the move. If the
  destination is not reported, it is the first other pool seen after completion.
- **Opening balance.** A pool cannot pay out what it does not hold. Where rows
  show a pool paying out more than they brought in, the difference was in the
  pool before its first row and is entered as a deposit dated at the pool's
  first row. The same is done when a pool's reported balance is at least $100
  above what its rows explain.
- **Fees.** Where the reported balance of a curve still in use, a PumpSwap pool
  or a Meteora DAMM v2 pool is at least $100 below what its rows explain, the
  difference left the pool as fees: it is taken off across that pool's trades
  in proportion to the amount traded. A curve that has already moved has no
  balance to compare with; its rows are used as they are (item 2: within 4%).
- **Pools on other DEXes** keep item 4 of Amendment 2: a reported balance below
  the rows is an unseen withdrawal dated at the pool's last row.
- **Rows only.** The headline is also computed with none of the three balance
  adjustments above (opening balance from the reported balance, fees, unseen
  withdrawal), and the page reports the difference.
- **No cut at the reported last trade for published numbers.** The first round
  and the final round ask for every token's trades right up to the snapshot.
  Rounds in between may cut a token still on its launch pool an hour after its
  reported last trade; the page says which kind of round its numbers come from,
  and the final round counts every token that traded after its reported last
  trade.

### Amendment 8 — the new-token stream as a measure of what the pool list leaves out (10 December 2026)

Written before any number below was computed. No definition changes, and no
published share changes. This adds one measurement to the audit.

The pool list (Amendment 5) carries only launches that traded at least once, so
the comparison across launchpads is among launches that traded. The new-token
stream announces every launch it sees, traded or not, but names only the pool.
Each announced pool's launchpad is looked up by address (`pools/multi`, 30 to a
call). For launches announced while the stream was connected (more than 90
seconds without a frame counts as disconnected, and launches within 2 minutes
of a reconnect are left out), and whose launchpad's pool list was recorded in
time for their launch time, the page reports:

- per launchpad with at least 30 such launches, the share the pool list
  carried, which is the share that traded at all, with a 95% Wilson interval;
- the share alive at 7 days with launches that never traded counted as never
  alive: the headline share times the share that traded. The stream started on
  10 December, so this assumes the launches in the figure traded as often as
  the later launches the stream saw. The page says so;
- for pump.fun, launches the stream announced against those Solana shows over
  the same connected hours: how complete the stream itself is.

### Amendment 9 — check (a) after the redesign (10 December 2026)

Written before check (a) was run on real data. Amendment 5 changed what check
(a) is for: the pool list claims to carry every launch that traded, not every
launch. The check is now:

1. **Hours.** 24 whole UTC hours drawn at random (seed 20261210) from the
   stretches where both lists are complete: pump.fun's pool list recorded in
   time inside the launch window, and the chain list read in full.
2. **Counts.** In each hour, successful creations signed by pump.fun's mint
   authority (from the stored signature pages) against pump.fun launches in
   the pool list.
3. **Lookups.** Every launch of the chain sample (500 a day at random, decoded
   from its creation transaction) that falls in those hours is looked up in the
   pool list by mint and curve.
4. **Missed launches.** For each one the list does not carry, the curve's
   transactions are read from Solana (`getSignaturesForAddress`). A successful
   transaction after the creation means it traded. A creator's buy inside the
   creation transaction does not count.
5. **Published:** the count ratio; the share of sampled launches the list
   carries, with its interval; how many missed launches traded and how many
   never did; and the share of launches that traded that the list carries,
   with its interval. The check passes if that last share is at least 95% and
   every missed launch could be read. Otherwise it is published as failed.

### Amendment 10 — two corrections to the estimates, found in the first real build (10 December 2026)

Written after the first build on real data (snapshot 10 December 08:07 UTC),
so after its numbers had been seen. Neither change touches a definition, a
threshold or the rule for calling launchpads different. Both fix how the
estimates were computed. Each is a mistake that would have shown up whatever
the data said.

1. **Sampling weights were read as counts.** Each sampled token carries a
   weight: the number of launches it stands for (pump.fun about 9, the chain
   sample of every pump.fun launch about 1,200). lifelines reads weights as
   frequencies. Its Greenwood and Aalen-Johansen intervals and the log-rank
   tests were therefore as sure as if every launch had been pulled. The
   intervals were too narrow by up to the square root of the weight, and the
   p-values far too small. From now on, weights are scaled to sum to the
   **Kish effective sample size**, (Σw)²/Σw²:
   - in each launchpad's curve, within that launchpad;
   - in the log-rank tests, within each group.

   Point estimates do not change. Intervals and tests now reflect the tokens
   actually pulled. The bootstrap intervals were already right, because they
   resample the tokens pulled, and they are unchanged.

2. **A curve that had reached zero was "not observable" past its last end.** A
   horizon past the longest follow-up in a group was not read off. That is
   right when the last token is still alive at the cut-off. It is wrong when
   every token of the group has ended, because then the curve is zero from the
   last end onward. The chain sample of pump.fun launches (from 1 November) is
   the case in point: every sampled token had ended within three days, and
   `S(7 d)` and `S(30 d)` were reported as not observable instead of zero.
   - Such a horizon is now read as **zero**, but only when some tokens were
     launched at least that long before the cut-off.
   - The interval is the exact (Clopper-Pearson) 95% bound for 0 alive out of
     the effective number of those tokens. This replaces the Greenwood interval,
     which collapses at zero.
   - The cumulative incidence by cause is read at the same horizon from its
     last value.

### Amendment 11 — a power cut, the two faults it exposed, a third found beside them, and the credits that are left (13 December 2026)

Written on 13 December, after the results of 11 December had been seen and
before any later data was built or read. No definition changes. One rule about
how trades are pulled (the last point of Amendment 7) cannot be kept in full,
and what replaces it is set out here before the final round.

**What happened.** The machine lost power at 05:17:17 UTC on 12 December, at
the very end of that day's round (50,791 of 50,792 tokens pulled). Three part
files of the raw store, written 17 seconds earlier, were left with their names
and no contents. The run of 13 December stopped when it tried to read one of
them. So there are no results for 12 or 13 December, and the published numbers
stayed those of 11 December. The clean-machine job (check f) failed on every
run in between for a reason already fixed on 12 December: the results named the
hash of a manifest that had been rewritten after them, and no later run
completed to replace them.

**Fault 1: a part file got its name before its contents were on disk.** The
store wrote a part under a temporary name and renamed it. The file system had
recorded the rename but not yet the data when the power went. Now the contents
are forced to disk, then the file is renamed, then the directory is forced to
disk. The three empty files were moved out of the store, not deleted
(`data/quarantine/` on the machine that holds the responses). A round now
checks that every stored part can be read before it spends a credit.

**Fault 2: work was marked as done before its responses were stored.** The
list of pulled tokens and of recorded launch-list slices was written as soon as
the API had answered, while the answers were still in memory. A run stopped in
between leaves tokens marked as pulled whose trades were never stored, and the
next round starts after them. The build would have caught most of it: a token
whose stored trade windows do not reach from launch to the time required is
left out and counted. But the token would then have stayed out for good. Now
a token or a slice is marked only after its responses are in a part file on
disk. The marks of the 12 December round are compared with what the store
holds, and every mark the store does not bear out is taken back; the count is
recorded below when that comparison has been run.

**Fault 3, found while tracing the first two: launches listed during a round
were pulled one round late.** A round drew its sample from the launch lists as
they stood when the round before it ended. The build that followed read the
lists up to its own time, found the newest launches in the sample, and left
them out as "no status row". In the results of 11 December that is 5,777 of
31,547 sampled tokens beside the launchpad comparison, and 7,570 of 19,413 in
the count of every pump.fun launch. They are not tokens the API failed to
answer for. They are tokens that had not been asked about yet: the newest
launch day in the first case, and in the second the launches whose creation
transactions were fetched during that round. Beside the launchpad comparison
they were at most about a day old, so they could not have added to any figure
at 7 days; they are missing from the first day of each curve. From the next
round on, a round reads everything stored so far, its own lists included.

Each of the three has a test that failed before the change and passes after
it (`tests/test_store.py`, `tests/test_pipeline_e2e.py`).

**Credits.** Amendment 5 expected about 160,000 calls for the first round and
"a few thousand a day" after it. Measured from the stored responses: the round
of 11 December cost about 66,000 credits and that of 12 December about 74,000.
A token pulled for the first time costs 2 to 2.5 credits. A token pulled before
costs about one credit in every later round, because each round asks again for
the balance and the liquidity events of every pool it has (Amendment 7). The
recorders add about 12,000 a day on our ledger. At about 10:15 UTC on 13 December
(first written here as 11:20, which was wrong) the
API reported 312,971 credits used and 187,029 left; our ledger, which counts
stream messages more heavily than the API bills them, stood at 322,290 against
its cap of 480,000.

That pays for one more round, not three. **As applied:**

- **No round on 13 or 14 December.** On those days the daily run fetches
  nothing. It rebuilds the numbers of the last completed round from what is
  stored, re-checks them and publishes them as they are.
- **One more round, the final one, on 15 December**, after 00:00 UTC, when the
  time check (e) predicts for has passed. It pulls for the first time every
  sampled launch not yet pulled, and asks again for every token pulled before.
- **The final round cannot ask every token for its trades right up to the
  snapshot**, as the last point of Amendment 7 said it would. For the tokens
  already pulled that alone is 50,000 calls or more, most of them for
  pump.fun launches of November that have not traded since. Instead, the final
  round pulls right up to the snapshot:
  1. every token Amendment 6 names (its curve is complete, it has a destination
     pool, it has any number of pools other than one, or it reports volume its
     last-trade time cannot account for), as in every round;
  2. every control token, one in twenty, as in every round;
  3. every token pulled for the first time (for a launch less than a week old
     this costs no more than the cut);
  4. every token that held $1,000 of real liquidity, the lowest floor in the
     grid, at any moment in the rows stored before the final round.

  Every other token, that is one still on its single launch pool that never
  held $1,000, is cut one hour after its reported last trade, as in the rounds
  in between. What that cut can miss is measured by the control tokens, and
  published by launchpad as Amendment 6 set out. The page says that the final
  round was not a full one.
- **The 20,000 credits held back** under the cap are released for the final
  round if it needs them. Nothing is fetched after it.

### Amendment 12 — what proving the repair turned up, and what is fixed before the final round (13 December 2026)

Written on 13 December, after the results of 11 December had been seen and
before any later data was pulled, built or read. No definition of alive, ended
or cause changes. This amendment closes the count Amendment 11 left open,
records one bias and two faults found while the repair was being proved,
corrects how one interval is computed, adds one comparison, and fixes the list
of tokens the final round pulls in full. Each change to the code has a test
that failed before it and passes after it.

**1. The marks of the 12 December round, compared with the store.** Amendment
11 said every mark the store does not bear out would be taken back, and that
the count would be recorded. It is: of 50,791 tokens marked as pulled in that
round, 17 were marked as pulled incompletely (as they should be), and the store
holds every response the other marks claim. Trades not borne out: 0. Liquidity
events: 0. Balances: 0. No mark was taken back. The first version of the
comparison was wrong and is recorded here because it was run: it counted a
request the API had refused as too large (HTTP 408), and which was then asked
again in smaller spans, as a request with missing pages, and so reported one
token as not borne out whose history was in fact complete. Its marks were
restored from the copy made before it ran, and the comparison now counts only
requests stored whole (`scripts/reconcile_progress.py`).

**2. The busiest tokens were being left out, which biases against survival.**
A request for trades is answered newest first, 300 rows to a page, and a pull
stopped a request at 400 pages. A token with more than 120,000 trades in one
span therefore had its request cut, and the build left it out as "trade pages
cut off". The stored responses show 13 such tokens. Nine are truly cut. Four
had been asked again in smaller spans and their history is complete, but the
build still read the abandoned request as a hole. In the results of 11 December
nine tokens are excluded this way: eight beside the launchpad comparison (all
pump.fun, each standing for 6 to 21 launches) and one in the count of every
pump.fun launch (standing for about 85). These are the most traded tokens in
the sample (one had 29,265 trades and $2.97 million of volume in its last 24
hours), so they are among the likeliest to be alive, and leaving them out
pushed the shares alive down. The exclusion was counted and published, but its
direction was not said. It is said here.

What changes: a request that reaches the page limit with rows still to come is
continued from the oldest row it reached, as a request of its own, until the
span is covered. A token is given up on only after 3,000 pages in one round
(900,000 trades); past that it is left out and counted as before. The build
now reads a cut request as covering what its stored pages reach, and a request
that was abandoned and asked again in smaller spans is no longer a hole. The
four tokens whose history was complete return to the tables at the next
rebuild, which fetches nothing. The nine that are truly cut need new requests
and return with the final round.

**3. The build would have stopped on 15 December.** On 10 December a pilot
stored 27 trade responses outside any round, for tokens that have since
entered the sample. Those rows carry no round label, and the build read every
stored trade row. With the sample of the final round it would have failed on
them. The build now reads only rows a round stored (trades and liquidity
events alike), and one rule is added so that stray rows can never decide an
outcome: **a sampled token whose trade history no round has asked for is left
out and counted as "trade history was not pulled".**

**4. A round that runs out of credits.** It would have stopped with an error
partway. It now ends with what it has stored and says so; every token it did
not reach is left out by the build and counted, by reason, like any other
exclusion. A token whose pull was under way when the credits ran out can have
its trades stored and its liquidity events, or the balance of a pool its status
did not report, never asked for. The build leaves such a token out as "pull
stopped part way" rather than judge it on half its rows. (Found by the test of
this point, which failed on the first version.)

**5. The interval of a weighted survival estimate.** The survival figures were
recomputed in R (`survival`, `cmprsk`) from the published token tables
(`scripts/r_crosscheck.R`, `scripts/r_crosscheck.py`). Every point estimate
agrees: 46 survival figures to within 4 × 10⁻¹⁴, 157 cumulative incidences
with weights to within 3 × 10⁻¹³, and 157 without weights against `cmprsk` to
within 5 × 10⁻¹⁶. Intervals agreed to eight digits wherever every token has
weight one. Where tokens carry sampling weights they did not. The cause is in
`lifelines`: its Greenwood variance rounds the weighted number at risk down to
a whole number, which widens the interval. Our intervals for weighted groups
were therefore wider than Greenwood's formula gives. The interval is now
Greenwood's formula on the weighted counts with the log-log transform, which
is what R's `survfit` returns with `robust = FALSE`; R's robust interval is
published beside it and differs by at most 0.001 on any published figure. For
the 7-day share of every pump.fun launch in the results of 11 December (0.0197%)
the interval was published as 0.0038% to 0.0785% and becomes 0.0047% to
0.0669%. No point estimate changes, and no test between launchpads changes
(the log-rank tests do not use these intervals). The intervals of the
cumulative incidences in `results.json` still come from `lifelines`; the page
does not show them. The recomputation in R now runs on the clean machine at
every push, as part of check (f), and the job fails if the two disagree.

**6. One comparison is added: the obvious recipe.** The entry's claim is that
counting real liquidity gives a different answer from the count anyone would
make first. That difference had not been measured. It now is, on the same
tokens. The obvious recipe: a token is alive today when the total pool reserve
the API reports for it (`total_reserve_in_usd`) is at least $5,000 and its
reported last trade is less than 24 hours old. Both fields are in the status
responses already stored; nothing new is pulled. For each launchpad and for
all together the results give the share alive by that recipe, the share alive
at the snapshot by ours, their difference and ratio with 95% intervals (the
share: Wilson's interval on the effective number of tokens; the difference and
the ratio: 2,000 resamples of the tokens, the same tokens for both), how the
tokens only the recipe counts alive ended by our definitions, and how many
tokens we count alive that the recipe does not. How long after the snapshot
each status was read is published beside it. This paragraph was written
before the comparison was run on any real token; it had been run only on the
simulated rehearsal. It is published whichever way it comes out, including if
the two agree.

*Corrected the same day, before anything was published.* The first version of
the code compared the recipe with "not ended" instead of "alive at the
snapshot", which this paragraph names. The two differ: no end is counted after
the cut-off one window before the snapshot, so a token that fell below the
floor in that last window is not ended, yet it is not alive at the snapshot.
It showed on the first run on real tables (those of 11 December): 19 tokens
counted alive by us held less than $5,000 when their status was read. Each
token row now carries whether it was alive at the snapshot, and that is what
the recipe is set against. The recipe itself, and everything else in this
paragraph, is unchanged.

*A second correction, also before anything was published.* The interval of
the ratio left out the resamples in which this study counts no token alive.
In those the ratio is unbounded, not missing, and leaving them out pulled the
upper end down (on the pump.fun launches counted on Solana, where this study
counts one token alive, more than a third of the resamples). They are now
counted as unbounded; when more than 2.5% of the resamples are, the interval
has no upper end and the page says so.

**7. The stream after the launch window.** The launch window closed at 00:00
UTC on 13 December. The stream recorder kept running and announces about
1,650 launches an hour. None of them is in a launch list, so none can enter a
share, but the final round would have spent about 2,700 credits looking up
their launchpads. Launches announced after the window are no longer looked up,
and neither they nor the hours after the window are counted in the stream
figures of Amendment 8.

**8. The final round.** Point 4 of the list in Amendment 11 (every token that
held $1,000 of real liquidity at any moment in the rows stored before the
final round) is fixed as a file, `snapshot/final_round_tokens.json`, built
from the rows stored up to the round of 12 December and committed before the
final round runs (`scripts/final_round_tokens.py`): 10,833 tokens. The final
round also pulls in full every sampled token that has no finished pull yet
(point 3). As the store stood after the round of 12 December, with a token
able to fall under more than one point:

| | sampled | left its launch pool or has several (1) | control (2) | no finished pull (3) | added by point 4 alone | pulled in full | cut at the reported last trade |
|---|---|---|---|---|---|---|---|
| beside the launchpad comparison | 40,707 | 9,096 | 1,991 | 11,100 | 2,213 | 23,397 | 17,310 |
| the count of every pump.fun launch | 19,913 | 369 | 984 | 490 | 1,763 | 3,563 | 16,350 |

Launches listed after that round are added to the sample by the final round and
fall under point 3. The round is expected to cost about 126,000 credits against
about 153,000 left under the cap when it starts.
Its cap on our ledger is 495,000, which releases 15,000 of the 20,000 held
back. If it runs out of credits it ends as point 4 above describes.

**9. Check (b) is read a second time, by a fixed protocol.** The first reading
(10 December) drew 50 tokens, could not read 26 of them, and found 46 of the
other 50 readings to be tokens that never reached the floor, which says little
about the tokens the headline turns on. The second reading is set out here
before any of it has been seen. From the tables of 11 December, 283 tokens are
drawn at random by stratum with a fixed seed (`scripts/audit_sample.py`):
every token alive at the snapshot (42), the 26 the first reading left unread,
15 of each way of ending (all of them where there are fewer), 30 Meteora DBC tokens that were funded but stayed
below the floor, about 6 migrated tokens and 6 that never reached the floor per
launchpad (30 for pump.fun), and 32 from the count of every pump.fun launch.
Readers are given the token, its pools and the moments to read at, and not what
the tables say. For each pool they write down, from Solana alone, the pool's
first transaction, what the pool held after its last transaction before each
moment, the last swap before and the first after, and the most it ever held,
each with the signature of the transaction it was read from. A script
(`scripts/audit_compare.py`, written before any reading came back) applies the
definitions above to those readings, with SOL priced from exchange candles
(Binance hourly closes, Kraken beside them) and not from CoinGecko, and
compares: launch time within 10 seconds; alive or not at the snapshot and at
seven days; the end (for "never reached the floor": the most the pool ever
held is below the floor; for "trading stopped": the floor still held and no
swap for 24 hours after; for the others: the floor was held once and is not
held right after the end). Agreement is reported per stratum with an exact 95%
interval, every disagreement is listed with the transaction that shows it, and
each gets a written ruling: the tables are wrong, the reading is wrong, or the
two measure different things, and why. A pool whose quote side is neither SOL
nor a dollar stablecoin cannot be priced without the API under audit and is
counted as not checked.

How the two readings are combined, and when the check passes, is fixed here
too. For each token and each comparison, the verdict is the one the readers
give when they give the same one, or the one reader's verdict when the other
could not check it; when the two give different verdicts, the token is listed
as "readers differ" and counted as not checked in that comparison. The check
keeps the rule of the first reading: **it passes only if no comparison finds a
disagreement between the tables and the ledger**. Otherwise it fails, and its
entry says in which comparisons, for how many tokens, and why. A known
difference does not pass the check: the two launch times the first reading
found wrong are in this sample again, and will fail it again if the ledger
still shows them.

The plan was two readers on two endpoints. No public endpoint other than
Solana's own (`api.mainnet-beta.solana.com`) serves transactions more than
about 38 hours old without a key: twelve others were tried, and the list is in
`checks/6b_audit_endpoints.md`. So the two readings come from the same
endpoint, by two programs written apart that find a pool's holdings in
different ways (one from the pool's vault accounts, one from the pool's own
transactions). They are independent in method, not in source.

**10. No new check is added.** The recomputation in R is evidence under check
(f), the second reading is check (b), the comparison with the obvious recipe is
a result and not a check.

## Limits found by the checks

Written 10 December 2026, after check (b). Nothing above changes; this records
what the checks showed the method cannot see.

- **CoinGecko's pool creation time is not always the pool's creation.** In
  check (b), Letsbonk pool `GNhDoQyzYprgxKnpGQfWKJdjJFEcBsoebxRxTa9dUPY` has its
  first transaction on Solana on 5 July 2025, but CoinGecko dates its creation
  4 December 2026. The pool list sorts and filters by that date, so an old
  token that starts trading again can enter the side-by-side comparison as a
  new launch. This one ended at once as "never reached the floor". One case in
  50 is too few to correct for; the daily rerun does not try to. The pump.fun
  count read from Solana is not affected: its launch times are block times.
- **A 30-second gap in a launch time** (Meteora DBC, also in check (b)) is
  outside the 10-second tolerance and published as a disagreement. It moves no
  token across a 1-, 7- or 30-day horizon.
