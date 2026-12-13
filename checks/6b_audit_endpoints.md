# Check (b), second reading: which public Solana endpoints can serve it

Tested 13 December 2026, about 11:00 to 11:25 UTC, without a key or an account.
The reading needs `getSignaturesForAddress` and `getTransaction` for
transactions up to 40 days old (the snapshot it audits is 2026-12-11 01:49 UTC;
the oldest launches in it are from 1 November).

| Endpoint | What it answered |
|---|---|
| api.mainnet-beta.solana.com | Serves the full history. Used. |
| solana-rpc.publicnode.com | Answers and pages correctly, but keeps about 37.6 hours of history: one call for each of the 747 pools in the sample returned nothing older than 1.56 days, and a 14-day-old signature returned null. |
| solana.drpc.org | HTTP 400, "chain is not available on free plan". |
| solana.api.onfinality.io/public | HTTP 429 on every call over 25 minutes; its headers allow 1,000 calls a day. |
| api.blockeden.xyz | HTTP 402, a paid plan is required. |
| solana.api.pocket.network | Same first available block as publicnode; empty signature lists. |
| api.zan.top/public/solana-mainnet | First available block more recent than publicnode's. |
| solana-mainnet.gateway.tatum.io | Has an archive, but refuses `getSignaturesForAddress` without an account and allows 5 requests a minute. |
| solana.leorpc.com | Internal error on `getSignaturesForAddress`. |
| Omnia, SolanaVibeStation, rpc.old-faithful.net, solana.lava.build | Unreachable or discontinued (522, timeout, 530, 410). |

Endpoints that need a shared or demonstration key were not tried.

So both readings come from `api.mainnet-beta.solana.com`. They are independent
in method (two programs written apart, one reading a pool's vault accounts, the
other the pool's own transactions), not in source. A reading from a second
archive needs a key; anyone holding one can rerun either reader against it.

Two things the tests showed about the ledger itself:

- Version-1 transactions exist. `getTransaction` with
  `maxSupportedTransactionVersion: 0` returns error -32015 on them; a reader has
  to pass 1.
- A slot is now about 0.21 seconds, not 0.4. Times are taken from `blockTime`,
  never from a slot count.
