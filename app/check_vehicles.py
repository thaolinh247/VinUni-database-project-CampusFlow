import sys
sys.path.insert(0, 'app')
import config
import crypto

c = config.connect()
cur = c.cursor()
cur.execute("SELECT vehicle_id, plate_masked, status, owner_person_id FROM vehicles")
for r in cur.fetchall():
    print(r)
c.close()