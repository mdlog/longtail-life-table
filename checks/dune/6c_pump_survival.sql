-- Check (c): the headline recomputed from Dune's decoded Solana tables.
--
-- Independent of CoinGecko: this reads pump.fun's own program events as Dune
-- decodes them. It answers, for pump.fun tokens paired with SOL and launched
-- in the window, per launch day:
--   * how many were created;
--   * what share never held $5,000 of real SOL at any trade in their first 7 days;
--   * what share was alive on day 7: at least $5,000 of real SOL at the last
--     trade before day 7, and a trade in the 24 hours before day 7.
-- The pipeline publishes the same two shares from CoinGecko rows
-- (`scripts/dune_compare.py`); the page reports the gap.
--
-- Parameters: {{start_date}} and {{end_date}} (UTC dates, end exclusive).
--
-- Before running: confirm the table and column names in Dune's data explorer.
-- Dune renames decoded tables when a program is upgraded, and pump.fun has
-- added instructions since these names were written down (create_v2, trades
-- in other quote assets). Tokens paired with anything but SOL are left out
-- here and in the comparison.
--
-- Checked on 13 December 2026 against Dune's public spellbook repository
-- (dbt_subprojects/solana/models/_sources.yml and _sector/dex/pumpswap):
-- the PumpSwap events are decoded under the schema pumpdotfun_solana
-- (pump_amm_evt_buyevent, pump_amm_evt_sellevent), and the pool-to-mint map is
-- the curated table pumpswap_solana.pools (pool, baseMint, quoteMint). The two
-- bonding-curve tables (pump_evt_createevent, pump_evt_tradeevent) are not
-- used by the spellbook, so their names could not be checked without a login.

WITH launches AS (
    SELECT mint, bonding_curve, evt_block_time AS t0
    FROM pumpdotfun_solana.pump_evt_createevent
    WHERE evt_block_time >= TIMESTAMP '{{start_date}}'
      AND evt_block_time <  TIMESTAMP '{{end_date}}'
),
sol AS (
    SELECT minute, price
    FROM prices.usd
    WHERE blockchain = 'solana'
      AND contract_address = FROM_BASE58('So11111111111111111111111111111111111111112')
      AND minute >= TIMESTAMP '{{start_date}}'
),
curve_trades AS (          -- real SOL on the curve after each trade
    SELECT t.mint, t.evt_block_time AS ts, CAST(t.real_sol_reserves AS DOUBLE) / 1e9 AS sol_units
    FROM pumpdotfun_solana.pump_evt_tradeevent t
    JOIN launches l ON l.mint = t.mint
    WHERE t.evt_block_time >= TIMESTAMP '{{start_date}}'
      AND t.evt_block_time <= l.t0 + INTERVAL '7' DAY
),
amm_trades AS (            -- real SOL in the PumpSwap pool after each trade, for graduated tokens
    SELECT l.mint, b.evt_block_time AS ts, CAST(b.pool_quote_token_reserves AS DOUBLE) / 1e9 AS sol_units
    FROM pumpdotfun_solana.pump_amm_evt_buyevent b
    JOIN pumpswap_solana.pools p ON p.pool = b.pool AND p.quoteMint = 'So11111111111111111111111111111111111111112'
    JOIN launches l ON l.mint = p.baseMint
    WHERE b.evt_block_time >= TIMESTAMP '{{start_date}}'
      AND b.evt_block_time <= l.t0 + INTERVAL '7' DAY
    UNION ALL
    SELECT l.mint, s.evt_block_time, CAST(s.pool_quote_token_reserves AS DOUBLE) / 1e9
    FROM pumpdotfun_solana.pump_amm_evt_sellevent s
    JOIN pumpswap_solana.pools p ON p.pool = s.pool AND p.quoteMint = 'So11111111111111111111111111111111111111112'
    JOIN launches l ON l.mint = p.baseMint
    WHERE s.evt_block_time >= TIMESTAMP '{{start_date}}'
      AND s.evt_block_time <= l.t0 + INTERVAL '7' DAY
),
trades AS (
    SELECT x.mint, x.ts, x.sol_units * s.price AS liquidity_usd
    FROM (SELECT * FROM curve_trades UNION ALL SELECT * FROM amm_trades) x
    JOIN sol s ON s.minute = DATE_TRUNC('minute', x.ts)
),
per_token AS (
    SELECT
        l.mint,
        DATE_TRUNC('day', l.t0) AS launch_day,
        COALESCE(MAX(t.liquidity_usd), 0) AS peak_usd,
        MAX(t.ts) AS last_trade,
        MAX_BY(t.liquidity_usd, t.ts) AS last_usd,
        l.t0
    FROM launches l
    LEFT JOIN trades t ON t.mint = l.mint
    GROUP BY 1, 2, 6
)
SELECT
    launch_day,
    COUNT(*) AS tokens,
    AVG(CASE WHEN peak_usd < 5000 THEN 1.0 ELSE 0.0 END) AS never_reached_5k_in_7d,
    AVG(CASE WHEN last_usd >= 5000 AND last_trade > t0 + INTERVAL '6' DAY THEN 1.0 ELSE 0.0 END) AS alive_on_day_7
FROM per_token
WHERE t0 + INTERVAL '7' DAY <= NOW()
GROUP BY 1
ORDER BY 1
