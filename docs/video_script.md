# Video script (3 minutes)

Screen recording of the public page and a terminal, with voice-over. Numbers in
[brackets] are read from `results/results.json` on the day of recording; do not
record before it exists. Target length 2:50.

| Time | On screen | Voice-over |
|---|---|---|
| 0:00–0:15 | The headline figure, full screen. | "Thousands of tokens launch on Solana every hour. This is a life table for them. It answers one question: a week later, and a month later, how many still have real liquidity, by launchpad, and what ended the rest." |
| 0:15–0:40 | Slow pan across the figure: top block, then bottom block. | "Top: launches that traded at least once, by launchpad. A week after launch, [x]% of [launchpad A] tokens are still alive, against [y]% on [launchpad B]. Bottom: every pump.fun launch, read straight from Solana, traded or not: [p7]% after a week, [p30]% after a month. [z]% never held five thousand dollars of real money at all. Of those that did, most were [sold down / pulled / left to go quiet]." |
| 0:40–1:05 | Scroll to "What counts as alive". Highlight "real liquidity". | "Alive means two things at once: at least five thousand dollars of outside money in the token's pools, and a trade in the last day. Outside money matters. For a bonding-curve pool, the reserve figure includes the token's own unsold supply: a coin nobody has bought shows about thirteen hundred dollars. So liquidity here is rebuilt from every trade and every withdrawal, then squared with the balance CoinGecko reports for each pool." |
| 1:05–1:25 | METHODS.md on GitHub, commit date visible; then Amendments 5 to 7. | "These definitions were committed before any data was pulled. Every change since is dated, with its reason, including what a small pilot pull showed: CoinGecko's pool list forgets a pool a week after its last trade, which is why only pump.fun is answered at thirty days. Tokens too young to have reached seven days are not counted as failures or successes: that is what a Kaplan-Meier curve is for." |
| 1:25–1:50 | "Under other definitions" table. | "The whole analysis is rerun under twenty-four definitions: different floors, different silence windows, with and without trades CoinGecko flags as anomalous. Two launchpads are called different only if they differ under all of them. [State which pairs do, or that none does.]" |
| 1:50–2:25 | The Checks register, one row at a time. | "Then the checks nobody on the project marks. Launches counted on-chain against CoinGecko's list: [coverage]%. Fifty random tokens checked against the chain by transaction signature: [n] agree. The same shares computed on Dune: [gap]. A simulated dataset with a known answer: recovered. A prediction committed on [date] and scored on the fifteenth: [result]. [Name any check that failed, and by how much.]" |
| 2:25–2:45 | Terminal: `longtail verify --tables` then `longtail build --check --tables`; then the green GitHub Actions run. | "Every CoinGecko response is stored unchanged with its hash, and the hashes are public. The responses themselves cannot be republished, so what is published is one row per token: when it launched, whether and when it ended, and why. Anyone can download those and rebuild every number without an API key. A GitHub job does that on a clean machine every day and fails if a single figure differs." |
| 2:45–2:55 | Back to the figure; footer "Data by CoinGecko API". | "One number per launchpad, with its interval and its sample size, updated daily. Data by CoinGecko API, checked against Solana itself." |

Notes for recording:

- Record the page at 1280 px wide so the figure is not scaled down.
- Read failed checks out loud with the same weight as passed ones.
- If the launchpads are not separated, say so in the first 40 seconds and drop the comparison sentence.
