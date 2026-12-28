"""Analytical queries for the Admin and Analyst dashboards.

Reads only from the anonymized analyst views (v_an_sessions, v_an_events, v_an_alerts)
so both cf_admin and cf_analyst can call every helper with zero schema or grant changes.
Converts Dates and Decimals to plain Python types ready for JSON/Chart.js.
"""
from datetime import date, timedelta

VALID_RANGES = (7, 14, 30, 90)
AVG_LEAD = 6           # days before the window that a 7-day average needs
MONTHS_CHARTED = 12    # the table lists every month


def normalize_days(raw):
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return 14
    return val if val in VALID_RANGES else 14


def list_gates(conn):
    """Distinct gate names observed in sessions or events."""
    cur = conn.cursor()
    cur.execute(
        "SELECT DISTINCT gate_name FROM ("
        "  SELECT entry_gate AS gate_name FROM v_an_sessions "
        "  UNION SELECT exit_gate FROM v_an_sessions WHERE exit_gate IS NOT NULL "
        "  UNION SELECT gate_name FROM v_an_events"
        ") g ORDER BY gate_name"
    )
    gates = [row[0] for row in cur.fetchall() if row[0]]
    cur.close()
    return gates


def _pivot_stacked(rows, cat_key, series_key, value_key="n"):
    """Build {labels, datasets} for a stacked Chart.js bar chart."""
    cats = sorted({r[cat_key] for r in rows})
    series_names = sorted({r[series_key] for r in rows})
    lookup = {(r[cat_key], r[series_key]): int(r[value_key]) for r in rows}
    datasets = [
        {"label": name, "data": [lookup.get((c, name), 0) for c in cats]}
        for name in series_names
    ]
    return {"labels": cats, "datasets": datasets}


def _daily_series(rows_in, rows_out, days, include_avg7=False):
    """Zero-fill daily entries/exits across the trailing `days` window.

    With include_avg7 the rows must also cover the AVG_LEAD days before the window: they feed the
    7-day average of the first days shown, and are not shown themselves.
    """
    lead = AVG_LEAD if include_avg7 else 0
    start = date.today() - timedelta(days=days - 1 + lead)
    map_in = {str(r["day"]): int(r["n"]) for r in rows_in}
    map_out = {str(r["day"]): int(r["n"]) for r in rows_out}

    labels, entries, exits, totals = [], [], [], []
    for i in range(days + lead):
        d_str = str(start + timedelta(days=i))
        e_in = map_in.get(d_str, 0)
        e_out = map_out.get(d_str, 0)
        labels.append(d_str)
        entries.append(e_in)
        exits.append(e_out)
        totals.append(e_in + e_out)

    result = {
        "labels": labels[lead:],
        "short_labels": [lbl[5:] for lbl in labels[lead:]],  # MM-DD for compact x-axes
        "entries": entries[lead:],
        "exits": exits[lead:],
    }
    if include_avg7:
        result["avg_7d"] = [round(sum(totals[i - AVG_LEAD:i + 1]) / 7.0, 1)
                            for i in range(lead, len(totals))]
    return result


def _long_term(conn, gate=None):
    """Traffic per month and per year (FR14) and deliveries per month (FR15).

    Covers the whole history, not the selected date range; the gate filter applies.
    Entries count at the entry gate, exits at the exit gate, as in sql/reports_traffic.sql.
    """
    entry_where = " WHERE entry_gate = %s" if gate else ""
    exit_where = " AND exit_gate = %s" if gate else ""
    cur = conn.cursor(dictionary=True)
    cur.execute(
        "SELECT YEAR(t) AS y, MONTH(t) AS m, vehicle_type, person_type, "
        "       SUM(is_in) AS entries, SUM(1 - is_in) AS exits "
        "FROM (SELECT entry_time AS t, 1 AS is_in, vehicle_type, person_type "
        f"      FROM v_an_sessions{entry_where} "
        "      UNION ALL "
        "      SELECT exit_time, 0, vehicle_type, person_type "
        f"      FROM v_an_sessions WHERE exit_time IS NOT NULL{exit_where}) traffic "
        "GROUP BY y, m, vehicle_type, person_type",
        (gate, gate) if gate else (),
    )
    rows = cur.fetchall()
    cur.close()

    months, groups, year_totals = {}, {}, {}
    for r in rows:
        n_in, n_out = int(r["entries"]), int(r["exits"])
        month = months.setdefault((r["y"], r["m"]), {"entries": 0, "exits": 0, "deliveries": 0})
        month["entries"] += n_in
        month["exits"] += n_out
        if r["person_type"] == "DELIVERY":
            month["deliveries"] += n_in
        group = groups.setdefault((r["y"], r["vehicle_type"], r["person_type"]),
                                  {"entries": 0, "exits": 0})
        group["entries"] += n_in
        group["exits"] += n_out
        year_totals[r["y"]] = year_totals.get(r["y"], 0) + n_in + n_out

    monthly = []
    if months:
        (y, m), last = min(months), max(months)
        previous = None
        while (y, m) <= last:                # a month without traffic is shown as 0
            row = months.get((y, m), {"entries": 0, "exits": 0, "deliveries": 0})
            total = row["entries"] + row["exits"]
            change = round(100.0 * (total - previous) / previous, 1) if previous else None
            monthly.append({"month": f"{y}-{m:02d}", **row, "total": total, "change_pct": change})
            previous = total
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)

    yearly = [
        {"year": y, "vehicle_type": v, "person_type": p, **n,
         "share_pct": round(100.0 * (n["entries"] + n["exits"]) / year_totals[y], 1)}
        for (y, v, p), n in groups.items()
    ]
    yearly.sort(key=lambda r: (-r["year"], -(r["entries"] + r["exits"]), r["vehicle_type"], r["person_type"]))
    return monthly, yearly


def get_admin_dashboard(conn):
    """Operational snapshot for /admin: 4 KPIs + 3 charts."""
    cur = conn.cursor(dictionary=True)

    cur.execute(
        "SELECT COUNT(*) AS on_campus, "
        "       COALESCE(SUM(overstayed = 1), 0) AS overstaying "
        "FROM v_an_sessions WHERE exit_time IS NULL"
    )
    sess_kpi = cur.fetchone() or {}

    cur.execute(
        "SELECT COUNT(*) AS open_alerts FROM v_an_alerts WHERE resolved_at IS NULL"
    )
    alert_kpi = cur.fetchone() or {}

    cur.execute(
        "SELECT COUNT(*) AS rejected_today FROM v_an_events "
        "WHERE result = 'REJECTED' AND event_time >= CURDATE()"
    )
    rej_kpi = cur.fetchone() or {}

    # Vehicles on campus stacked by vehicle_type x person_type
    cur.execute(
        "SELECT vehicle_type, person_type, COUNT(*) AS n "
        "FROM v_an_sessions WHERE exit_time IS NULL "
        "GROUP BY vehicle_type, person_type "
        "ORDER BY vehicle_type, person_type"
    )
    on_campus_rows = cur.fetchall()

    # Last 14 days entries & exits
    cur.execute(
        "SELECT DATE(entry_time) AS day, COUNT(*) AS n "
        "FROM v_an_sessions WHERE entry_time >= CURDATE() - INTERVAL 13 DAY "
        "GROUP BY DATE(entry_time)"
    )
    in_rows = cur.fetchall()
    cur.execute(
        "SELECT DATE(exit_time) AS day, COUNT(*) AS n "
        "FROM v_an_sessions WHERE exit_time IS NOT NULL "
        "  AND exit_time >= CURDATE() - INTERVAL 13 DAY "
        "GROUP BY DATE(exit_time)"
    )
    out_rows = cur.fetchall()

    # Alerts split by Open vs Resolved
    cur.execute(
        "SELECT alert_type, "
        "       COALESCE(SUM(resolved_at IS NULL), 0) AS open_n, "
        "       COALESCE(SUM(resolved_at IS NOT NULL), 0) AS resolved_n "
        "FROM v_an_alerts GROUP BY alert_type ORDER BY COUNT(*) DESC, alert_type"
    )
    alert_rows = cur.fetchall()
    cur.close()

    daily = _daily_series(in_rows, out_rows, days=14, include_avg7=False)
    kpis = {
        "on_campus": int(sess_kpi.get("on_campus") or 0),
        "overstaying": int(sess_kpi.get("overstaying") or 0),
        "open_alerts": int(alert_kpi.get("open_alerts") or 0),
        "rejected_today": int(rej_kpi.get("rejected_today") or 0),
    }
    chart = {
        "campus": _pivot_stacked(on_campus_rows, "vehicle_type", "person_type"),
        "daily": {
            "labels": daily["short_labels"],
            "entries": daily["entries"],
            "exits": daily["exits"],
        },
        "alerts": {
            "labels": [r["alert_type"] for r in alert_rows],
            "open": [int(r["open_n"]) for r in alert_rows],
            "resolved": [int(r["resolved_n"]) for r in alert_rows],
        },
    }
    return {"kpis": kpis, "chart": chart}


def get_analyst_dashboard(conn, days=14, gate=None):
    """Deep-dive traffic analytics (FR12, FR14, FR15) for /analyst."""
    days = normalize_days(days)
    gates = list_gates(conn)
    if gate not in gates:
        gate = None

    interval_days = days - 1
    cur = conn.cursor(dictionary=True)

    # Gate clauses (parameterized)
    entry_gate_sql = " AND entry_gate = %s" if gate else ""
    exit_gate_sql = " AND exit_gate = %s" if gate else ""
    event_gate_sql = " AND gate_name = %s" if gate else ""
    gate_arg = (gate,) if gate else ()

    # KPIs in window
    cur.execute(
        f"SELECT COUNT(*) AS total_entries, "
        f"       ROUND(AVG(CASE WHEN exit_time IS NOT NULL THEN dwell_minutes END)) AS avg_dwell, "
        f"       COALESCE(SUM(overstayed = 1), 0) AS overstayed "
        f"FROM v_an_sessions "
        f"WHERE entry_time >= CURDATE() - INTERVAL %s DAY{entry_gate_sql}",
        (interval_days, *gate_arg),
    )
    kpi_s = cur.fetchone() or {}

    cur.execute(
        f"SELECT COUNT(*) AS total_events, "
        f"       COALESCE(SUM(result = 'REJECTED'), 0) AS rejected_events "
        f"FROM v_an_events "
        f"WHERE event_time >= CURDATE() - INTERVAL %s DAY{event_gate_sql}",
        (interval_days, *gate_arg),
    )
    kpi_e = cur.fetchone() or {}
    total_events = int(kpi_e.get("total_events") or 0)
    rejected_events = int(kpi_e.get("rejected_events") or 0)
    reject_rate = round(100.0 * rejected_events / total_events, 1) if total_events else 0.0

    # 1. Daily entries/exits + 7-day moving average (FR14)
    cur.execute(
        f"SELECT DATE(entry_time) AS day, COUNT(*) AS n "
        f"FROM v_an_sessions "
        f"WHERE entry_time >= CURDATE() - INTERVAL %s DAY{entry_gate_sql} "
        f"GROUP BY DATE(entry_time)",
        (interval_days + AVG_LEAD, *gate_arg),
    )
    in_rows = cur.fetchall()
    cur.execute(
        f"SELECT DATE(exit_time) AS day, COUNT(*) AS n "
        f"FROM v_an_sessions "
        f"WHERE exit_time IS NOT NULL "
        f"  AND exit_time >= CURDATE() - INTERVAL %s DAY{exit_gate_sql} "
        f"GROUP BY DATE(exit_time)",
        (interval_days + AVG_LEAD, *gate_arg),
    )
    out_rows = cur.fetchall()
    daily = _daily_series(in_rows, out_rows, days=days, include_avg7=True)

    daily_table = [
        {
            "day": daily["labels"][i],
            "entries": daily["entries"][i],
            "exits": daily["exits"][i],
            "avg_7d": daily["avg_7d"][i],
        }
        for i in range(len(daily["labels"]) - 1, -1, -1)
    ]

    # 2. Peak hours (FR15)
    cur.execute(
        f"SELECT HOUR(entry_time) AS hour_of_day, COUNT(*) AS n "
        f"FROM v_an_sessions "
        f"WHERE entry_time >= CURDATE() - INTERVAL %s DAY{entry_gate_sql} "
        f"GROUP BY HOUR(entry_time)",
        (interval_days, *gate_arg),
    )
    hour_map = {int(r["hour_of_day"]): int(r["n"]) for r in cur.fetchall()}
    hour_labels = [f"{h:02d}:00" for h in range(24)]
    hour_values = [hour_map.get(h, 0) for h in range(24)]
    peak_hour_val = max(hour_values) if hour_values else 0

    # 3. Vehicles on campus now (FR12)
    cur.execute(
        f"SELECT vehicle_type, person_type, COUNT(*) AS n "
        f"FROM v_an_sessions "
        f"WHERE exit_time IS NULL{entry_gate_sql} "
        f"GROUP BY vehicle_type, person_type "
        f"ORDER BY vehicle_type, person_type",
        gate_arg,
    )
    on_campus = [
        {"vehicle_type": r["vehicle_type"], "person_type": r["person_type"], "n": int(r["n"])}
        for r in cur.fetchall()
    ]

    # 4. Average dwell time & overstayed by person type (FR15)
    cur.execute(
        f"SELECT person_type, "
        f"       ROUND(AVG(dwell_minutes)) AS avg_minutes, "
        f"       COALESCE(SUM(overstayed = 1), 0) AS overstayed "
        f"FROM v_an_sessions "
        f"WHERE exit_time IS NOT NULL "
        f"  AND entry_time >= CURDATE() - INTERVAL %s DAY{entry_gate_sql} "
        f"GROUP BY person_type "
        f"ORDER BY avg_minutes DESC, person_type",
        (interval_days, *gate_arg),
    )
    dwell_rows = cur.fetchall()

    # 5. Rejected scans by reason (FR15)
    cur.execute(
        f"SELECT COALESCE(reject_reason, 'UNKNOWN') AS reason, COUNT(*) AS n "
        f"FROM v_an_events "
        f"WHERE result = 'REJECTED' "
        f"  AND event_time >= CURDATE() - INTERVAL %s DAY{event_gate_sql} "
        f"GROUP BY COALESCE(reject_reason, 'UNKNOWN') "
        f"ORDER BY n DESC, reason "
        f"LIMIT 8",
        (interval_days, *gate_arg),
    )
    reject_rows = cur.fetchall()

    # 6. Cross-gate exits table (FR15)
    cur.execute(
        f"SELECT entry_gate, exit_gate, COUNT(*) AS exits "
        f"FROM v_an_sessions "
        f"WHERE cross_gate = 1 "
        f"  AND entry_time >= CURDATE() - INTERVAL %s DAY{entry_gate_sql} "
        f"GROUP BY entry_gate, exit_gate "
        f"ORDER BY exits DESC, entry_gate, exit_gate "
        f"LIMIT 20",
        (interval_days, *gate_arg),
    )
    cross_gate = [
        {"entry_gate": r["entry_gate"], "exit_gate": r["exit_gate"], "exits": int(r["exits"])}
        for r in cur.fetchall()
    ]
    cur.close()

    # 7. Traffic per month and year (FR14), deliveries per month (FR15)
    monthly, yearly = _long_term(conn, gate)
    charted = monthly[-MONTHS_CHARTED:]

    dwell = [
        {"person_type": r["person_type"], "avg_minutes": int(r["avg_minutes"] or 0),
         "overstayed": int(r["overstayed"] or 0)}
        for r in dwell_rows
    ]
    kpis = {
        "total_entries": int(kpi_s.get("total_entries") or 0),
        "avg_dwell": int(kpi_s["avg_dwell"]) if kpi_s.get("avg_dwell") is not None else None,
        "overstayed": int(kpi_s.get("overstayed") or 0),
        "reject_rate": reject_rate,
        "rejected_events": rejected_events,
        "total_events": total_events,
    }
    chart = {
        "daily": {
            "labels": daily["short_labels"],
            "entries": daily["entries"],
            "exits": daily["exits"],
            "avg_7d": daily["avg_7d"],
        },
        "hours": {
            "labels": hour_labels,
            "values": hour_values,
            "peak": peak_hour_val,
        },
        "campus": _pivot_stacked(on_campus, "vehicle_type", "person_type"),
        "dwell": {
            "labels": [r["person_type"] for r in dwell],
            "avg_minutes": [r["avg_minutes"] for r in dwell],
        },
        "monthly": {
            "labels": [r["month"] for r in charted],
            "entries": [r["entries"] for r in charted],
            "exits": [r["exits"] for r in charted],
        },
        "deliveries": {
            "labels": [r["month"] for r in charted],
            "values": [r["deliveries"] for r in charted],
        },
        "rejects": {
            "labels": [r["reason"] for r in reject_rows],
            "values": [int(r["n"]) for r in reject_rows],
        },
    }
    return {
        "days": days,
        "gate": gate,
        "gates": gates,
        "valid_ranges": VALID_RANGES,
        "kpis": kpis,
        "chart": chart,
        "on_campus": on_campus,
        "daily_table": daily_table,
        "cross_gate": cross_gate,
        "dwell": dwell,
        "monthly": monthly[::-1],
        "yearly": yearly,
    }
