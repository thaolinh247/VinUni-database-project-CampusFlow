import csv
import io
import os
import re
import unicodedata
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import bcrypt
import segno
from dotenv import load_dotenv
from flask import Flask, Response, abort, render_template, request, session, redirect, url_for, flash
from mysql.connector import Error as MySQLError

load_dotenv()          # load .env into os.environ before reading it
import crypto
KEYS = crypto.load_keys()
import db              # run from the project root: python app/web.py
import analytics

DUMMY_HASH = bcrypt.hashpw(b"dummy", bcrypt.gensalt())
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

POOLS = db.make_pools({
    "cf_guard":   os.environ["CF_DB_PASSWORD_GUARD"],
    "cf_owner":   os.environ["CF_DB_PASSWORD_OWNER"],
    "cf_admin":   os.environ["CF_DB_PASSWORD_ADMIN"],
    "cf_analyst": os.environ["CF_DB_PASSWORD_ANALYST"],
    "cf_auth":    os.environ["CF_DB_PASSWORD_AUTH"],
})

app = Flask(__name__)
app.secret_key = os.environ["FLASK_SECRET_KEY"]
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"   # a foreign page's POST does not carry the cookie


@app.before_request
def same_origin_only():
    """CSRF protection: every POST form must come from this site. Applies to every route,
    including routes added later, so templates need no token."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if source is not None and urlsplit(source).netloc != request.host:
        abort(403)


@app.after_request
def no_store(response):
    """Shared gate machines: after logout, Back must not show the old page."""
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


def check_password(password, pw_hash):
    try:
        return bcrypt.checkpw(password.encode(), pw_hash.encode())
    except ValueError:        # broken hash in the database: treat as a wrong password
        return False


def lookup_account(username):
    """(user_id, role, password_hash) of an active account, or None."""
    with db.request_connection(POOLS["cf_auth"], None) as conn:
        _, rows = db.call_proc(conn, "sp_auth_lookup", (username,))
    return rows[0] if rows else None


def authenticate(username, password):
    row = lookup_account(username)
    if row is None:
        check_password(password, DUMMY_HASH.decode())   # spend the same time as a real account
        return None
    user_id, role, pw_hash = row
    if check_password(password, pw_hash):
        return {"user_id": user_id, "role": role}
    return None


@app.route("/")
def index():
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()[:50]
        user = authenticate(username, request.form.get("password", ""))
        if user:
            session.clear()
            session["user_id"] = user["user_id"]
            session["username"] = username
            session["role"] = user["role"]         # GUARD / OWNER / ADMIN / ANALYST
            return redirect(url_for("dashboard"))
        flash("Wrong username or password")
    return render_template("login.html")


def login_required(*roles):
    """Not logged in -> /login. Wrong role -> 403. An account disabled while logged in
    also goes to /login: the database is asked again on every request."""
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            account = lookup_account(session.get("username", ""))
            if account is None or tuple(account[:2]) != (session["user_id"], session["role"]):
                session.clear()
                return redirect(url_for("login"))
            if roles and session["role"] not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapper
    return deco


@app.route("/dashboard")
@login_required()
def dashboard():
    home = {"ADMIN": "admin_home", "OWNER": "owner_home", "GUARD": "guard_home",
            "ANALYST": "analyst_home"}.get(session["role"])
    return redirect(url_for(home))

@app.route("/admin")
@login_required("ADMIN")
def admin_home():
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        data = analytics.get_admin_dashboard(conn)
    return render_template("admin/dashboard.html", **data)


OWNER_COLS = ["vehicle_id", "plate_masked", "vehicle_type", "permit_id",
              "permit_status", "valid_from", "valid_until", "on_campus"]
CODE_COLS = ["code_id", "vehicle_id", "plate_masked", "code_type", "created_at", "expires_at", "state"]

@app.route("/owner")
@login_required("OWNER")
def owner_home():
    with db.request_connection(POOLS["cf_owner"], session["user_id"]) as conn:
        _, rows = db.call_proc(conn, "sp_owner_vehicles", (session["user_id"],))
    vehicles = [dict(zip(OWNER_COLS, r)) for r in rows]
    return render_template("owner/vehicles.html", vehicles=vehicles)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- Admin: people

def read_text(name, max_len, message, required=True):
    """Trimmed text from the form. A name made only of spaces counts as empty."""
    value = " ".join(request.form.get(name, "").split())[:max_len]
    if required and not value:
        raise FormError(message)
    return value


def read_person_name(name, max_len, message):
    """A person's name: letters of any language, spaces, and - ' . between them. This catches a phone or
    plate typed in the wrong box; a misspelled name can only be seen by the guard."""
    value = unicodedata.normalize("NFC", read_text(name, max_len, message)).replace("\u2019", "'")
    if sum(ch.isalpha() for ch in value) < 2 or not all(ch.isalpha() or ch in " -'." for ch in value):
        raise FormError("The name may contain only letters, spaces, hyphens, apostrophes and periods, "
                        "and needs at least two letters")
    return value


def read_sort(columns):
    """(key, direction, SQL column) from ?sort= and ?dir=. The SQL column comes from the given list,
    never from the request; an unknown key means newest first."""
    key = request.args.get("sort")
    if key not in columns:
        return "id", "desc", columns["id"]
    return key, "desc" if request.args.get("dir") == "desc" else "asc", columns[key]


# Admin lists with a plate search: endpoint and the other filters its form sends.
SEARCH_LISTS = {
    "vehicles": ("admin_vehicles", ("vehicle_type_id", "status")),
    "permits": ("admin_permits", ("status",)),
    "blacklist": ("admin_blacklist", ("state",)),
}
PAGE_SIZE = 50


@app.route("/admin/plate-search", methods=["POST"])
@login_required("ADMIN")
def admin_plate_search():
    """Filter form of the lists above. The plate comes in the POST body and the redirect carries only a
    vehicle id, so a plate never appears in a URL (browser history, access logs).
    vehicle=0 means "searched, nothing found": the list is then empty, not unfiltered."""
    if request.form.get("list") not in SEARCH_LISTS:
        abort(400)
    endpoint, filters = SEARCH_LISTS[request.form["list"]]
    query = {k: request.form[k] for k in (*filters, "vehicle", "sort", "dir") if request.form.get(k)}
    text = request.form.get("plate", "").strip()
    if text:                               # a new plate replaces the one searched before
        query["vehicle"] = 0
        try:
            plate_hmac = crypto.plate_hmac(KEYS, crypto.normalize_plate(text))
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute("SELECT MAX(vehicle_id) FROM vehicles WHERE plate_hmac = %s", (plate_hmac,))
                query["vehicle"] = cur.fetchone()[0] or 0
                cur.close()
            if not query["vehicle"]:
                flash("No vehicle has this plate")
        except crypto.InvalidValue:
            flash("Cannot search: invalid plate format, e.g. 29X1-000.01")
    return redirect(url_for(endpoint, **query))


def read_id(name):
    """Whole number from ?name=, or None if missing or malformed. Only ASCII digits, at most 10 (the
    largest id has 10): str.isdigit() also accepts characters such as \u00b2, and int() refuses very
    long text, so both would end in an error page."""
    text = request.args.get(name, "").strip()
    return int(text) if re.fullmatch(r"[0-9]{1,10}", text) else None


def plate_filter(cur):
    """(vehicle id for the links, masked plate, SQL condition, arguments) from ?vehicle=.
    Matches every row with the same plate, so a sold vehicle keeps its history. An id that is
    wrong or unknown gives an empty list, never the full one."""
    if not request.args.get("vehicle", "").strip():
        return "", "", "", []
    vid = read_id("vehicle") or 0
    cur.execute("SELECT plate_hmac, plate_masked FROM vehicles WHERE vehicle_id = %s", (vid,))
    row = cur.fetchone()
    if row is None:
        return "0", "", " AND FALSE", []
    return str(vid), row["plate_masked"], " AND v.plate_hmac = %s", [row["plate_hmac"]]


def fetch_page(cur, columns, source, order, args):
    """(rows, pager) of the page in ?page=; a page out of range gives the nearest one."""
    cur.execute(f"SELECT COUNT(*) AS n {source}", args)
    total = cur.fetchone()["n"]
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(read_id("page") or 1, pages)
    start = (page - 1) * PAGE_SIZE
    cur.execute(f"SELECT {columns} {source} ORDER BY {order} LIMIT %s OFFSET %s", [*args, PAGE_SIZE, start])
    rows = cur.fetchall()
    return rows, {"page": page, "pages": pages, "total": total,
                  "first": start + 1 if rows else 0, "last": start + len(rows)}


def read_email():
    email = request.form.get("email", "").strip().lower()[:255]
    if not EMAIL_RE.fullmatch(email):
        raise FormError("Enter a valid email address")
    return email


@app.route("/admin/persons", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_persons():
    if request.method == "POST":
        try:
            name = read_text("full_name", 100, "Full name is required")
            email = read_email()
            ptype = read_field("person_type_id", int, "Choose a person type")
            phone = request.form.get("phone", "").strip()
            phone_blob = read_field("phone", lambda s: crypto.phone_enc(KEYS, s), "Invalid phone number") \
                if phone else None
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO persons (person_type_id, full_name, email, phone_enc) "
                    "VALUES (%s, %s, %s, %s)", (ptype, name, email, phone_blob))
                conn.commit()
                cur.close()
            flash("Person added")
        except (FormError, MySQLError) as e:
            flash(f"Could not add person: {error_text(e)}")
        return redirect(url_for("admin_persons"))

    # Search, filter and sort. Sort columns come from a whitelist, never from the request.
    q = " ".join(request.args.get("q", "").split())[:100]
    status_q = request.args.get("status", "")
    type_id = read_id("person_type_id")
    type_q = "" if type_id is None else str(type_id)
    sort_q = request.args.get("sort", "id")
    dir_q = "desc" if request.args.get("dir") == "desc" else "asc"
    sort_cols = {"id": "p.person_id", "name": "p.full_name", "email": "p.email",
                 "type": "pt.name", "status": "p.status"}
    order = sort_cols.get(sort_q, "p.person_id")
    if sort_q not in sort_cols:
        sort_q = "id"

    sql = ("SELECT p.person_id, p.full_name, p.email, p.status, pt.name "
           "FROM persons p JOIN person_types pt ON pt.person_type_id = p.person_type_id "
           "WHERE p.person_id > 0")
    args = []
    if q:
        sql += " AND (p.full_name LIKE %s OR p.email LIKE %s)"
        args += [f"%{q}%", f"%{q}%"]
    if status_q in ("ACTIVE", "INACTIVE"):
        sql += " AND p.status = %s"
        args.append(status_q)
    if type_id is not None:
        sql += " AND p.person_type_id = %s"
        args.append(type_id)
    sql += f" ORDER BY {order} {'DESC' if dir_q == 'desc' else 'ASC'}"

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT person_type_id, name FROM person_types "
                    "WHERE name NOT IN ('VISITOR', 'DELIVERY') ORDER BY person_type_id")
        types = cur.fetchall()
        cur.execute(sql, args)
        persons = cur.fetchall()
        cur.close()
    return render_template("admin/persons.html", persons=persons, types=types,
                           q=q, status_q=status_q, type_q=type_q,
                           sort_q=sort_q, dir_q=dir_q)


@app.route("/admin/persons/<int:pid>", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_person_edit(pid):
    if pid == 0:                       # the system account is not editable
        abort(404)
    if request.method == "POST":
        try:
            name = read_text("full_name", 100, "Full name is required")
            email = read_email()
            ptype = read_field("person_type_id", int, "Choose a person type")
            status = request.form.get("status")
            if status not in ("ACTIVE", "INACTIVE"):
                raise FormError("Choose a valid status")
            phone = request.form.get("phone", "").strip()
            dormitory_resident = request.form.get("dormitory_resident") in ("on", "1", "true")
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute("SELECT p.person_id, pt.name FROM persons p "
                            "JOIN person_types pt ON pt.person_type_id=p.person_type_id WHERE p.person_id=%s", (pid,))
                found = cur.fetchone()
                if found is None:
                    raise FormError("Person not found")
                if dormitory_resident and found[1] != "STUDENT":
                    raise FormError("Only a student can be marked as a dormitory resident")
                cur.execute(
                    "UPDATE persons SET person_type_id=%s, full_name=%s, email=%s, status=%s, dormitory_resident=%s "
                    "WHERE person_id=%s", (ptype, name, email, status, dormitory_resident, pid))
                if phone:                  # empty phone = keep the old one
                    cur.execute("UPDATE persons SET phone_enc=%s WHERE person_id=%s",
                                (read_field("phone", lambda s: crypto.phone_enc(KEYS, s),
                                            "Invalid phone number"), pid))
                conn.commit()
                cur.close()
            flash("Saved")
        except (FormError, MySQLError) as e:
            flash(f"Could not save: {error_text(e)}")
        return redirect(url_for("admin_persons"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT p.person_id, p.person_type_id, p.full_name, p.email, p.status, "
                    "p.dormitory_resident, pt.name AS person_type FROM persons p "
                    "JOIN person_types pt ON pt.person_type_id=p.person_type_id WHERE p.person_id=%s", (pid,))
        person = cur.fetchone()
        cur.execute("SELECT person_type_id, name FROM person_types "
                    "WHERE name NOT IN ('VISITOR', 'DELIVERY') ORDER BY person_type_id")
        types = cur.fetchall()
        cur.close()
    if not person:
        abort(404)
    return render_template("admin/person_edit.html", p=person, types=types)


# ---------------------------------------------------------------- Admin: vehicles

@app.route("/admin/vehicles", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_vehicles():
    if request.method == "POST":
        try:
            owner = read_field("owner_person_id", int, "Choose an owner")
            vtype = read_field("vehicle_type_id", int, "Choose a vehicle type")
            is_electric, service, battery, charger = read_vehicle_policy()
            plate = read_plate()
            plate_hmac, plate_enc, masked = crypto.plate_columns(KEYS, plate)
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute("SELECT name FROM vehicle_types WHERE vehicle_type_id=%s", (vtype,))
                kind = cur.fetchone()
                cur.close()
                if kind is None:
                    raise FormError("Choose a valid vehicle type")
                validate_vehicle_service(kind[0], service)
                conn.rollback()
                out, _ = db.call_proc(conn, "sp_register_vehicle",
                                      (session["user_id"], owner, vtype,
                                       plate_hmac, plate_enc, masked, None))
                db.call_proc(conn, "sp_set_vehicle_policy",
                             (session["user_id"], out[6], is_electric, service, battery, charger))
            flash(f"Vehicle {masked} registered (id {out[6]})")
        except (FormError, MySQLError) as e:
            flash(f"Could not register vehicle: {error_text(e)}")
        return redirect(url_for("admin_vehicles"))

    type_id = read_id("vehicle_type_id")
    type_q = "" if type_id is None else str(type_id)
    status_q = request.args.get("status", "")
    # Sort columns come from a whitelist, never from the request. Default: newest first.
    sort_cols = {"id": "v.vehicle_id", "plate": "v.plate_masked", "type": "vt.name",
                 "owner": "p.full_name", "status": "v.status"}
    sort_q = request.args.get("sort")
    dir_q = "desc" if request.args.get("dir") == "desc" else "asc"
    if sort_q not in sort_cols:
        sort_q, dir_q = "id", "desc"
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT person_id, full_name FROM persons "
                    "WHERE status = 'ACTIVE' AND person_id > 0 ORDER BY full_name")
        people = cur.fetchall()
        cur.execute("SELECT vehicle_type_id, name FROM vehicle_types ORDER BY vehicle_type_id")
        vtypes = cur.fetchall()

        vehicle_q, plate_masked, where, args = plate_filter(cur)
        if type_id is not None:
            where += " AND v.vehicle_type_id = %s"
            args.append(type_id)
        if status_q in ("ACTIVE", "RETIRED"):
            where += " AND v.status = %s"
            args.append(status_q)
        vehicles, pager = fetch_page(
            cur, "v.vehicle_id, v.plate_masked, v.status, v.is_electric, v.campus_service, v.battery_type, v.required_charger_type, "
                "vt.name AS vehicle_type, p.full_name AS owner_name",
            "FROM vehicles v "
            "JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id "
            f"LEFT JOIN persons p ON p.person_id = v.owner_person_id WHERE 1=1{where}",
            f"{sort_cols[sort_q]} {dir_q.upper()}, v.vehicle_id DESC", args)
        cur.close()
    return render_template("admin/vehicles.html", vehicles=vehicles, people=people,
                           vtypes=vtypes, vehicle_q=vehicle_q, plate_masked=plate_masked, pager=pager,
                           type_q=type_q, status_q=status_q, sort_q=sort_q, dir_q=dir_q)


@app.route("/admin/vehicles/<int:vid>/parking-policy", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_vehicle_parking_policy(vid):
    if request.method == "POST":
        try:
            is_electric, service, battery, charger = read_vehicle_policy()
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute("SELECT v.vehicle_id, vt.name FROM vehicles v JOIN vehicle_types vt "
                            "ON vt.vehicle_type_id=v.vehicle_type_id WHERE v.vehicle_id=%s AND v.status='ACTIVE'", (vid,))
                vehicle_row = cur.fetchone()
                if vehicle_row is None:
                    abort(404)
                validate_vehicle_service(vehicle_row[1], service)
                cur.execute("UPDATE vehicles SET is_electric=%s, campus_service=%s, battery_type=%s, required_charger_type=%s "
                            "WHERE vehicle_id=%s AND status='ACTIVE'", (is_electric, service, battery, charger, vid))
                conn.commit()
                cur.close()
            flash("Vehicle parking details saved")
        except (FormError, MySQLError) as e:
            flash(f"Could not save vehicle details: {error_text(e)}")
        return redirect(url_for("admin_vehicle_parking_policy", vid=vid))
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT v.vehicle_id, v.plate_masked, v.is_electric, v.campus_service, v.battery_type, v.required_charger_type, "
                    "vt.name AS vehicle_type FROM vehicles v JOIN vehicle_types vt "
                    "ON vt.vehicle_type_id=v.vehicle_type_id WHERE v.vehicle_id=%s AND v.status='ACTIVE'", (vid,))
        vehicle = cur.fetchone()
        cur.close()
    if vehicle is None:
        abort(404)
    return render_template("admin/vehicle_parking_policy.html", v=vehicle)


@app.route("/admin/vehicles/<int:vid>/owner", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_vehicle_owner(vid):
    if request.method == "POST":
        try:
            new_owner = read_field("person_id", int, "Choose an owner")
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor(dictionary=True)
                cur.execute("SELECT owner_person_id FROM vehicles WHERE vehicle_id = %s", (vid,))
                row = cur.fetchone()
                cur.close()
                if row is None:
                    abort(404)
                if row["owner_person_id"] is None:      # guest vehicle: first owner
                    db.call_proc(conn, "sp_assign_owner",
                                 (session["user_id"], vid, new_owner))
                    msg = "Owner assigned"
                else:                                   # sale: old row becomes RETIRED
                    out, _ = db.call_proc(conn, "sp_transfer_vehicle",
                                          (session["user_id"], vid, new_owner, None))
                    msg = f"Ownership transferred, new vehicle id {out[3]}"
            flash(msg)
        except (FormError, MySQLError) as e:
            flash(f"Could not complete: {error_text(e)}")
        return redirect(url_for("admin_vehicles"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT vehicle_id, plate_masked, owner_person_id, status "
                    "FROM vehicles WHERE vehicle_id = %s", (vid,))
        v = cur.fetchone()
        cur.execute("SELECT person_id, full_name FROM persons "
                    "WHERE status = 'ACTIVE' AND person_id > 0 ORDER BY full_name")
        people = cur.fetchall()
        cur.close()
    if not v:
        abort(404)
    return render_template("admin/vehicle_owner.html", v=v, people=people)


# ---------------------------------------------------------------- Admin: permits

@app.route("/admin/permits", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_permits():
    if request.method == "POST":
        try:
            vid = read_field("vehicle_id", int, "Choose a vehicle")
            vfrom_s = request.form.get("valid_from", "").strip()
            vuntil_s = request.form.get("valid_until", "").strip()
            vfrom = datetime.fromisoformat(vfrom_s) if vfrom_s else None     # None = from now
            vuntil = datetime.fromisoformat(vuntil_s) if vuntil_s else None  # None = open-ended
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                out, _ = db.call_proc(conn, "sp_issue_permit",
                                      (session["user_id"], vid, vfrom, vuntil, None))
            flash(f"Permit {out[4]} issued")
        except (FormError, MySQLError, ValueError) as e:
            flash(f"Could not issue permit: {error_text(e)}")
        return redirect(url_for("admin_permits"))

    status_q = request.args.get("status", "")
    sort_q, dir_q, sort_col = read_sort({
        "id": "pm.permit_id", "plate": "v.plate_masked", "owner": "p.full_name",
        "from": "pm.valid_from", "until": "COALESCE(pm.valid_until, '9999-12-31')", "status": "pm.status"})
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT v.vehicle_id, v.plate_masked FROM vehicles v "
                    "WHERE v.status = 'ACTIVE' AND v.owner_person_id IS NOT NULL "
                    "ORDER BY v.vehicle_id")
        vehicles = cur.fetchall()
        vehicle_q, plate_masked, where, args = plate_filter(cur)
        if status_q in ("ACTIVE", "SUSPENDED", "REVOKED"):
            where += " AND pm.status = %s"
            args.append(status_q)
        permits, pager = fetch_page(
            cur, "pm.permit_id, pm.vehicle_id, v.plate_masked, pm.valid_from, pm.valid_until, pm.status, "
                 "p.full_name AS owner_name",
            "FROM permits pm "
            "JOIN vehicles v ON v.vehicle_id = pm.vehicle_id "
            f"LEFT JOIN persons p ON p.person_id = v.owner_person_id WHERE 1=1{where}",
            f"{sort_col} {dir_q.upper()}, pm.permit_id DESC", args)
        cur.close()
    return render_template("admin/permits.html", vehicles=vehicles, permits=permits,
                           vehicle_q=vehicle_q, plate_masked=plate_masked, pager=pager,
                           status_q=status_q, sort_q=sort_q, dir_q=dir_q)


@app.route("/admin/permits/<int:pid>/status", methods=["POST"])
@login_required("ADMIN")
def admin_permit_status(pid):
    status = request.form.get("status")
    if status not in ("ACTIVE", "SUSPENDED", "REVOKED"):
        flash("Invalid status")
        return redirect(url_for("admin_permits"))
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_set_permit_status", (session["user_id"], pid, status))
        flash(f"Permit {pid} set to {status}")
    except MySQLError as e:
        flash(f"Could not change status: {error_text(e)}")
    return redirect(url_for("admin_permits"))


# ---------------------------------------------------------------- Admin: gates and lanes

def gate_lane_rows(conn):
    cur = conn.cursor(dictionary=True)
    cur.execute(
        "SELECT g.gate_id, g.gate_name, g.status AS gate_status, "
        "l.lane_id, l.lane_name, l.direction, l.status AS lane_status "
        "FROM gates g LEFT JOIN gate_lanes l ON l.gate_id = g.gate_id "
        "ORDER BY g.gate_name, g.gate_id, l.direction, l.lane_name, l.lane_id"
    )
    rows = cur.fetchall()
    cur.close()
    return rows


def lane_deactivation_state(conn, gate_id, lane_id, lock=False):
    cur = conn.cursor(dictionary=True)
    suffix = " FOR UPDATE" if lock else ""
    cur.execute(
        "SELECT lane_id, gate_id, lane_name, direction, status FROM gate_lanes "
        "WHERE lane_id = %s AND gate_id = %s" + suffix, (lane_id, gate_id),
    )
    lane = cur.fetchone()
    if lane is None:
        cur.close()
        abort(404)
    cur.execute("SELECT COUNT(DISTINCT vehicle_id) AS inside_count FROM parking_sessions WHERE open_flag = 1")
    inside_count = cur.fetchone()["inside_count"]
    # Another way out: any other OUT lane, also of the same gate, where lane and gate are both active
    # (sp_exit refuses a lane of an inactive gate).
    cur.execute(
        "SELECT EXISTS (SELECT 1 FROM gate_lanes l JOIN gates g ON g.gate_id = l.gate_id "
        "WHERE l.direction = 'OUT' AND l.status = 'ACTIVE' AND g.status = 'ACTIVE' "
        "AND l.lane_id <> %s) AS has_other_out",
        (lane_id,),
    )
    has_other_out = bool(cur.fetchone()["has_other_out"])
    cur.close()
    return lane, inside_count, has_other_out


@app.route("/admin/gates", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_gates():
    if request.method == "POST":
        try:
            gate_name = read_text("gate_name", 50, "Gate name is required")
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute("INSERT INTO gates (gate_name) VALUES (%s)", (gate_name,))
                gate_id = cur.lastrowid
                # One transaction covers the gate and both required default lanes.
                cur.execute(
                    "INSERT INTO gate_lanes (gate_id, lane_name, direction) VALUES "
                    "(%s, 'IN', 'IN'), (%s, 'OUT', 'OUT')", (gate_id, gate_id),
                )
                conn.commit()
                cur.close()
            flash(f"Gate {gate_id} created with IN and OUT lanes")
        except (FormError, MySQLError) as e:
            flash(f"Could not create gate: {error_text(e)}")
        return redirect(url_for("admin_gates"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        gates = gate_lane_rows(conn)
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT COUNT(DISTINCT vehicle_id) AS inside_count FROM parking_sessions WHERE open_flag = 1")
        inside_count = cur.fetchone()["inside_count"]
        cur.close()
    return render_template("admin/gates.html", gates=gates, inside_count=inside_count)


@app.route("/admin/gates/<int:gate_id>/lanes", methods=["POST"])
@login_required("ADMIN")
def admin_lane_create(gate_id):
    try:
        lane_name = read_text("lane_name", 50, "Lane name is required")
        direction = request.form.get("direction", "").strip()
        if direction not in ("IN", "OUT"):
            raise FormError("Choose IN or OUT")
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            cur = conn.cursor()
            cur.execute("SELECT gate_id FROM gates WHERE gate_id = %s", (gate_id,))
            if cur.fetchone() is None:
                abort(404)
            cur.execute(
                "INSERT INTO gate_lanes (gate_id, lane_name, direction) VALUES (%s, %s, %s)",
                (gate_id, lane_name, direction),
            )
            conn.commit()
            cur.close()
        flash(f"Lane added to gate {gate_id}")
    except (FormError, MySQLError) as e:
        flash(f"Could not add lane: {error_text(e)}")
    return redirect(url_for("admin_gates"))


@app.route("/admin/gates/<int:gate_id>/lanes/<int:lane_id>/rename", methods=["POST"])
@login_required("ADMIN")
def admin_lane_rename(gate_id, lane_id):
    try:
        lane_name = read_text("lane_name", 50, "Lane name is required")
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            cur = conn.cursor()
            cur.execute("SELECT lane_id FROM gate_lanes WHERE lane_id = %s AND gate_id = %s FOR UPDATE",
                        (lane_id, gate_id))
            if cur.fetchone() is None:
                abort(404)
            cur.execute("UPDATE gate_lanes SET lane_name = %s WHERE lane_id = %s AND gate_id = %s",
                        (lane_name, lane_id, gate_id))
            conn.commit()
            cur.close()
        flash(f"Lane {lane_id} renamed")
    except (FormError, MySQLError) as e:
        flash(f"Could not rename lane: {error_text(e)}")
    return redirect(url_for("admin_gates"))


@app.route("/admin/gates/<int:gate_id>/lanes/<int:lane_id>/direction", methods=["POST"])
@login_required("ADMIN")
def admin_lane_direction(gate_id, lane_id):
    direction = request.form.get("direction", "").strip()
    if direction not in ("IN", "OUT"):
        flash("Choose IN or OUT")
        return redirect(url_for("admin_gates"))
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            # Same lock and rule as deactivation: turning the last OUT lane into IN also traps vehicles.
            cur = conn.cursor()
            cur.execute("SELECT gate_id FROM gates ORDER BY gate_id FOR UPDATE")
            cur.fetchall()
            lane, inside_count, has_other_out = lane_deactivation_state(conn, gate_id, lane_id, lock=True)
            old_direction = lane["direction"]
            if (old_direction == "OUT" and direction == "IN" and lane["status"] == "ACTIVE"
                    and inside_count and not has_other_out):
                conn.rollback()
                flash(f"Cannot change this OUT lane to IN: {inside_count} vehicle(s) are inside and no other OUT lane is open")
                return redirect(url_for("admin_gates"))
            cur.execute("UPDATE gate_lanes SET direction = %s WHERE lane_id = %s AND gate_id = %s",
                        (direction, lane_id, gate_id))
            conn.commit()
            cur.close()
        flash(f"Lane {lane_id} direction changed from {old_direction} to {direction}")
    except MySQLError as e:
        flash(f"Could not change lane direction: {error_text(e)}")
    return redirect(url_for("admin_gates"))


@app.route("/admin/gates/<int:gate_id>/lanes/<int:lane_id>/deactivate", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_lane_deactivate(gate_id, lane_id):
    if request.method == "GET":
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            lane, inside_count, has_other_out = lane_deactivation_state(conn, gate_id, lane_id)
        if lane["status"] == "INACTIVE":
            flash("This lane is already inactive")
            return redirect(url_for("admin_gates"))
        if lane["direction"] == "OUT" and inside_count and not has_other_out:
            flash(f"Cannot deactivate this OUT lane: {inside_count} vehicle(s) are inside and no other OUT lane is open")
            return redirect(url_for("admin_gates"))
        return render_template("admin/lane_deactivate.html", lane=lane,
                               inside_count=inside_count, has_other_out=has_other_out)

    if request.form.get("confirmed") != "yes":
        flash("Confirm lane deactivation before continuing")
        return redirect(url_for("admin_gates"))
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            # Serialize deactivations that could otherwise each observe the other's OUT lane.
            cur = conn.cursor()
            cur.execute("SELECT gate_id FROM gates ORDER BY gate_id FOR UPDATE")
            cur.fetchall()
            cur.close()
            lane, inside_count, has_other_out = lane_deactivation_state(conn, gate_id, lane_id, lock=True)
            if lane["status"] == "INACTIVE":
                conn.rollback()
                flash("This lane is already inactive")
                return redirect(url_for("admin_gates"))
            if lane["direction"] == "OUT" and inside_count and not has_other_out:
                conn.rollback()
                flash(f"Cannot deactivate this OUT lane: {inside_count} vehicle(s) are inside and no other OUT lane is open")
                return redirect(url_for("admin_gates"))
            cur = conn.cursor()
            cur.execute("UPDATE gate_lanes SET status = 'INACTIVE' WHERE lane_id = %s AND gate_id = %s",
                        (lane_id, gate_id))
            conn.commit()
            cur.close()
        flash(f"Lane {lane_id} deactivated")
    except MySQLError as e:
        flash(f"Could not deactivate lane: {error_text(e)}")
    return redirect(url_for("admin_gates"))



@app.route("/admin/parking")
@login_required("ADMIN")
def admin_parking():
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT area_id, area_code, area_name, area_type, status "
                    "FROM parking_areas ORDER BY area_type, area_name")
        areas = cur.fetchall()
        cur.execute("SELECT r.registration_id, v.plate_masked, r.expected_entry_at, r.expected_exit_at, "
                    "r.notice_deadline_at, r.registered_at, r.session_id, u.username AS registered_by "
                    "FROM parking_registrations r JOIN vehicles v ON v.vehicle_id=r.vehicle_id "
                    "JOIN app_users u ON u.user_id=r.registered_by ORDER BY r.registration_id DESC LIMIT 100")
        registrations = cur.fetchall()
        cur.execute("SELECT pv.violation_id, pv.session_id, v.plate_masked, vt.name AS vehicle_type, "
                    "pv.violation_type, pv.period_no, pv.occurred_at, pv.recorded_by, pv.fee_vnd, pv.fee_fund, "
                    "pv.details, pv.notified_at, pv.relocated_at, pv.relocation_cost_vnd "
                    "FROM parking_violations pv JOIN vehicles v ON v.vehicle_id=pv.vehicle_id "
                    "JOIN vehicle_types vt ON vt.vehicle_type_id=v.vehicle_type_id "
                    "ORDER BY pv.violation_id DESC LIMIT 200")
        violations = cur.fetchall()
        cur.close()
    return render_template("admin/parking.html", areas=areas, registrations=registrations,
                           violations=violations)


@app.route("/admin/parking/violations/<int:violation_id>/relocation", methods=["POST"])
@login_required("ADMIN")
def admin_parking_relocation(violation_id):
    try:
        relocated_at = read_field("relocated_at", datetime.fromisoformat, "Choose the relocation time")
        cost = read_field("relocation_cost_vnd", int, "Enter the relocation cost in VND")
        if cost < 0:
            raise FormError("Relocation cost cannot be negative")
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            cur = conn.cursor()
            cur.execute("UPDATE parking_violations SET relocated_at=%s, relocation_cost_vnd=%s "
                        "WHERE violation_id=%s AND notified_at IS NOT NULL AND notified_at <= %s",
                        (relocated_at, cost, violation_id, relocated_at))
            changed = cur.rowcount
            conn.commit()
            cur.close()
        if not changed:
            raise FormError("Violation not found or relocation must follow its notification")
        flash("Relocation recorded; resulting cost is assigned to the vehicle owner")
    except (FormError, MySQLError) as e:
        flash(f"Could not record relocation: {error_text(e)}")
    return redirect(url_for("admin_parking"))


@app.route("/parking-policy")
@login_required("ADMIN", "GUARD", "OWNER", "ANALYST")
def parking_policy():
    return render_template("parking_policy.html")


# ---------------------------------------------------------------- Admin: access policies

def policy_reference_options(conn):
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT person_type_id, name FROM person_types ORDER BY person_type_id")
    person_types = cur.fetchall()
    cur.execute("SELECT vehicle_type_id, name FROM vehicle_types ORDER BY vehicle_type_id")
    vehicle_types = cur.fetchall()
    cur.execute("SELECT gate_id, gate_name FROM gates ORDER BY gate_name, gate_id")
    gates = cur.fetchall()
    cur.close()
    return person_types, vehicle_types, gates


def parse_policy_form():
    def optional_id(name, label, maximum):
        raw = request.form.get(name, "").strip()
        if not raw:
            return None
        try:
            value = int(raw)
        except ValueError:
            raise FormError(f"Choose a valid {label}") from None
        if not 1 <= value <= maximum:
            raise FormError(f"Choose a valid {label}")
        return value

    def parse_time(name, label):
        raw = request.form.get(name, "").strip()
        if not raw:
            return None
        for fmt in ("%H:%M", "%H:%M:%S"):
            try:
                return datetime.strptime(raw, fmt).strftime("%H:%M:%S")
            except ValueError:
                pass
        raise FormError(f"Enter a valid {label}")

    person_type_id = optional_id("person_type_id", "person type", 255)
    vehicle_type_id = optional_id("vehicle_type_id", "vehicle type", 255)
    gate_id = optional_id("gate_id", "gate", 65535)
    time_from, time_to = parse_time("time_from", "start time"), parse_time("time_to", "end time")
    if (time_from is None) != (time_to is None):
        raise FormError("Enter both time bounds, or leave both empty for all day")
    if time_from is not None and time_from == time_to:
        raise FormError("The start and end time must be different")

    action = request.form.get("action", "").strip()
    status = request.form.get("status", "").strip()
    if action not in ("ALLOW", "DENY"):
        raise FormError("Choose ALLOW or DENY")
    if status not in ("ACTIVE", "INACTIVE"):
        raise FormError("Choose ACTIVE or INACTIVE")
    try:
        priority = int(request.form.get("priority", "").strip())
    except ValueError:
        raise FormError("Priority must be a whole number") from None
    if not 0 <= priority <= 65535:
        raise FormError("Priority must be between 0 and 65535")

    dwell_raw = request.form.get("max_dwell_minutes", "").strip()
    max_dwell_minutes = None
    if dwell_raw:
        try:
            max_dwell_minutes = int(dwell_raw)
        except ValueError:
            raise FormError("Maximum dwell must be a whole number") from None
        if not 1 <= max_dwell_minutes <= 4294967295:
            raise FormError("Maximum dwell must be a positive whole number")
        if action != "ALLOW":
            raise FormError("A maximum dwell limit is only valid for ALLOW policies")

    return (person_type_id, vehicle_type_id, gate_id, time_from, time_to,
            action, priority, max_dwell_minutes, status)


@app.route("/admin/policies")
@login_required("ADMIN")
def admin_policies():
    raw_id = request.args.get("policy_id", "").strip()
    raw_person = request.args.get("person_type_id", "").strip()
    raw_vehicle = request.args.get("vehicle_type_id", "").strip()
    raw_gate = request.args.get("gate_id", "").strip()
    action_q = request.args.get("action", "").strip()
    status_q = request.args.get("status", "").strip()
    sort_q = request.args.get("sort", "priority").strip()
    sort_sql = {
        "priority": "p.priority DESC, p.policy_id ASC",
        "id": "p.policy_id ASC",
        "gate": "(g.gate_name IS NOT NULL) ASC, g.gate_name ASC, p.policy_id ASC",
    }
    if sort_q not in sort_sql:
        sort_q = "priority"

    filters, args, invalid = [], [], False
    for raw, column, maximum in (
        (raw_id, "p.policy_id", 65535), (raw_person, "p.person_type_id", 255),
        (raw_vehicle, "p.vehicle_type_id", 255), (raw_gate, "effective gate", 65535),
    ):
        if not raw:
            continue
        try:
            value = int(raw)
        except ValueError:
            invalid = True
            break
        if not 1 <= value <= maximum:
            invalid = True
            break
        filters.append("(p.gate_id = %s OR p.gate_id IS NULL)" if column == "effective gate"
                       else f"{column} = %s")
        args.append(value)
    if action_q and action_q not in ("ALLOW", "DENY"):
        invalid = True
    elif action_q:
        filters.append("p.action = %s")
        args.append(action_q)
    if status_q and status_q not in ("ACTIVE", "INACTIVE"):
        invalid = True
    elif status_q:
        filters.append("p.status = %s")
        args.append(status_q)

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        person_types, vehicle_types, gates = policy_reference_options(conn)
        policies = []
        if invalid:
            flash("One or more policy filters are invalid")
        else:
            cur = conn.cursor(dictionary=True)
            sql = (
                "SELECT p.policy_id, pt.name AS person_type_name, vt.name AS vehicle_type_name, "
                "p.gate_id, g.gate_name, p.time_from, p.time_to, p.action, p.priority, "
                "p.max_dwell_minutes, p.status, "
                "EXISTS (SELECT 1 FROM parking_sessions s WHERE s.policy_id = p.policy_id) AS is_used "
                "FROM access_policies p "
                "LEFT JOIN person_types pt ON pt.person_type_id = p.person_type_id "
                "LEFT JOIN vehicle_types vt ON vt.vehicle_type_id = p.vehicle_type_id "
                "LEFT JOIN gates g ON g.gate_id = p.gate_id"
            )
            if filters:
                sql += " WHERE " + " AND ".join(filters)
            cur.execute(sql + " ORDER BY " + sort_sql[sort_q], args)
            policies = cur.fetchall()
            cur.close()
    return render_template(
        "admin/policies.html", policies=policies, person_types=person_types,
        vehicle_types=vehicle_types, gates=gates, policy_id_q=raw_id,
        person_type_q=raw_person, vehicle_type_q=raw_vehicle, gate_q=raw_gate,
        action_q=action_q, status_q=status_q, sort_q=sort_q,
    )


@app.route("/admin/policies/new", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_policy_create():
    form = request.form.to_dict() if request.method == "POST" else {}
    if request.method == "POST":
        try:
            values = parse_policy_form()
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO access_policies "
                    "(person_type_id, vehicle_type_id, gate_id, time_from, time_to, "
                    "action, priority, max_dwell_minutes, status) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", values,
                )
                policy_id = cur.lastrowid
                conn.commit()
                cur.close()
            flash(
                f"Policy {policy_id} created. Existing policies were not deactivated; "
                "review active matching rules and their priority before relying on this rule."
            )
            return redirect(url_for("admin_policies"))
        except FormError as e:
            flash(str(e))
        except MySQLError as e:
            flash(f"Could not create policy: {error_text(e)}")
            return redirect(url_for("admin_policy_create"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        person_types, vehicle_types, gates = policy_reference_options(conn)
    return render_template(
        "admin/policy_form.html", person_types=person_types,
        vehicle_types=vehicle_types, gates=gates, form=form,
    )


def policy_for_confirmation(policy_id, action):
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute(
            "SELECT p.policy_id, pt.name AS person_type_name, vt.name AS vehicle_type_name, "
            "p.gate_id, g.gate_name, p.time_from, p.time_to, p.action, p.priority, "
            "p.max_dwell_minutes, p.status FROM access_policies p "
            "LEFT JOIN person_types pt ON pt.person_type_id = p.person_type_id "
            "LEFT JOIN vehicle_types vt ON vt.vehicle_type_id = p.vehicle_type_id "
            "LEFT JOIN gates g ON g.gate_id = p.gate_id WHERE p.policy_id = %s",
            (policy_id,),
        )
        policy = cur.fetchone()
        if policy is not None and action == "delete":
            cur.execute(
                "SELECT EXISTS (SELECT 1 FROM parking_sessions WHERE policy_id = %s) AS is_used",
                (policy_id,),
            )
            policy["is_used"] = bool(cur.fetchone()["is_used"])
        cur.close()
    if policy is None:
        abort(404)
    return policy


@app.route("/admin/policies/<int:policy_id>/deactivate", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_policy_deactivate(policy_id):
    if request.method == "GET":
        return render_template(
            "admin/policy_confirm.html",
            policy=policy_for_confirmation(policy_id, "deactivate"), action="deactivate",
        )
    if request.form.get("confirmed") != "yes":
        flash("Confirm policy deactivation before continuing")
        return redirect(url_for("admin_policies"))
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            cur = conn.cursor()
            cur.execute(
                "UPDATE access_policies SET status = 'INACTIVE' "
                "WHERE policy_id = %s AND status = 'ACTIVE'", (policy_id,),
            )
            changed = cur.rowcount
            conn.commit()
            cur.close()
        flash(f"Policy {policy_id} deactivated" if changed else
              f"Policy {policy_id} was already inactive or was not found")
    except MySQLError as e:
        flash(f"Could not deactivate policy: {error_text(e)}")
    return redirect(url_for("admin_policies"))


@app.route("/admin/policies/<int:policy_id>/delete", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_policy_delete(policy_id):
    if request.method == "GET":
        return render_template(
            "admin/policy_confirm.html",
            policy=policy_for_confirmation(policy_id, "delete"), action="delete",
        )
    if request.form.get("confirmed") != "yes":
        flash("Confirm policy deletion before continuing")
        return redirect(url_for("admin_policies"))
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            cur = conn.cursor(dictionary=True)
            cur.execute(
                "SELECT policy_id FROM access_policies WHERE policy_id = %s FOR UPDATE",
                (policy_id,),
            )
            if cur.fetchone() is None:
                abort(404)
            cur.execute(
                "SELECT EXISTS (SELECT 1 FROM parking_sessions WHERE policy_id = %s) AS is_used",
                (policy_id,),
            )
            if cur.fetchone()["is_used"]:
                conn.rollback()
                flash(f"Policy {policy_id} has session history and cannot be deleted")
                return redirect(url_for("admin_policies"))
            cur.execute("DELETE FROM access_policies WHERE policy_id = %s", (policy_id,))
            conn.commit()
            cur.close()
        flash(f"Policy {policy_id} deleted")
    except MySQLError as e:
        flash(f"Could not delete policy: {error_text(e)}")
    return redirect(url_for("admin_policies"))


# ---------------------------------------------------------------- Guard

REASONS = {      # reject_reason from the gate procedures -> text the guard reads
    "WRONG_DIRECTION": "Wrong lane direction",
    "GATE_INACTIVE": "Gate is closed",
    "LANE_INACTIVE": "Lane is closed",
    "BLACKLISTED": "Vehicle plate is banned",
    "UNKNOWN_VEHICLE": "Vehicle not in the system. Register guest passes first",
    "DUPLICATE_ENTRY": "Vehicle is already on campus. If it left unrecorded, override the exit, then scan again",
    "NO_OPEN_SESSION": "No entry record for this vehicle",
    "NO_CREDENTIAL": "No card, code or guest pass presented",
    "UNKNOWN_CARD": "Card not in the system",
    "CARD_INVALID": "Card is blocked or does not belong to the vehicle owner",
    "OWNER_INACTIVE": "Vehicle owner is inactive",
    "PERMIT_INVALID": "Permit expired, blocked or missing",
    "PASS_INVALID": "Guest pass expired, used or revoked",
    "POLICY_DENY": "Access rule denies entry at this time",
    "SERVICE_NOT_ELECTRIC": "Taxi, motorbike taxi and ride-hailing vehicles must be electric under the campus policy",
    "UNKNOWN_CODE": "Code does not exist",
    "CODE_MISMATCH": "This code belongs to another vehicle",
    "CODE_WRONG_TYPE": "Wrong code type (entry code used to exit, or the reverse)",
    "CODE_USED": "Code already used",
    "CODE_REVOKED": "Code was cancelled",
    "CODE_EXPIRED": "Code has expired",
    "CREDENTIAL_MISMATCH": "Code does not belong to this visit",
    "REQUEST_CONFLICT": "Duplicate request ID. Press Scan again",
}


class FormError(ValueError):
    """Wrong input from the user; the message is shown as is."""


def error_text(e):
    """Message for the user. A refusal from a procedure (45000) shows its reason; other
    MySQL errors are only logged, so table and constraint names never reach the page."""
    if isinstance(e, FormError):
        return str(e)
    if isinstance(e, MySQLError):
        if e.sqlstate == "45000":
            return e.msg
        if e.errno == 1062:
            return "This record already exists"
        if e.errno == 1452:
            return "Related record not found"
    app.logger.error("request failed", exc_info=e)
    return "The system is busy or the data is invalid. Please try again"


def read_field(name, convert, message):
    try:
        return convert(request.form.get(name, "").strip())
    except ValueError:
        raise FormError(message) from None


def read_plate():
    return read_field("plate", crypto.normalize_plate, "Invalid plate format, e.g. 29X1-000.01")


def read_vehicle_policy():
    is_electric = request.form.get("is_electric") in ("on", "1", "true")
    service = request.form.get("campus_service", "NONE").strip().upper()
    if service not in ("NONE", "TAXI", "MOTORBIKE_TAXI", "RIDE_HAILING"):
        raise FormError("Choose a valid campus service type")
    battery = request.form.get("battery_type", "").strip()[:80] or None
    charger = request.form.get("required_charger_type", "").strip()[:80] or None
    if is_electric and (not battery or not charger):
        raise FormError("Enter the manufacturer's battery type and compatible charger type")
    if not is_electric and (battery or charger):
        raise FormError("Battery and charger types are only recorded for electric vehicles")
    return is_electric, service, battery, charger


def validate_vehicle_service(vehicle_type, service):
    if service == "TAXI" and vehicle_type != "CAR":
        raise FormError("Taxi service must use a car")
    if service == "MOTORBIKE_TAXI" and vehicle_type != "MOTORCYCLE":
        raise FormError("Motorbike taxi service must use a motorbike")


def guard_page(result=None, form=None, guest=None):
    with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        data = {}
        for name, sql in {
            "lanes": "SELECT * FROM v_guard_lanes ORDER BY gate_name, direction, lane_name",
            "sessions": "SELECT * FROM v_guard_open_sessions ORDER BY overstaying DESC, session_id DESC LIMIT 50",
            "events": "SELECT * FROM v_guard_recent_events ORDER BY event_id DESC LIMIT 20",
            "alerts": "SELECT * FROM v_guard_open_alerts ORDER BY alert_id DESC LIMIT 50",
            "passes": "SELECT * FROM v_guard_active_guest_passes ORDER BY on_campus DESC, guest_pass_id DESC LIMIT 50",
            "gtypes": "SELECT * FROM v_guard_guest_types ORDER BY person_type_id",
            "vtypes": "SELECT * FROM v_guard_vehicle_types ORDER BY vehicle_type_id",
        }.items():
            cur.execute(sql)
            data[name] = cur.fetchall()
        data["parking_operations"], data["parking_pager"] = fetch_page(
            cur, "*", "FROM v_guard_parking_operations", "entry_time DESC, session_id DESC", [])
        cur.execute("SELECT * FROM v_guard_parking_areas ORDER BY area_type, area_name")
        data["parking_areas"] = cur.fetchall()
        cur.execute("SELECT session_id, phone_enc, phone_column FROM v_guard_contact_phones")
        phones = cur.fetchall()
        cur.execute("SELECT * FROM v_guard_parking_violations ORDER BY violation_id DESC LIMIT 100")
        data["unnotified_violations"] = cur.fetchall()
        cur.close()
    contacts = {}
    for row in phones:
        if row["phone_enc"]:
            try:
                contacts[row["session_id"]] = crypto.decrypt(KEYS, row["phone_enc"], row["phone_column"]).reveal()
            except crypto.DecryptError:
                contacts[row["session_id"]] = "Contact number unavailable"
    for row in data["sessions"]:
        row["contact_phone"] = contacts.get(row["session_id"])
    for row in data["parking_operations"]:
        row["contact_phone"] = contacts.get(row["session_id"])
    # Each page load gets a new request_id. Double-click or F5 resends the same id, so the
    # database returns the old result instead of writing another event (FR6).
    return render_template("guard/home.html", result=result, form=form or {}, guest=guest or {}, reasons=REASONS,
                           request_id=uuid4().hex,
                           max_until=(datetime.now() + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"),
                           default_until=(datetime.now() + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M"),
                           default_entry=(datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"),
                           default_long_exit=(datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"),
                           **data)


@app.route("/guard")
@login_required("GUARD")
def guard_home():
    return guard_page()


@app.route("/guard/gate", methods=["POST"])
@login_required("GUARD")
def guard_gate():
    """Scan in or out, or open by hand (override). Direction follows the lane."""
    form = request.form
    user = session["user_id"]
    try:
        lane_id = read_field("lane_id", int, "Choose a lane")
        rid = read_field("request_id", lambda s: UUID(hex=s).hex, "Reload the page and try again")
        plate = read_plate()
        card = code = None
        override = form.get("action") == "override"
        reason = form.get("reason", "").strip()[:255]
        if override and not reason:
            raise FormError("A reason is required to open by hand")
        if not override:
            if form.get("card", "").strip():
                card = read_field("card", lambda s: crypto.card_hmac(KEYS, s), "Invalid card UID")
            if form.get("code", "").strip():
                code = crypto.code_hmac(KEYS, form["code"].strip())
        with db.request_connection(POOLS["cf_guard"], user) as conn:
            cur = conn.cursor()
            cur.execute("SELECT direction FROM v_guard_lanes WHERE lane_id = %s", (lane_id,))
            lane = cur.fetchone()
            cur.close()
            conn.rollback()                  # close the read transaction so call_proc can retry
            if lane is None:
                raise FormError("This lane is not active")
            entering = lane[0] == "IN"
            ph = crypto.plate_hmac(KEYS, plate)
            if override:
                proc = "sp_guard_override_entry" if entering else "sp_guard_override_exit"
                args = (rid, lane_id, ph, user, reason, None, None, None)
            else:
                proc = "sp_entry" if entering else "sp_exit"
                args = (rid, lane_id, ph, card, code, None, None, None)
            out, _ = db.call_proc(conn, proc, args)
        accepted = out[5] == "ACCEPTED"
        result = {"accepted": accepted, "entering": entering, "override": override,
                  "plate": crypto.mask_plate(plate), "reason": out[6],
                  "text": None if accepted else REASONS.get(out[6], out[6])}
    except (FormError, MySQLError) as e:
        result = {"error": error_text(e)}
        accepted = False
    # If refused, keep the plate so the guard can try another way; never keep card or code.
    keep = {"lane_id": form.get("lane_id", ""), "plate": "" if accepted else form.get("plate", "")[:20]}
    return guard_page(result, keep)


@app.route("/guard/guest", methods=["POST"])
@login_required("GUARD")
def guard_guest():
    try:
        ph, pe, pm = crypto.plate_columns(KEYS, read_plate())
        name = read_person_name("visitor_name", 100, "Visitor name is required")
        phone = None
        if request.form.get("phone", "").strip():
            phone = read_field("phone", lambda s: crypto.phone_enc(KEYS, s, "guest_passes.visitor_phone_enc"),
                               "Invalid phone number")
        until = read_field("valid_until", datetime.fromisoformat, "Choose an expiry time")
        vtype = read_field("vehicle_type_id", int, "Choose a vehicle type")
        gtype = read_field("person_type_id", int, "Choose a visitor type")
        is_electric, service, battery, charger = read_vehicle_policy()
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            cur = conn.cursor()
            cur.execute("SELECT name FROM v_guard_vehicle_types WHERE vehicle_type_id=%s", (vtype,))
            kind = cur.fetchone()
            cur.close()
            if kind is None:
                raise FormError("Choose a valid vehicle type")
            validate_vehicle_service(kind[0], service)
            conn.rollback()
            out, _ = db.call_proc(conn, "sp_issue_guest_pass",
                                  (session["user_id"], ph, pe, pm, vtype, gtype, name, phone, until, None, None))
            db.call_proc(conn, "sp_set_vehicle_policy",
                         (session["user_id"], out[10], is_electric, service, battery, charger))
        flash(f"Guest pass issued for {name}, vehicle {pm}, valid until {until:%H:%M %d/%m}")
    except (FormError, MySQLError, ValueError) as e:
        flash(f"Could not issue guest pass: {error_text(e)}")
        return guard_page(guest=request.form)        # keep what was typed, so one mistake is one fix
    return redirect(url_for("guard_home"))


@app.route("/guard/guest/<int:pass_id>/cancel", methods=["POST"])
@login_required("GUARD")
def guard_cancel_guest(pass_id):
    try:
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_cancel_guest_pass", (session["user_id"], pass_id))
        flash("Guest pass cancelled")
    except MySQLError as e:
        flash(f"Could not cancel the pass: {error_text(e)}")
    return redirect(url_for("guard_home"))


@app.route("/guard/parking-registration", methods=["POST"])
@login_required("GUARD")
def guard_parking_registration():
    try:
        plate_hmac = crypto.plate_hmac(KEYS, read_plate())
        planned_entry = read_field("expected_entry_at", datetime.fromisoformat, "Choose the expected entry time")
        expected_exit = read_field("expected_exit_at", datetime.fromisoformat, "Choose the expected exit time")
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            out, _ = db.call_proc(conn, "sp_register_long_stay",
                                  (session["user_id"], plate_hmac, planned_entry, expected_exit, None))
        flash(f"Advance parking registration #{out[4]} recorded")
    except (FormError, MySQLError, ValueError) as e:
        flash(f"Could not register the long stay: {error_text(e)}")
    return redirect(url_for("guard_home"))


@app.route("/guard/parking-area", methods=["POST"])
@login_required("GUARD")
def guard_parking_area():
    try:
        session_id = read_field("session_id", int, "Choose an open parking session")
        area_id = read_field("area_id", int, "Choose a designated parking area")
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_set_parking_area", (session["user_id"], session_id, area_id))
        flash("Parking area recorded")
    except (FormError, MySQLError) as e:
        flash(f"Could not record the parking area: {error_text(e)}")
    return redirect(url_for("guard_home", page=read_id("page"), _anchor="parking-operations"))


@app.route("/guard/parking-violation", methods=["POST"])
@login_required("GUARD")
def guard_parking_violation():
    try:
        session_id = read_field("session_id", int, "Choose an open parking session")
        details = read_text("details", 255, "Describe the improper parking")
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            out, _ = db.call_proc(conn, "sp_record_improper_parking",
                                  (session["user_id"], session_id, details, None))
        flash(f"Parking violation #{out[3]} recorded. Contact the owner, then record the notice before any relocation.")
    except (FormError, MySQLError) as e:
        flash(f"Could not record the parking violation: {error_text(e)}")
    return redirect(url_for("guard_home", page=read_id("page"), _anchor="parking-operations"))

@app.route("/guard/parking-violations/<int:violation_id>/notify", methods=["POST"])
@login_required("GUARD")
def guard_notify_parking_violation(violation_id):
    try:
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_notify_parking_violation", (session["user_id"], violation_id))
        flash("Owner notification recorded. A relocation can be recorded only after this notice.")
    except MySQLError as e:
        flash(f"Could not record owner notification: {error_text(e)}")
    return redirect(url_for("guard_home"))


@app.route("/guard/alerts/<int:aid>/resolve", methods=["POST"])
@login_required("GUARD")
def guard_resolve(aid):
    try:
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_resolve_alert", (session["user_id"], aid))
        flash("Alert resolved")
    except MySQLError as e:
        flash(f"Could not resolve alert: {error_text(e)}")
    return redirect(url_for("guard_home"))

@app.route("/analyst")
@login_required("ANALYST")
def analyst_home():
    days = analytics.normalize_days(request.args.get("range"))
    gate = request.args.get("gate", "").strip() or None
    with db.request_connection(POOLS["cf_analyst"], session["user_id"]) as conn:
        data = analytics.get_analyst_dashboard(conn, days=days, gate=gate)
    return render_template("analyst/home.html", **data)


@app.route("/analyst/export.csv")
@login_required("ANALYST")
def analyst_export_csv():
    days = analytics.normalize_days(request.args.get("range"))
    gate = request.args.get("gate", "").strip() or None
    with db.request_connection(POOLS["cf_analyst"], session["user_id"]) as conn:
        data = analytics.get_analyst_dashboard(conn, days=days, gate=gate)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["date", "gate", "entries", "exits", "avg_7d_total"])
    gate_label = data["gate"] or "ALL"
    for row in data["daily_table"]:
        writer.writerow([row["day"], gate_label, row["entries"], row["exits"], row["avg_7d"]])

    filename = f"campusflow_traffic_{data['days']}d.csv"
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

@app.route("/owner/codes", methods=["GET", "POST"])
@login_required("OWNER")
def owner_codes():
    if request.method == "POST":
        try:
            vid = read_field("vehicle_id", int, "Choose a vehicle")
            ctype = request.form.get("code_type", "")
            if ctype not in ("ENTRY", "EXIT"):
                raise FormError("Choose a code type")
            token, token_hmac = crypto.new_access_code(KEYS)
            with db.request_connection(POOLS["cf_owner"], session["user_id"]) as conn:
                out, _ = db.call_proc(conn, "sp_create_access_code",
                                      (session["user_id"], vid, ctype, token_hmac, None, None))
            # Kept in the login cookie until the next page shows it, once; never stored in the database.
            session["new_code"] = {"token": token.reveal(), "type": ctype, "vehicle_id": vid,
                                   "expires": str(out[5])[:16]}
        except (FormError, MySQLError) as e:
            flash(f"Could not create code: {error_text(e)}")
        return redirect(url_for("owner_codes"))

    with db.request_connection(POOLS["cf_owner"], session["user_id"]) as conn:
        _, vehicles = db.call_proc(conn, "sp_owner_vehicles", (session["user_id"],))
    with db.request_connection(POOLS["cf_owner"], session["user_id"]) as conn:
        _, codes = db.call_proc(conn, "sp_owner_codes", (session["user_id"],))
    vehicles = [dict(zip(OWNER_COLS, r)) for r in vehicles]
    new_code = session.pop("new_code", None)
    if new_code:
        # The QR holds the token itself, so a scanner types it into the guard's "QR code" field.
        new_code["qr"] = segno.make(new_code["token"], error="m", micro=False).svg_data_uri(scale=6, light="white")
        new_code["plate"] = next((v["plate_masked"] for v in vehicles
                                  if v["vehicle_id"] == new_code["vehicle_id"]), "")
    return render_template("owner/codes.html", new_code=new_code, vehicles=vehicles,
                           codes=[dict(zip(CODE_COLS, r)) for r in codes])

@app.route("/owner/codes/<int:cid>/cancel", methods=["POST"])
@login_required("OWNER")
def owner_cancel_code(cid):
    try:
        with db.request_connection(POOLS["cf_owner"], session["user_id"]) as conn:
            out, _ = db.call_proc(conn, "sp_revoke_access_code", (session["user_id"], cid, None))
        flash("Code cancelled" if out[2] else "Code was no longer valid")
    except MySQLError as e:
        flash(f"Could not cancel code: {error_text(e)}")
    return redirect(url_for("owner_codes"))

HISTORY_COLS = ["session_id", "vehicle_id", "plate_masked", "entry_gate", "entry_time",
                "exit_gate", "exit_time", "entry_credential", "dwell_minutes"]


@app.route("/owner/history")
@login_required("OWNER")
def owner_history():
    f_from = request.args.get("from", "").strip()
    f_to = request.args.get("to", "").strip()
    try:
        d_from = datetime.fromisoformat(f_from) if f_from else None
        d_to = datetime.fromisoformat(f_to) if f_to else None
    except ValueError:
        flash("Invalid date filter")
        d_from = d_to = None
    with db.request_connection(POOLS["cf_owner"], session["user_id"]) as conn:
        _, rows = db.call_proc(conn, "sp_owner_history", (session["user_id"], d_from, d_to))
    return render_template("owner/history.html",
                           sessions=[dict(zip(HISTORY_COLS, r)) for r in rows],
                           f_from=f_from, f_to=f_to)

BLACKLIST_COLS = ["blacklist_id", "plate_masked", "reason", "valid_from", "valid_until"]


@app.route("/admin/blacklist", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_blacklist():
    if request.method == "POST":
        try:
            vid = read_field("vehicle_id", int, "Choose a vehicle")
            reason = read_text("reason", 255, "Reason is required")
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute("INSERT INTO blacklist (vehicle_id, reason) VALUES (%s, %s)",
                            (vid, reason))
                conn.commit()
                cur.close()
            flash("Vehicle added to the blacklist")
        except (FormError, MySQLError) as e:
            flash(f"Could not add to blacklist: {error_text(e)}")
        return redirect(url_for("admin_blacklist"))

    state_q = request.args.get("state", "")
    sort_q, dir_q, sort_col = read_sort({
        "id": "b.blacklist_id", "plate": "v.plate_masked", "reason": "b.reason",
        "from": "b.valid_from", "until": "COALESCE(b.valid_until, '9999-12-31')"})
    state_sql = {"current": " AND b.valid_from <= NOW() AND (b.valid_until IS NULL OR b.valid_until > NOW())",
                 "scheduled": " AND b.valid_from > NOW()",
                 "ended": " AND b.valid_until <= NOW()"}.get(state_q, "")
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT v.vehicle_id, v.plate_masked FROM vehicles v "
                    "WHERE v.status = 'ACTIVE' ORDER BY v.vehicle_id")
        vehicles = cur.fetchall()
        vehicle_q, plate_masked, where, args = plate_filter(cur)
        bans, pager = fetch_page(
            cur, "b.blacklist_id, v.plate_masked, b.reason, b.valid_from, b.valid_until",
            f"FROM blacklist b JOIN vehicles v ON v.vehicle_id = b.vehicle_id WHERE 1=1{where}{state_sql}",
            f"{sort_col} {dir_q.upper()}, b.blacklist_id DESC", args)
        cur.close()
    return render_template("admin/blacklist.html", vehicles=vehicles, bans=bans,
                           now=datetime.now(), vehicle_q=vehicle_q, plate_masked=plate_masked,
                           pager=pager, state_q=state_q, sort_q=sort_q, dir_q=dir_q)

@app.route("/admin/blacklist/<int:bid>/lift", methods=["POST"])
@login_required("ADMIN")
def admin_lift_ban(bid):
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            out, _ = db.call_proc(conn, "sp_lift_blacklist", (session["user_id"], bid, None))
        flash("Ban ended" if out[2] == "ENDED" else "Ban deleted (had not started yet)")
    except MySQLError as e:
        flash(f"Could not lift ban: {error_text(e)}")
    return redirect(url_for("admin_blacklist"))

if __name__ == "__main__":
    # Flask debugger runs code on the server: only on when developing (FLASK_DEBUG=1)
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
