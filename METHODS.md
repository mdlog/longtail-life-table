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
