USE campusflow;
-- FR12: vehicles on campus by vehicle type and person type
SELECT vehicle_type, person_type, COUNT(*) AS on_campus
FROM v_an_sessions WHERE exit_time IS NULL GROUP BY vehicle_type, person_type;

-- FR14: entries per month and gate, with change from the previous month (window function)
SELECT month, entry_gate, entries,
       entries - LAG(entries) OVER (PARTITION BY entry_gate ORDER BY month) AS change_vs_prev
FROM (SELECT DATE_FORMAT(entry_time, '%Y-%m') AS month, entry_gate, COUNT(*) AS entries
      FROM v_an_sessions GROUP BY month, entry_gate) m
ORDER BY month, entry_gate;

-- FR15: peak hours
SELECT HOUR(entry_time) AS hour_of_day, COUNT(*) AS entries
FROM v_an_sessions GROUP BY hour_of_day ORDER BY entries DESC LIMIT 5;

-- FR15: average dwell time
SELECT person_type, ROUND(AVG(dwell_minutes)) AS avg_minutes, SUM(overstayed) AS overstayed
FROM v_an_sessions WHERE exit_time IS NOT NULL GROUP BY person_type;

-- FR15: cross-gate exits
SELECT entry_gate, exit_gate, COUNT(*) AS exits
FROM v_an_sessions WHERE cross_gate = 1 GROUP BY entry_gate, exit_gate;

-- FR15: delivery traffic per month
SELECT DATE_FORMAT(entry_time, '%Y-%m') AS month, COUNT(*) AS deliveries
FROM v_an_sessions WHERE person_type = 'DELIVERY' GROUP BY month ORDER BY month;

-- rejected scans and alerts
SELECT reject_reason, COUNT(*) AS n FROM v_an_events WHERE result = 'REJECTED' GROUP BY reject_reason;
SELECT alert_type, COUNT(*) AS n, ROUND(AVG(minutes_to_resolve)) AS avg_minutes
FROM v_an_alerts GROUP BY alert_type;
