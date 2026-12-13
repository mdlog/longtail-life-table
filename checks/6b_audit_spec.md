# Reading Solana pools from the ledger: what to measure

You are one of two readers working separately. Each reads the same list of
tokens from the Solana ledger and writes down what the ledger shows. A third
party compares the two readings with each other and with a data set built from
a commercial API. You are not told what that data set says, and you should not
try to find out. Measure; do not judge.

## Input

`checks/6b_audit_sample.json`

```
{ "snapshot": 1796953747.29, "tokens": [
    { "token": "<mint>", "launchpad": "...", "launch_pool": "<address>",
      "pools": [ { "address": "<pool account>", "dex": "pump-fun | pumpswap | meteora-dbc | meteora-damm-v2 | raydium-launchlab | raydium | ..." } ],
      "read_at": [ <unix seconds>, ... ] } ] }
```

283 tokens, about 750 pools. `read_at` holds one to three moments per token.

## What a pool holds

A pool holds the token itself (the base side) and one other asset (the quote
side: usually SOL or wrapped SOL, sometimes a stablecoin or another token).

- **pump.fun bonding curve** (`dex: pump-fun`): the pool address is the bonding
  curve account. Its SOL is held as native lamports in that account itself. Its
  tokens are in the curve's associated token account. Report the account's
  lamports divided by 1e9, as they are (rent included; say so with
  `"includes_rent": true`).
- **Every other pool**: the assets sit in SPL token accounts (vaults) that belong
  to the pool. Find them yourself and say how you found them. Check that what
  you found is right: a vault's mint is the token or the quote asset, and the
  vault is tied to this pool and to no other.

## What to measure, per pool

1. **Creation.** The oldest successful transaction of the pool address: block
   time and signature. If the pool's history is too long to list to its start
   (more than 300 pages of 1,000 signatures), say so and give the oldest you
   reached.

2. **At each moment in `read_at`:**
   - `last_tx`: the last successful transaction at or before the moment that
     changed or touched the pool's holdings: time and signature.
   - `balances`: what the pool held right after that transaction, for every
     asset other than the token itself: `[{"mint": ..., "amount": ...}]`, in whole
     units (SOL, not lamports; USDC, not micro-USDC). Use the mint
     `So11111111111111111111111111111111111111112` for SOL and wrapped SOL alike.
     Take the numbers from the transaction's recorded post-balances, not from the
     account as it is today.
   - `token_amount`: the pool's holding of the token itself after that
     transaction.
   - `last_swap`: the last successful swap at or before the moment. A swap is a
     transaction in which the pool's holding of the token and its holding of
     the other asset move in opposite directions. Time and signature. Search
     back as far as needed up to 200 transactions before the moment; if none is
     found say whether the history was exhausted (`"none_in_history"`) or the
     search was cut (`"not_found_in_200"`).
   - `next_swap`: the first successful swap after the moment, the same way,
     searching forward up to 200 transactions (`"none_until_now"` if the history
     ends first).

3. **Peak** (for the pool named `launch_pool`, and for every pool of a token
   that has three pools or fewer): the largest quote-side balance the pool held
   after any successful transaction from its creation up to the snapshot, with
   the time and signature of that transaction. If the pool has 300 successful
   transactions or fewer in that range, read every one. If it has more, read
   60 of them spread evenly over the range, and say that the reading is partial
   (`"transactions_read"`, `"transactions_in_range"`, `"complete": false`).

Failed transactions (those with an error) never count.

## Output

One JSON file, written as you go so that a stopped run loses nothing and can be
resumed. Path is given in your brief. Shape:

```
{ "reader": "A" | "B", "endpoint_host": "...", "method": "one paragraph: how vaults were found and how balances were read",
  "tokens": [
    { "token": "<mint>",
      "pools": [
        { "address": "...", "dex": "...", "kind": "native_sol_curve" | "token_vaults",
          "vaults": [ { "account": "...", "mint": "...", "owner": "..." } ],
          "creation": { "time": 0, "signature": "..." , "reached_start": true },
          "successful_transactions_to_snapshot": 0,
          "reads": [ { "moment": 0.0,
                       "last_tx": { "time": 0, "signature": "..." },
                       "balances": [ { "mint": "...", "amount": 0.0 } ], "token_amount": 0.0,
                       "last_swap": { "time": 0, "signature": "..." }, "last_swap_search": "found | none_in_history | not_found_in_200",
                       "next_swap": { "time": 0, "signature": "..." }, "next_swap_search": "found | none_until_now | not_found_in_200" } ],
          "peak": { "mint": "...", "amount": 0.0, "time": 0, "signature": "...", "transactions_read": 0, "transactions_in_range": 0, "complete": true },
          "problems": [ "anything you could not read, and why" ] } ] } ] }
```

Use `null` for anything you could not establish, and say why in `problems`. An
honest `null` is worth more than a guess: every number you write will be opened
on a block explorer by someone else.

## Rules

- Solana JSON-RPC only, over a public endpoint that needs no key and no
  account. Do not use any other data provider (no CoinGecko, GeckoTerminal,
  DexScreener, Birdeye, Solscan API, Dune, Helius or similar), and do not read
  the project's repository or its data folders: your reading has to stand on
  the ledger alone.
- Send nothing to the endpoint except the addresses and signatures the task
  needs. No names, no email, no project name in a header or user agent.
- Keep to the endpoint's limits. Pace your calls (a few a second at most), back
  off on HTTP 429 and on errors, and cache every response on disk so that a rerun
  asks for nothing twice.
- Transactions use version 0 and above: pass `maxSupportedTransactionVersion`.
- Write your program under the folder given in your brief and nowhere else. Python
  with `httpx` and `solders` is enough.
- When you are done, check your own work: pick ten pools at random and confirm
  by a fresh call that the transaction you cite shows the balance you wrote.
  Report the result of that check, and a count of pools read, pools with
  problems, and calls made.
