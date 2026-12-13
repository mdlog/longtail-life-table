# Video script (3 minutes)

Screen recording of the public page and a terminal, with voice-over. Numbers in
[brackets] are read from `results/results.json` and `checks/register.json` after
the final round of 15 December; do not record before the clean-machine job has
passed on them. Target length 2:50.

| Time | On screen | Voice-over |
|---|---|---|
| 0:00–0:15 | The field of 10,000 squares at the top of the page. | "Thousands of tokens launch on Solana every hour. This page asks one question about them: a week later, how many still have money in them that you could actually take out? [The one sentence from the README, read as it stands.]" |
| 0:15–0:40 | Click through the ages on the field: at launch, 1 hour, 1 day, 7 days, 30 days. | "Out of every ten thousand pump.fun launches, [n0] ever reach five thousand dollars of real liquidity. A day later [n1] are still alive. A week later, [n7], with a 95% interval of [lo7] to [hi7]. [If 30 days is answered: after a month, n30.] Of those that were ever alive, most [ended because trading stopped / were sold down]." |
| 0:40–1:10 | Scroll to "Against the obvious recipe"; the table. | "Here is why this needed doing. The obvious way to count: take the pool reserve the API reports and see whether it traded today. On the same tokens, at the same moment, that recipe says [obvious] in ten thousand are alive. Counting only money that can be taken out says [ours]: [ratio] times [more/fewer], with a 95% interval of [ratio lo] to [ratio hi, or "no upper bound" when the page says so]. The difference is mostly [the largest cause in obvious_alive_ours_not_alive]: [one plain sentence on what that means, e.g. bonding-curve reserves that are the token's own unsold supply]." |
| 1:10–1:30 | The life table, launchpad by launchpad. | "By launchpad, a week after launch: [two or three rows, highest and lowest]. [If the rule fixed in advance separates two launchpads: say which. If not: say that under the 24 definitions no pair is told apart.]" |
| 1:30–1:45 | METHODS.md on GitHub, the commit date of the definitions, then the list of amendments. | "The definitions were committed before any data was pulled. Every change since is dated, with its reason, including the ones that went against us: the busiest tokens were being left out, which pushed the shares down; the intervals were too wide; and the first comparison with the obvious recipe set it against the wrong quantity, caught before anything was published." |
| 1:45–2:25 | The Checks register, one row at a time. | "Then the checks nobody on the project marks. [For each check, its state and one number: a, coverage; b, the ledger read twice, independently, for the drawn tokens: how many comparisons agreed, and each disagreement's ruling; c, Dune, or 'not run: no key'; d, planted rates recovered; e, the forecast committed on the tenth and scored today; f, rebuilt on a clean machine, and recomputed in R; g, curves re-read on-chain.] [Name any check that failed, and by how much, with the same weight as the ones that passed.]" |
| 2:25–2:45 | Terminal: `longtail verify --tables`, `longtail build --check --tables`; then the green GitHub Actions run with the R step. | "Every API response is stored with its hash. The responses cannot be republished, so what is published is one row per token. Anyone can download those rows and rebuild every number without a key. A clean GitHub machine does that on every change, and recomputes the survival curves a second time in R; it fails if a single figure differs." |
| 2:45–2:55 | Back to the field; footer "Data by CoinGecko API". | "The last data was pulled on the fifteenth of December, and nothing is fetched after it. Data by CoinGecko API, checked against Solana itself." |

Notes for recording:

- Record the page at 1280 px wide so the figure is not scaled down.
- Read failed checks out loud with the same weight as passed ones.
- If the obvious recipe and this study agree within their intervals, say so at 0:40 and say that the claim of the page is then the life table itself, not the gap.
