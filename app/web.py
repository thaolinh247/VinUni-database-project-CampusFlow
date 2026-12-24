import os

import bcrypt
from dotenv import load_dotenv
from flask import Flask, render_template, request, session, redirect, url_for, flash

load_dotenv()          # đưa biến từ .env vào os.environ trước khi đọc
import crypto
KEYS = crypto.load_keys()
import db              # chạy từ thư mục gốc project: python app/web.py

DUMMY_HASH = bcrypt.hashpw(b"dummy", bcrypt.gensalt())

POOLS = db.make_pools({
    "cf_guard":   os.environ["CF_DB_PASSWORD_GUARD"],
    "cf_owner":   os.environ["CF_DB_PASSWORD_OWNER"],
    "cf_admin":   os.environ["CF_DB_PASSWORD_ADMIN"],
    "cf_analyst": os.environ["CF_DB_PASSWORD_ANALYST"],
    "cf_auth":    os.environ["CF_DB_PASSWORD_AUTH"],
})

app = Flask(__name__)
app.secret_key = os.environ["FLASK_SECRET_KEY"]

def check_password(password, pw_hash):
    try:
        return bcrypt.checkpw(password.encode(), pw_hash.encode())
    except ValueError:        # hash hỏng trong database: coi như sai mật khẩu
        return False


def authenticate(username, password):
    with db.request_connection(POOLS["cf_auth"], None) as conn:
        _, rows = db.call_proc(conn, "sp_auth_lookup", (username,))
    if not rows:
        bcrypt.checkpw(password.encode(), DUMMY_HASH)
        return None
    user_id, role, pw_hash = rows[0]
    if check_password(password, pw_hash):
        return {"user_id": user_id, "role": role}
    return None

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = authenticate(request.form.get("username", "").strip()[:50],
                            request.form.get("password", ""))
        if user:
            session.clear()
            session["user_id"] = user["user_id"]
            session["role"] = user["role"]         # GUARD / OWNER / ADMIN / ANALYST
            return redirect(url_for("dashboard"))
        flash("Sai tên đăng nhập hoặc mật khẩu")
    return render_template("login.html")


from functools import wraps
from flask import abort

def login_required(*roles):
    """Chưa đăng nhập -> về /login. Sai vai trò -> 403."""
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if roles and session["role"] not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapper
    return deco


@app.route("/dashboard")
@login_required()
def dashboard():
    if session["role"] == "ADMIN":
        return redirect(url_for("admin_home"))
    if session["role"] == "OWNER":
        return redirect(url_for("owner_home"))
    abort(501)                     # GUARD / ANALYST chưa làm


@app.route("/admin")
@login_required("ADMIN")
def admin_home():
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT vehicle_type, COUNT(*) AS n FROM v_an_sessions "
                    "WHERE exit_time IS NULL GROUP BY vehicle_type ORDER BY vehicle_type")
        on_campus = cur.fetchall()
        cur.execute("SELECT DATE(entry_time) AS day, COUNT(*) AS n FROM v_an_sessions "
                    "WHERE entry_time >= CURDATE() - INTERVAL 13 DAY "
                    "GROUP BY DATE(entry_time) ORDER BY day")
        per_day = cur.fetchall()
        cur.execute("SELECT alert_type, COUNT(*) AS n FROM v_an_alerts "
                    "GROUP BY alert_type ORDER BY alert_type")
        alerts = cur.fetchall()
        cur.close()

    # Chart.js cần số và chuỗi, không nhận date/Decimal: đổi kiểu trước khi gửi.
    chart = {
        "campus": {"labels": [r["vehicle_type"] for r in on_campus],
                   "values": [int(r["n"]) for r in on_campus]},
        "days":   {"labels": [str(r["day"]) for r in per_day],
                   "values": [int(r["n"]) for r in per_day]},
        "alerts": {"labels": [r["alert_type"] for r in alerts],
                   "values": [int(r["n"]) for r in alerts]},
    }
    return render_template("admin/dashboard.html", chart=chart)


OWNER_COLS = ["vehicle_id", "plate_masked", "vehicle_type", "permit_id",
              "permit_status", "valid_from", "valid_until", "on_campus"]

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

from mysql.connector import Error as MySQLError

@app.route("/admin/persons", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_persons():
    if request.method == "POST":
        name = request.form.get("full_name", "").strip()[:100]
        email = request.form.get("email", "").strip()[:255]
        phone = request.form.get("phone", "").strip()
        try:
            ptype = int(request.form["person_type_id"])
            phone_blob = crypto.phone_enc(KEYS, phone) if phone else None
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute(
                    "INSERT INTO persons (person_type_id, full_name, email, phone_enc) "
                    "VALUES (%s, %s, %s, %s)", (ptype, name, email, phone_blob))
                conn.commit()          # bắt buộc: request_connection rollback khi thoát
                cur.close()
            flash("Đã thêm người")
        except MySQLError as e:
            flash(f"Không thêm được: {e.msg}")
        return redirect(url_for("admin_persons"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT person_type_id, name FROM person_types "
                    "WHERE name NOT IN ('VISITOR', 'DELIVERY') ORDER BY person_type_id")
        types = cur.fetchall()
        cur.execute("SELECT p.person_id, p.full_name, p.email, p.status, pt.name "
                    "FROM persons p JOIN person_types pt ON pt.person_type_id = p.person_type_id "
                    "ORDER BY p.person_id")
        persons = cur.fetchall()
        cur.close()
    return render_template("admin/persons.html", persons=persons, types=types)

@app.route("/admin/persons/<int:pid>", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_person_edit(pid):
    if request.method == "POST":
        try:
            ptype = int(request.form["person_type_id"])
            name = request.form.get("full_name", "").strip()[:100]
            email = request.form.get("email", "").strip()[:255]
            status = request.form.get("status")
            if status not in ("ACTIVE", "INACTIVE"):
                raise ValueError("trạng thái không hợp lệ")
            phone = request.form.get("phone", "").strip()
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor()
                cur.execute(
                    "UPDATE persons SET person_type_id=%s, full_name=%s, email=%s, status=%s "
                    "WHERE person_id=%s", (ptype, name, email, status, pid))
                if phone:                      # để trống = giữ số điện thoại cũ
                    cur.execute("UPDATE persons SET phone_enc=%s WHERE person_id=%s",
                                (crypto.phone_enc(KEYS, phone), pid))
                conn.commit()
                cur.close()
            flash("Đã lưu")
        except (MySQLError, ValueError) as e:
            flash(f"Không lưu được: {getattr(e, 'msg', e)}")
        return redirect(url_for("admin_persons"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT person_id, person_type_id, full_name, email, status "
                    "FROM persons WHERE person_id = %s", (pid,))
        person = cur.fetchone()
        cur.execute("SELECT person_type_id, name FROM person_types "
                    "WHERE name NOT IN ('VISITOR', 'DELIVERY') ORDER BY person_type_id")
        types = cur.fetchall()
        cur.close()
    if not person:
        abort(404)
    return render_template("admin/person_edit.html", p=person, types=types)

@app.route("/admin/vehicles", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_vehicles():
    if request.method == "POST":
        try:
            owner = int(request.form["owner_person_id"])
            vtype = int(request.form["vehicle_type_id"])
            plate = crypto.normalize_plate(request.form.get("plate", ""))
            plate_hmac, plate_enc, masked = crypto.plate_columns(KEYS, plate)
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                out, _ = db.call_proc(conn, "sp_register_vehicle",
                                      (session["user_id"], owner, vtype,
                                       plate_hmac, plate_enc, masked, None))
            flash(f"Đã đăng ký xe {masked} (id {out[6]})")
        except (MySQLError, ValueError) as e:
            flash(f"Không đăng ký được: {getattr(e, 'msg', e)}")
        return redirect(url_for("admin_vehicles"))

    plate_q = request.args.get("plate", "").strip()
    vehicles = []
    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT person_id, full_name FROM persons "
                    "WHERE status = 'ACTIVE' ORDER BY full_name")
        people = cur.fetchall()
        cur.execute("SELECT vehicle_type_id, name FROM vehicle_types ORDER BY vehicle_type_id")
        vtypes = cur.fetchall()

        sql = ("SELECT v.vehicle_id, v.plate_masked, v.status, vt.name AS vehicle_type, "
               "p.full_name AS owner_name "
               "FROM vehicles v "
               "JOIN vehicle_types vt ON vt.vehicle_type_id = v.vehicle_type_id "
               "LEFT JOIN persons p ON p.person_id = v.owner_person_id ")
        args = ()
        if plate_q:
            try:
                args = (crypto.plate_hmac(KEYS, crypto.normalize_plate(plate_q)),)
                sql += "WHERE v.plate_hmac = %s "
            except ValueError:
                flash("Biển số tìm kiếm không hợp lệ")
                plate_q = ""
        sql += "ORDER BY v.vehicle_id DESC LIMIT 200"
        cur.execute(sql, args)
        vehicles = cur.fetchall()
        cur.close()
    return render_template("admin/vehicles.html", vehicles=vehicles,
                           people=people, vtypes=vtypes)


@app.route("/admin/vehicles/<int:vid>/owner", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_vehicle_owner(vid):
    if request.method == "POST":
        try:
            new_owner = int(request.form["person_id"])
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                cur = conn.cursor(dictionary=True)
                cur.execute("SELECT owner_person_id FROM vehicles WHERE vehicle_id = %s", (vid,))
                row = cur.fetchone()
                cur.close()
                if row is None:
                    abort(404)
                if row["owner_person_id"] is None:      # xe khách: gán chủ lần đầu
                    db.call_proc(conn, "sp_assign_owner",
                                 (session["user_id"], vid, new_owner))
                    msg = "Đã gán chủ xe"
                else:                                   # bán xe: xe cũ thành RETIRED
                    out, _ = db.call_proc(conn, "sp_transfer_vehicle",
                                          (session["user_id"], vid, new_owner, None))
                    msg = f"Đã chuyển chủ, xe mới id {out[3]}"
            flash(msg)
        except (MySQLError, ValueError) as e:
            flash(f"Không thực hiện được: {getattr(e, 'msg', e)}")
        return redirect(url_for("admin_vehicles"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT vehicle_id, plate_masked, owner_person_id, status "
                    "FROM vehicles WHERE vehicle_id = %s", (vid,))
        v = cur.fetchone()
        cur.execute("SELECT person_id, full_name FROM persons "
                    "WHERE status = 'ACTIVE' ORDER BY full_name")
        people = cur.fetchall()
        cur.close()
    if not v:
        abort(404)
    return render_template("admin/vehicle_owner.html", v=v, people=people)

from datetime import datetime

@app.route("/admin/permits", methods=["GET", "POST"])
@login_required("ADMIN")
def admin_permits():
    if request.method == "POST":
        try:
            vid = int(request.form["vehicle_id"])
            vfrom_s = request.form.get("valid_from", "").strip()
            vuntil_s = request.form.get("valid_until", "").strip()
            vfrom = datetime.fromisoformat(vfrom_s) if vfrom_s else None   # None = từ bây giờ
            vuntil = datetime.fromisoformat(vuntil_s) if vuntil_s else None  # None = không thời hạn
            with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
                out, _ = db.call_proc(conn, "sp_issue_permit",
                                      (session["user_id"], vid, vfrom, vuntil, None))
            flash(f"Đã cấp permit id {out[4]}")
        except (MySQLError, ValueError) as e:
            flash(f"Không cấp được: {getattr(e, 'msg', e)}")
        return redirect(url_for("admin_permits"))

    with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT v.vehicle_id, v.plate_masked FROM vehicles v "
                    "WHERE v.status = 'ACTIVE' AND v.owner_person_id IS NOT NULL "
                    "ORDER BY v.vehicle_id")
        vehicles = cur.fetchall()
        cur.execute("SELECT pm.permit_id, pm.vehicle_id, v.plate_masked, pm.valid_from, "
                    "pm.valid_until, pm.status, p.full_name AS owner_name "
                    "FROM permits pm "
                    "JOIN vehicles v ON v.vehicle_id = pm.vehicle_id "
                    "LEFT JOIN persons p ON p.person_id = v.owner_person_id "
                    "ORDER BY pm.permit_id DESC LIMIT 200")
        permits = cur.fetchall()
        cur.close()
    return render_template("admin/permits.html", vehicles=vehicles, permits=permits)


@app.route("/admin/permits/<int:pid>/status", methods=["POST"])
@login_required("ADMIN")
def admin_permit_status(pid):
    status = request.form.get("status")
    if status not in ("ACTIVE", "SUSPENDED", "REVOKED"):
        flash("Trạng thái không hợp lệ")
        return redirect(url_for("admin_permits"))
    try:
        with db.request_connection(POOLS["cf_admin"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_set_permit_status", (session["user_id"], pid, status))
        flash(f"Permit {pid} -> {status}")
    except MySQLError as e:
        flash(f"Không đổi được: {e.msg}")
    return redirect(url_for("admin_permits"))

if __name__ == "__main__":
    app.run(debug=True)