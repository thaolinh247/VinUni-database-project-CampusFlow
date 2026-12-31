"""State-based Phase A parking-policy schema/data migration."""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import config
from parking_policy_manifest import OPERATIONS, AREAS


def norm(sql):
    sql = sql.lower().replace("`", "")
    sql = re.sub(r"\bboolean\b", "tinyint(1)", sql)
    sql = re.sub(r"\bint\b", "int", sql)
    sql = re.sub(r"\s+", " ", sql).strip()
    sql = re.sub(r"\s*([(),])\s*", r"\1", sql)
    while sql.startswith("(") and sql.endswith(")"):
        depth = 0
        encloses = True
        for i, ch in enumerate(sql):
            depth += (ch == "(") - (ch == ")")
            if depth == 0 and i != len(sql) - 1:
                encloses = False
                break
        if not encloses: break
        sql = sql[1:-1]
    return sql


def norm_check(sql):
    sql = sql.lower().replace("`", "")
    sql = re.sub(r"\(\s*([a-z_][a-z0-9_]*)\s+is\s+null\s*\)", r"\1 is null", sql)
    sql = re.sub(r"\(\s*([a-z_][a-z0-9_]*)\s*=\s*true\s*\)", r"\1 = true", sql)
    return norm(sql)


def clauses(create_sql):
    """Split CREATE TABLE body on top-level commas; preserve clause order/content."""
    start = create_sql.find("(")
    if start < 0: raise ValueError("CREATE TABLE has no body")
    depth, quote, items, mark = 0, None, [], start + 1
    i = start + 1
    while i < len(create_sql):
        ch = create_sql[i]
        if quote:
            if ch == "\\" and quote in "'\"": i += 2; continue
            if ch == quote:
                if i + 1 < len(create_sql) and create_sql[i + 1] == quote: i += 2; continue
                quote = None
        elif ch in "'\"`": quote = ch
        elif ch == "(": depth += 1
        elif ch == ")":
            if depth == 0:
                items.append(create_sql[mark:i].strip()); return items
            depth -= 1
        elif ch == "," and depth == 0:
            items.append(create_sql[mark:i].strip()); mark = i + 1
        i += 1
    raise ValueError("unterminated CREATE TABLE body")


def table_match(cur, op):
    cur.execute("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA='campusflow' AND TABLE_NAME=%s", (op.target,))
    if cur.fetchone() is None: return "ABSENT", "table absent", None
    cur.execute("SHOW CREATE TABLE `campusflow`.`" + op.target + "`")
    row = cur.fetchone()
    if not row: return "UNKNOWN_MISMATCH", "table exists in metadata but SHOW CREATE returned no definition", None
    actual = row.get("Create Table") or list(row.values())[1]
    expected_parts = clauses(op.sql)
    actual_parts = clauses(actual)
    charset = re.search(r"default\s+charset\s*=\s*(\w+)", actual, re.I)
    collation = re.search(r"collate\s*=\s*(\w+)", actual, re.I)
    # CampusFlow's schema.sql establishes this default for tables whose DDL omits it.
    effective_charset = charset.group(1).lower() if charset else "utf8mb4"
    effective_collation = collation.group(1).lower() if collation else "utf8mb4_0900_ai_ci"
    exp_norm = [norm_table_clause(x, effective_charset, effective_collation) for x in expected_parts]
    act_norm = [norm_table_clause(x, effective_charset, effective_collation) for x in actual_parts]
    missing = list(exp_norm)
    extras = []
    for clause in act_norm:
        if clause in missing:
            missing.remove(clause)
        else:
            extras.append(clause)
    if extras:
        allowed = implicit_fk_indexes(expected_parts, actual_parts)
        extras = [x for x in extras if x not in allowed]
    if missing or extras:
        return "UNKNOWN_MISMATCH", f"table clauses differ; missing={missing!r}; unexpected={extras!r}", actual
    expected_engine = re.search(r"engine\s*=\s*(\w+)", op.sql, re.I)
    actual_engine = re.search(r"engine\s*=\s*(\w+)", actual, re.I)
    if not expected_engine or not actual_engine or expected_engine.group(1).lower() != actual_engine.group(1).lower():
        return "UNKNOWN_MISMATCH", "table engine differs", actual
    return "TARGET_MATCH", "all normalized table clauses and engine match", actual


def norm_table_clause(clause, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"):
    raw = clause
    check = re.match(r"(?is)^\s*constraint\s+`?([\w]+)`?\s+check\s*\((.*)\)\s*$", raw.strip())
    if check:
        expr = canonical_check(check.group(2), charset, collation)
        return f"constraint {check.group(1).lower()} check({expr})"
    raw = raw.lower().replace("`", "")
    # Numeric literals may be quoted by SHOW CREATE. Coerce only for numeric columns.
    if re.match(r"^\s*[\w]+\s+(?:tinyint|smallint|mediumint|int|bigint|decimal|numeric|float|double)\b", raw, re.I):
        raw = re.sub(r"(\bdefault\s*)'([+-]?\d+(?:\.\d+)?)'", r"\1\2", raw, flags=re.I)
    # Nullable definitions may render as NULL, DEFAULT NULL, or no explicit
    # nullable token. NOT NULL remains untouched and is always compared.
    nullable = bool(re.match(r"^\s*[\w]+\s+", raw)) and not re.search(r"\bnot\s+null\b", raw)
    if nullable:
        raw = re.sub(r"\s+default\s+null\b", "", raw, flags=re.I)
        raw = re.sub(r"\s+null\s*$", "", raw, flags=re.I)
    raw = re.sub(r"if\(\(([^()]*)\),", r"if(\1,", raw)
    raw = re.sub(r"\(([a-z_][a-z0-9_]*\s*\+\s*interval\s+\d+\s+day)\)", r"\1", raw)
    raw = re.sub(r"(check\s*)\(\((.*)\)\)\s*$", r"\1(\2)", raw, flags=re.I)
    return norm(raw)


def canonical_check(expr, charset, collation):
    expr = expr.strip()
    expr = re.sub(r"\(\s*([a-z_][a-z0-9_]*\s*[+-]\s*interval\s+\d+\s+day)\s*\)", r"\1", expr, flags=re.I)
    while _wrapped(expr): expr = expr[1:-1].strip()
    expr = re.sub(r"(?is)_([a-z0-9]+)('(?:''|\\.|[^'])*')", lambda m: _charset_literal(m, charset, collation), expr)
    expr = re.sub(r"`", "", expr).lower()
    # MySQL may parenthesize individual predicates. Recurse on top-level OR/AND
    # groups so operator precedence is retained rather than deleting all parens.
    parts = _split_boolean(expr, "or")
    if parts:
        return "or(" + ",".join(canonical_check(p, charset, collation) for p in parts) + ")"
    parts = _split_boolean(expr, "and")
    if parts:
        return "and(" + ",".join(canonical_check(p, charset, collation) for p in parts) + ")"
    while _wrapped(expr): expr = expr[1:-1].strip()
    value = re.sub(r"\s+", "", expr)
    value = re.sub(r"\(([a-z_][a-z0-9_]*[+-]interval\d+day)\)", r"\1", value)
    return value


def _charset_literal(match, charset, collation):
    introduced, literal = match.group(1).lower(), match.group(2)
    if introduced != charset.lower():
        return match.group(0)
    content = literal[1:-1].replace("''", "'")
    if collation.lower().endswith("_ci"):
        content = content.casefold()
    content = content.replace("'", "''")
    return "'" + content + "'"


def _wrapped(text):
    if len(text) < 2 or text[0] != "(" or text[-1] != ")": return False
    depth, quote = 0, None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                if i + 1 < len(text) and text[i + 1] == quote: i += 2; continue
                quote = None
        elif ch in "'\"": quote = ch
        elif ch == "(": depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and i != len(text) - 1: return False
        i += 1
    return depth == 0


def _split_boolean(text, operator):
    parts, start, depth, quote = [], 0, 0, None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                if i + 1 < len(text) and text[i + 1] == quote: i += 2; continue
                quote = None
        elif ch in "'\"": quote = ch
        elif ch == "(": depth += 1
        elif ch == ")": depth -= 1
        elif depth == 0 and text[i:i + len(operator)].lower() == operator:
            before = text[i - 1] if i else " "
            after = text[i + len(operator)] if i + len(operator) < len(text) else " "
            if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
                parts.append(text[start:i].strip()); start = i + len(operator); i = start; continue
        i += 1
    if parts:
        parts.append(text[start:].strip())
        return parts
    return []


def implicit_fk_indexes(expected_parts, actual_parts):
    """Return only MySQL-added FK-support indexes absent from source DDL.

    An extra index is accepted only when its name equals an expected FK constraint,
    its ordered columns exactly equal that FK's local columns, and no explicit
    expected index already supports that ordered FK prefix.
    """
    expected_indexes = {}
    expected_fks = {}
    actual_indexes = {}
    for raw in expected_parts:
        s = norm(raw)
        m = re.match(r"(?:unique\s+)?key\s+([a-z0-9_]+)\s*\(([^)]*)\)", s)
        if m: expected_indexes[m.group(1)] = tuple(m.group(2).split(","))
        m = re.match(r"constraint\s+([a-z0-9_]+)\s+foreign\s+key\s*\(([^)]*)\)", s)
        if m: expected_fks[m.group(1)] = tuple(m.group(2).split(","))
    for raw in actual_parts:
        s = norm(raw)
        m = re.match(r"(?:unique\s+)?key\s+([a-z0-9_]+)\s*\(([^)]*)\)", s)
        if m: actual_indexes[m.group(1)] = tuple(m.group(2).split(","))
    allowed = set()
    for fk_name, columns in expected_fks.items():
        if actual_indexes.get(fk_name) != columns or fk_name in expected_indexes:
            continue
        covered = any(index_cols[:len(columns)] == columns for index_cols in expected_indexes.values())
        if not covered:
            allowed.add(norm(f"KEY {fk_name} ({','.join(columns)})"))
    return allowed


def alter_match(cur, op):
    if op.target == "persons":
        expected = {"dormitory_resident": ("tinyint(1)", "NO", "0", "", "", "Admin-verified resident student; dormitory parking exemption only")}
        checks = {}
    else:
        expected = {
            "is_electric": ("tinyint(1)", "NO", "0", "", "", ""),
            "campus_service": ("enum('NONE','TAXI','MOTORBIKE_TAXI','RIDE_HAILING')", "NO", "NONE", "", "", ""),
            "battery_type": ("varchar(80)", "YES", None, "", "", ""),
            "required_charger_type": ("varchar(80)", "YES", None, "", "", ""),
        }
        checks = {
            "ck_vehicle_battery_type": "battery_type is null or is_electric = true",
            "ck_vehicle_charger_type": "required_charger_type is null or is_electric = true",
        }
    cur.execute("SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COLUMN_DEFAULT,EXTRA,GENERATION_EXPRESSION,COLUMN_COMMENT FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='campusflow' AND TABLE_NAME=%s", (op.target,))
    rows = {r["COLUMN_NAME"]: r for r in cur.fetchall()}
    present = set(rows) & set(expected)
    cur.execute("SELECT CONSTRAINT_NAME,CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS WHERE CONSTRAINT_SCHEMA='campusflow' AND CONSTRAINT_NAME IN (%s,%s)", tuple(checks) if checks else ("", ""))
    check_rows = {r["CONSTRAINT_NAME"]: norm_check(r["CHECK_CLAUSE"]) for r in cur.fetchall()}
    if not present and not check_rows: return "ABSENT", "all clauses in ALTER statement are absent", None
    if present != set(expected) or (set(check_rows) != set(checks)):
        return "UNKNOWN_MISMATCH", "ALTER statement is only partially present", {"columns": sorted(present), "checks": sorted(check_rows)}
    for name, spec in expected.items():
        row = rows[name]
        column_type = row["COLUMN_TYPE"].lower()
        actual_default = row["COLUMN_DEFAULT"]
        expected_default = spec[2]
        # MySQL 8.0.46 reports ENUM defaults with SQL quotes in some metadata
        # paths, while the semantic default is the unquoted enum member.
        if column_type.startswith("enum("):
            actual_default = enum_default_value(actual_default)
            expected_default = enum_default_value(expected_default)
        got = (column_type, row["IS_NULLABLE"], actual_default, row["EXTRA"], row["GENERATION_EXPRESSION"], row["COLUMN_COMMENT"])
        want = (spec[0].lower(), spec[1], expected_default, spec[3], spec[4], spec[5])
        if got != want: return "UNKNOWN_MISMATCH", f"column {name} has incompatible metadata: expected {want!r}, observed {got!r}", row
    for name, expression in checks.items():
        if check_rows[name] != norm_check(expression): return "UNKNOWN_MISMATCH", f"check {name} expression differs", check_rows[name]
    return "TARGET_MATCH", "all ALTER clauses match exact metadata", None


def enum_default_value(value):
    if value is None: return None
    value = str(value)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        quote = value[0]
        value = value[1:-1].replace(quote + quote, quote).replace("\\'", "'").replace('\\"', '"')
    return value


def classify(conn, op):
    cur = conn.cursor(dictionary=True)
    try:
        if op.kind == "alter": return alter_match(cur, op)
        if op.kind == "table": return table_match(cur, op)
        if op.kind == "seed":
            code = op.target
            expected = next(row for row in AREAS if row[0] == code)
            cur.execute("SELECT 1 FROM information_schema.TABLES WHERE TABLE_SCHEMA='campusflow' AND TABLE_NAME='parking_areas'")
            if cur.fetchone() is None: return "ABSENT", "parking_areas table and this seed are absent", None
            cur.execute("SELECT area_code,area_name,area_type FROM parking_areas WHERE area_code=%s", (code,))
            row = cur.fetchone()
            if row is None: return "ABSENT", "area_code is missing", None
            if (row["area_code"], row["area_name"], row["area_type"]) != expected:
                return "UNKNOWN_MISMATCH", "area_code exists with conflicting name/type", row
            return "TARGET_MATCH", "area_code and values match", row
        return "UNKNOWN_MISMATCH", "operation is outside Phase A", None
    finally: cur.close()


def full_report(conn):
    return [{"operation": op.key, "object": op.target, "state": (v := classify(conn, op))[0], "reason": v[1], "observed": v[2]} for op in OPERATIONS]


def execute_operation(conn, op):
    cur = conn.cursor()
    try:
        if op.kind == "seed":
            row = next(r for r in AREAS if r[0] == op.target)
            cur.execute("INSERT INTO parking_areas (area_code,area_name,area_type) VALUES (%s,%s,%s)", row)
        else:
            cur.execute(op.sql)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally: cur.close()


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("command", choices=("preflight", "apply")); ap.add_argument("--format", choices=("text", "json"), default="text"); args = ap.parse_args()
    conn = config.connect(database_name="campusflow")
    try:
        initial = full_report(conn)
        if args.format == "json": print(json.dumps(initial, indent=2, default=str))
        else:
            for row in initial: print(f"{row['operation']} {row['object']}: {row['state']} — {row['reason']}")
        if args.command == "preflight": return 2 if any(r["state"] == "UNKNOWN_MISMATCH" for r in initial) else 0
        if any(r["state"] == "UNKNOWN_MISMATCH" for r in initial):
            print("Apply stopped: preflight found UNKNOWN_MISMATCH.", file=sys.stderr); return 2
        for op in OPERATIONS:
            state, reason, _ = classify(conn, op)
            if state == "TARGET_MATCH": continue
            if state != "ABSENT":
                print(f"Apply stopped before {op.key}: {state}: {reason}", file=sys.stderr); return 2
            execute_operation(conn, op)
            state, reason, _ = classify(conn, op)
            if state != "TARGET_MATCH":
                print(f"Verification failed after {op.key}: {state}: {reason}", file=sys.stderr); return 2
        return 0
    finally: conn.close()


if __name__ == "__main__": raise SystemExit(main())
