import os
from urllib.parse import urlsplit

import bcrypt
from dotenv import load_dotenv
from flask import Flask, abort, render_template, request, session, redirect, url_for, flash
from uuid import UUID, uuid4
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
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"     # trang lạ gửi POST tới thì không kèm cookie


@app.before_request
def same_origin_only():
    """Chống CSRF: mọi form POST phải đến từ chính trang này. Áp dụng cho mọi route, kể cả
    route thêm sau, nên các template không cần token."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if source is not None and urlsplit(source).netloc != request.host:
        abort(403)


@app.after_request
def no_store(response):
    """Máy ở cổng dùng chung: đăng xuất rồi bấm Back không xem lại được trang cũ."""
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


def check_password(password, pw_hash):
    try:
        return bcrypt.checkpw(password.encode(), pw_hash.encode())
    except ValueError:        # hash hỏng trong database: coi như sai mật khẩu
        return False


def lookup_account(username):
    """(user_id, role, password_hash) của tài khoản đang hoạt động, hoặc None."""
    with db.request_connection(POOLS["cf_auth"], None) as conn:
        _, rows = db.call_proc(conn, "sp_auth_lookup", (username,))
    return rows[0] if rows else None


def authenticate(username, password):
    row = lookup_account(username)
    if row is None:
        check_password(password, DUMMY_HASH.decode())   # tốn thời gian như khi username có thật
        return None
    user_id, role, pw_hash = row
    if check_password(password, pw_hash):
        return {"user_id": user_id, "role": role}
    return None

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
        flash("Sai tên đăng nhập hoặc mật khẩu")
    return render_template("login.html")


from functools import wraps

def login_required(*roles):
    """Chưa đăng nhập -> về /login. Sai vai trò -> 403. Tài khoản bị khóa trong lúc đang đăng
    nhập cũng về /login: hỏi lại database ở mỗi request."""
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
    if session["role"] == "ADMIN":
        return redirect(url_for("admin_home"))
    if session["role"] == "OWNER":
        return redirect(url_for("owner_home"))
    if session["role"] == "GUARD":
        return redirect(url_for("guard_home"))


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
        except (MySQLError, ValueError) as e:      # ValueError: số điện thoại sai dạng
            flash(f"Không thêm được: {getattr(e, 'msg', e)}")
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

from datetime import datetime, timedelta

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

# ---------------------------------------------------------------- Bảo vệ

REASONS = {      # reject_reason của các procedure cổng -> câu bảo vệ đọc được
    "WRONG_DIRECTION": "Sai chiều làn",
    "GATE_INACTIVE": "Cổng đang đóng",
    "LANE_INACTIVE": "Làn đang đóng",
    "BLACKLISTED": "Biển số đang bị cấm",
    "UNKNOWN_VEHICLE": "Xe chưa có trong hệ thống. Xe khách thì cấp vé trước",
    "DUPLICATE_ENTRY": "Xe này đang ở trong trường. Nếu xe đã ra mà chưa ghi nhận, cho ra bằng tay rồi quẹt vào lại",
    "NO_OPEN_SESSION": "Không thấy lượt vào của xe này",
    "NO_CREDENTIAL": "Chưa có thẻ, mã hoặc vé khách",
    "UNKNOWN_CARD": "Thẻ không có trong hệ thống",
    "CARD_INVALID": "Thẻ bị khóa hoặc không phải của chủ xe",
    "OWNER_INACTIVE": "Chủ xe đã ngừng hoạt động",
    "PERMIT_INVALID": "Permit hết hạn, bị khóa hoặc chưa có",
    "PASS_INVALID": "Vé khách hết hạn, đã dùng hoặc bị thu hồi",
    "POLICY_DENY": "Quy định giờ/cổng không cho vào lúc này",
    "UNKNOWN_CODE": "Mã không tồn tại",
    "CODE_MISMATCH": "Mã này của xe khác",
    "CODE_WRONG_TYPE": "Sai loại mã (mã vào dùng để ra, hoặc ngược lại)",
    "CODE_USED": "Mã đã dùng rồi",
    "CODE_REVOKED": "Mã đã bị hủy",
    "CODE_EXPIRED": "Mã đã hết hạn",
    "CREDENTIAL_MISMATCH": "Mã không thuộc lượt gửi này",
    "REQUEST_CONFLICT": "Yêu cầu bị trùng mã. Bấm Quẹt lại",
}


class FormError(ValueError):
    """Người dùng nhập sai; câu báo lỗi hiện nguyên văn."""


def error_text(e):
    """Câu báo lỗi cho người dùng. Procedure từ chối (45000) thì hiện lý do; lỗi khác của
    MySQL chỉ ghi log, không đưa tên bảng / ràng buộc ra trang web."""
    if isinstance(e, FormError):
        return str(e)
    if isinstance(e, MySQLError) and e.sqlstate == "45000":
        return e.msg
    app.logger.error("request failed", exc_info=e)
    return "Hệ thống đang bận hoặc dữ liệu không hợp lệ, thử lại"


def read_field(name, convert, message):
    try:
        return convert(request.form.get(name, "").strip())
    except ValueError:
        raise FormError(message) from None


def read_plate():
    return read_field("plate", crypto.normalize_plate, "Biển số không đúng dạng, ví dụ 29X1-000.01")


def guard_page(result=None, form=None):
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
        cur.close()
    # Mỗi lần mở trang có một request_id mới. Bấm đúp hay F5 gửi lại cùng id, nên database trả
    # lại kết quả cũ chứ không ghi thêm lượt nào (FR6).
    return render_template("guard/home.html", result=result, form=form or {}, reasons=REASONS,
                           request_id=uuid4().hex,
                           default_until=(datetime.now() + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M"),
                           **data)


@app.route("/guard")
@login_required("GUARD")
def guard_home():
    return guard_page()


@app.route("/guard/gate", methods=["POST"])
@login_required("GUARD")
def guard_gate():
    """Quẹt vào / ra, hoặc cho qua bằng tay (override). Chiều vào / ra lấy theo làn."""
    form = request.form
    user = session["user_id"]
    try:
        lane_id = read_field("lane_id", int, "Chưa chọn làn")
        rid = read_field("request_id", lambda s: UUID(hex=s).hex, "Tải lại trang rồi thử lại")
        plate = read_plate()
        card = code = None
        override = form.get("action") == "override"
        reason = form.get("reason", "").strip()[:255]
        if override and not reason:
            raise FormError("Cho qua bằng tay thì phải ghi lý do")
        if not override:
            if form.get("card", "").strip():
                card = read_field("card", lambda s: crypto.card_hmac(KEYS, s), "UID thẻ không đúng dạng")
            if form.get("code", "").strip():
                code = crypto.code_hmac(KEYS, form["code"].strip())
        with db.request_connection(POOLS["cf_guard"], user) as conn:
            cur = conn.cursor()
            cur.execute("SELECT direction FROM v_guard_lanes WHERE lane_id = %s", (lane_id,))
            lane = cur.fetchone()
            cur.close()
            conn.rollback()                  # đóng transaction đọc, để call_proc được thử lại
            if lane is None:
                raise FormError("Làn này không hoạt động")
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
    # Bị từ chối thì giữ lại biển số để bảo vệ thử cách khác, không giữ thẻ và mã.
    keep = {"lane_id": form.get("lane_id", ""), "plate": "" if accepted else form.get("plate", "")[:20]}
    return guard_page(result, keep)


@app.route("/guard/guest", methods=["POST"])
@login_required("GUARD")
def guard_guest():
    try:
        ph, pe, pm = crypto.plate_columns(KEYS, read_plate())
        name = request.form.get("visitor_name", "").strip()[:100]
        phone = None
        if request.form.get("phone", "").strip():
            phone = read_field("phone", lambda s: crypto.phone_enc(KEYS, s, "guest_passes.visitor_phone_enc"),
                               "Số điện thoại không đúng dạng")
        until = read_field("valid_until", datetime.fromisoformat, "Chưa chọn hạn vé")
        vtype = read_field("vehicle_type_id", int, "Chưa chọn loại xe")
        gtype = read_field("person_type_id", int, "Chưa chọn loại khách")
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_issue_guest_pass",
                         (session["user_id"], ph, pe, pm, vtype, gtype, name, phone, until, None, None))
        flash(f"Đã cấp vé cho {name}, xe {pm}, tới {until:%H:%M %d/%m}")
    except (FormError, MySQLError) as e:
        flash(f"Không cấp được vé: {error_text(e)}")
    return redirect(url_for("guard_home"))


@app.route("/guard/alerts/<int:aid>/resolve", methods=["POST"])
@login_required("GUARD")
def guard_resolve(aid):
    try:
        with db.request_connection(POOLS["cf_guard"], session["user_id"]) as conn:
            db.call_proc(conn, "sp_resolve_alert", (session["user_id"], aid))
        flash("Đã xử lý cảnh báo")
    except MySQLError as e:
        flash(f"Không xử lý được: {error_text(e)}")
    return redirect(url_for("guard_home"))


if __name__ == "__main__":
    # Trang debug của Flask cho chạy code trên máy chủ: chỉ bật khi lập trình (FLASK_DEBUG=1)
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")