-- FR14: traffic by day / month / year, by gate, vehicle type and person type.
-- Traffic = accepted entries (IN) + exits (OUT), read from the analyst view only.
USE campusflow;

-- 1. Daily detail (latest 30 rows)
WITH traffic AS (
  SELECT entry_time AS t, entry_gate AS gate, 'IN' AS direction, vehicle_type, person_type FROM v_an_sessions
  UNION ALL
  SELECT exit_time, exit_gate, 'OUT', vehicle_type, person_type FROM v_an_sessions WHERE exit_time IS NOT NULL
)
SELECT DATE(t) AS stat_date, gate, vehicle_type, person_type,
       SUM(direction = 'IN') AS entries, SUM(direction = 'OUT') AS exits
FROM traffic
GROUP BY stat_date, gate, vehicle_type, person_type
ORDER BY stat_date DESC, gate, vehicle_type, person_type
LIMIT 30;

-- 2. Daily total per gate with 7-day moving average (latest 14 rows)
WITH traffic AS (
  SELECT entry_time AS t, entry_gate AS gate FROM v_an_sessions
  UNION ALL
  SELECT exit_time, exit_gate FROM v_an_sessions WHERE exit_time IS NOT NULL
), daily AS (
  SELECT DATE(t) AS stat_date, gate, COUNT(*) AS total FROM traffic GROUP BY stat_date, gate
)
SELECT stat_date, gate, total,
       ROUND(SUM(total) OVER (PARTITION BY gate ORDER BY stat_date
                              RANGE BETWEEN INTERVAL 6 DAY PRECEDING AND CURRENT ROW) / 7, 1) AS avg_7_days
FROM daily
ORDER BY stat_date DESC, gate
LIMIT 14;

-- 3. Monthly detail
WITH traffic AS (
  SELECT entry_time AS t, entry_gate AS gate, 'IN' AS direction, vehicle_type, person_type FROM v_an_sessions
  UNION ALL
  SELECT exit_time, exit_gate, 'OUT', vehicle_type, person_type FROM v_an_sessions WHERE exit_time IS NOT NULL
)
SELECT DATE_FORMAT(t, '%Y-%m') AS stat_month, gate, vehicle_type, person_type,
       SUM(direction = 'IN') AS entries, SUM(direction = 'OUT') AS exits
FROM traffic
GROUP BY stat_month, gate, vehicle_type, person_type
ORDER BY stat_month, gate, vehicle_type, person_type;

-- 4. Monthly total per gate: change from previous month and running total in the year
WITH traffic AS (
  SELECT entry_time AS t, entry_gate AS gate FROM v_an_sessions
  UNION ALL
  SELECT exit_time, exit_gate FROM v_an_sessions WHERE exit_time IS NOT NULL
), monthly AS (
  SELECT YEAR(t) AS stat_year, MONTH(t) AS stat_month, gate, COUNT(*) AS total
  FROM traffic GROUP BY stat_year, stat_month, gate
)
SELECT stat_year, stat_month, gate, total,
       ROUND(100 * (total - LAG(total) OVER w) / LAG(total) OVER w, 1) AS change_pct,
       SUM(total) OVER (PARTITION BY gate, stat_year ORDER BY stat_month) AS running_total
FROM monthly
WINDOW w AS (PARTITION BY gate ORDER BY stat_year, stat_month)
ORDER BY stat_year, stat_month, gate;

-- 5. Yearly, with each group's share of that year
WITH traffic AS (
  SELECT entry_time AS t, entry_gate AS gate, 'IN' AS direction, vehicle_type, person_type FROM v_an_sessions
  UNION ALL
  SELECT exit_time, exit_gate, 'OUT', vehicle_type, person_type FROM v_an_sessions WHERE exit_time IS NOT NULL
)
SELECT YEAR(t) AS stat_year, gate, vehicle_type, person_type,
       SUM(direction = 'IN') AS entries, SUM(direction = 'OUT') AS exits,
       ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY YEAR(t)), 1) AS share_pct
FROM traffic
GROUP BY stat_year, gate, vehicle_type, person_type
ORDER BY stat_year, share_pct DESC;
