"""Dev only: gắn một xe test cho owner_test và cấp permit. Chạy một lần."""
import os
from datetime import datetime, timedelta

from dotenv import load_dotenv
load_dotenv()

from app import crypto, db

CAR = 2                      # vehicle_type_id: 1 = MOTORCYCLE, 2 = CAR
PLATE = "51A-12345"          # biển số test


def lookup(conn, username):
    cur = conn.cursor()
    cur.execute("SELECT user_id, person_id FROM app_users WHERE username = %s", (username,))
    row = cur.fetchone()
    cur.close()
    return row


def main():
    keys = crypto.load_keys()
    pool = db.make_pool("cf_admin", os.environ["CF_DB_PASSWORD_ADMIN"])

    with db.request_connection(pool, None) as c:
        admin_id, _ = lookup(c, "admin_test")
        _, owner_person = lookup(c, "owner_test")

    plate_hmac, plate_enc, plate_masked = crypto.plate_columns(keys, PLATE)
    start = datetime.now().replace(microsecond=0) - timedelta(days=1)

    with db.request_connection(pool, admin_id) as c:
        out, _ = db.call_proc(c, "sp_register_vehicle",
                              (admin_id, owner_person, CAR, plate_hmac, plate_enc, plate_masked, None))
        vehicle_id = out[6]
        out, _ = db.call_proc(c, "sp_issue_permit", (admin_id, vehicle_id, start, None, None))
        permit_id = out[4]

    print(f"OK: vehicle_id={vehicle_id}, permit_id={permit_id}, plate={plate_masked}")


if __name__ == "__main__":
    main()