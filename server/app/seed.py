"""Synthetic seed data. All facilities, donors and units are fictional.

The B-negative stock is set up for the spec's four-unit scenario (section 05):
only ONE B- red-cell unit is confirmable at the start; the others are held
back by safety stock, stale data, imminent expiry, a lapsed licence or
pending tests, so each exception path can be shown.
"""

import datetime as dt
import json

from . import config, db

H, BC = "hospital_with_blood_centre", "blood_centre"

FACILITIES = [
    # id, name, branch, kind, lat, lon, licence_valid, safety stock {"COMPONENT|GROUP": units}
    ("H-01", "Demo General Hospital", "Central", H, 17.3850, 78.4867, 1, {"PRBC|O-": 1}),
    ("H-02", "Lakeview Demo Hospital", "Lakeside", H, 17.4400, 78.5000, 1, {}),
    ("H-03", "Demo Children's and Maternity Hospital", "North", "hospital", 17.4700, 78.4000, 1, {}),
    ("BC-01", "City Demo Blood Centre", "Main", BC, 17.4000, 78.4500, 1, {"PRBC|B-": 1}),
    ("BC-02", "Eastside Demo Blood Centre", "East", BC, 17.3600, 78.5600, 1, {}),
    ("BC-03", "Old Town Demo Blood Centre", "Old Town", BC, 17.3600, 78.4700, 0, {}),  # licence lapsed
]

# (unit_id, facility, component, group, expiry in hours, status, verified minutes ago)
UNITS = [
    ("U-B01-001", "BC-01", "PRBC", "B-", 24 * 20, "available", 15),     # the one confirmable B- unit
    ("U-B01-002", "BC-01", "PRBC", "B-", 24 * 25, "available", 15),     # protected by BC-01 safety stock
    ("U-H02-003", "H-02", "PRBC", "B-", 24 * 18, "available", 60 * 8),  # stale: needs live confirmation
    ("U-B02-004", "BC-02", "PRBC", "B-", 3, "available", 20),           # expires before most deadlines
    ("U-B02-005", "BC-02", "PRBC", "B-", 24 * 30, "testing_pending", 20),  # not available until tested
    ("U-B03-006", "BC-03", "PRBC", "B-", 24 * 30, "available", 10),     # licence lapsed: excluded
    ("U-B03-007", "BC-03", "PRBC", "B-", 24 * 30, "available", 10),
    ("U-H01-010", "H-01", "PRBC", "O-", 24 * 22, "available", 10),
    ("U-H01-011", "H-01", "PRBC", "O-", 24 * 22, "available", 10),      # protected by H-01 safety stock
    ("U-B01-012", "BC-01", "PRBC", "O+", 24 * 21, "available", 10),
    ("U-B01-013", "BC-01", "PRBC", "O+", 24 * 21, "available", 10),
    ("U-B02-014", "BC-02", "PRBC", "O+", 24 * 26, "available", 30),
    ("U-B01-015", "BC-01", "PRBC", "A+", 24 * 19, "available", 10),
    ("U-B02-016", "BC-02", "PRBC", "A+", 24 * 28, "available", 30),
    ("U-H02-017", "H-02", "PRBC", "B+", 24 * 15, "available", 40),
    ("U-B01-018", "BC-01", "PRBC", "B+", 24 * 24, "available", 10),
    ("U-B01-019", "BC-01", "PLATELETS", "B+", 72, "available", 10),
    ("U-B02-020", "BC-02", "FFP", "AB+", 24 * 300, "available", 30),
    ("U-B02-021", "BC-02", "PRBC", "AB-", 24 * 20, "available", 30),
    ("U-B01-022", "BC-01", "PRBC", "recalled-demo", 24 * 20, "recalled", 10),
]

# (id, first name, group, verified, age, lat, lon, days since last donation (None=unknown),
#  deferred days left, available, language, consent)
DONORS = [
    ("D-001", "Ravi", "B-", 1, 29, 17.4100, 78.4550, 200, 0, 1, "te-en", 1),     # ~3 km from BC-01
    ("D-002", "Priya", "B-", 1, 34, 17.4500, 78.3900, 150, 0, 1, "en", 1),
    ("D-003", "Imran", "B-", 1, 41, 17.4050, 78.4600, 40, 0, 1, "hi-en", 1),     # donated recently
    ("D-004", "Lakshmi", "B-", 1, 27, 17.3300, 78.5300, 400, 0, 1, "te", 1),
    ("D-005", "Arjun", "B-", 1, 38, 17.5200, 78.3500, 120, 0, 1, "hi-en", 1),
    ("D-006", "Fatima", "B-", 1, 31, 17.2500, 78.6500, 300, 0, 1, "hi-en", 1),   # ~25 km
    ("D-007", "Kiran", "B-", 1, 45, 17.4200, 78.4800, 180, 20, 1, "te-en", 1),  # deferred
    ("D-008", "Suresh", "B-", 1, 52, 17.3900, 78.4400, 220, 0, 1, "te", 0),     # no consent
    ("D-009", "Anjali", "B-", 0, 24, 17.4000, 78.4700, 200, 0, 1, "en", 1),     # group not verified
    ("D-010", "Mahesh", "B-", 1, 70, 17.3950, 78.4650, 365, 0, 1, "te-en", 1),  # age outside range
    ("D-011", "Sneha", "B-", 1, 26, 17.4150, 78.4300, None, 0, 1, "te-en", 1),  # history unknown
    ("D-012", "Vikram", "O-", 1, 33, 17.3800, 78.4900, 130, 0, 1, "hi", 1),
    ("D-013", "Meena", "O-", 1, 37, 17.4600, 78.5200, 250, 0, 1, "te", 1),
    ("D-014", "Rahul", "O+", 1, 30, 17.3700, 78.4800, 160, 0, 1, "hi-en", 1),
    ("D-015", "Deepa", "A+", 1, 28, 17.4300, 78.4100, 140, 0, 1, "en", 1),
    ("D-016", "Naveen", "B-", 1, 36, 17.8500, 78.9000, 210, 0, 1, "te", 1),     # ~60 km
]


def reset() -> None:
    con = db.connect()
    try:
        con.execute("PRAGMA foreign_keys = OFF")
        for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            con.execute(f"DROP TRIGGER IF EXISTS {name}")
        for (name,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            con.execute(f"DROP TABLE IF EXISTS {name}")
        db.init_schema(con)
    finally:
        con.close()
    now = db.utcnow()
    today = dt.date.today()
    with db.tx() as con:
        for fid, name, branch, kind, lat, lon, lic, safety in FACILITIES:
            con.execute("INSERT INTO facilities(id, name, branch, kind, lat, lon, licence_valid, safety_stock_json, "
                        "in_network, area) VALUES (?,?,?,?,?,?,?,?,1,?)",
                        (fid, name, branch, kind, lat, lon, lic, json.dumps(safety), branch))
        for uid, fid, comp, grp, exp_h, status, ver_min in UNITS:
            if grp == "recalled-demo":
                grp = "B+"
            con.execute("INSERT INTO inventory_units VALUES (?,?,?,?,?,?,?)",
                        (uid, fid, comp, grp, db.iso(now + dt.timedelta(hours=exp_h)), status,
                         db.iso(now - dt.timedelta(minutes=ver_min))))
        for (did, name, grp, ver, age, lat, lon, ago, defer, avail, lang, consent) in DONORS:
            last = (today - dt.timedelta(days=ago)).isoformat() if ago is not None else None
            deferred = (today + dt.timedelta(days=defer)).isoformat() if defer else None
            phone = f"+91-90000-1{did[-3:]}"   # fictional numbers in a test range, never real people
            con.execute("INSERT INTO donors(id, first_name, abo_rh, verified_group, age, lat, lon, last_donation_date, "
                        "deferred_until, available, language, consent_contact, consent_withdrawn_at, phone) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (did, name, grp, ver, age, lat, lon, last, deferred, avail, lang, consent, None, phone))
        db.audit(con, "system", "seed_loaded", None, facilities=len(FACILITIES), units=len(UNITS),
                 donors=len(DONORS))
        if config.SEED_NETWORK:
            _seed_partner_network(con, now, today)


# ------------------------------------------------------------------ partner network
# A larger fictional network of partner hospitals and blood centres across the city, so the
# app behaves like a live network. Names are generic "8Drops Partner ..." on purpose: they are
# NOT real organisations. Stock levels come from a fixed random seed, so every reset is the same.

PARTNERS = [
    ("NB-01", "8Drops Partner Blood Centre", "Ameerpet", BC, 17.4375, 78.4482),
    ("NB-02", "8Drops Partner Blood Centre", "Kukatpally", BC, 17.4948, 78.3996),
    ("NB-03", "8Drops Partner Blood Centre", "Secunderabad", BC, 17.4399, 78.4983),
    ("NB-04", "8Drops Partner Blood Centre", "Gachibowli", BC, 17.4401, 78.3489),
    ("NB-05", "8Drops Partner Blood Centre", "Dilsukhnagar", BC, 17.3688, 78.5247),
    ("NH-01", "8Drops Partner Hospital", "Kondapur", H, 17.4622, 78.3568),
    ("NH-02", "8Drops Partner Hospital", "Uppal", H, 17.4058, 78.5591),
    ("NH-03", "8Drops Partner Hospital", "LB Nagar", H, 17.3457, 78.5522),
]
ALL_GROUPS = ["O+", "O-", "A+", "A-", "B+", "B-", "AB+", "AB-"]
# Rough relative availability (common groups more often stocked); B- kept out so the
# spec's four-unit B- scenario in the original seed still works.
GROUP_WEIGHT = {"O+": 5, "O-": 1, "A+": 4, "A-": 1, "B+": 5, "B-": 0, "AB+": 2, "AB-": 0}
EXTRA_DONORS = [
    ("Sai", "O+", "te-en"), ("Ayesha", "O+", "hi-en"), ("Venkat", "A+", "te"), ("Kavya", "A+", "en"),
    ("Harish", "B+", "te-en"), ("Nisha", "B+", "hi"), ("Ramesh", "AB+", "te"), ("Pooja", "A-", "en"),
    ("Ganesh", "O-", "te-en"), ("Sana", "AB-", "hi-en"), ("Teja", "B+", "te"), ("Divya", "O+", "en"),
]


def _seed_partner_network(con, now, today) -> None:
    import random
    rng = random.Random(8)
    n_units = 0
    for fid, name, area, kind, lat, lon in PARTNERS:
        con.execute("INSERT INTO facilities(id, name, branch, kind, lat, lon, licence_valid, safety_stock_json, "
                    "in_network, area) VALUES (?,?,?,?,?,?,1,'{}',1,?)", (fid, name, area, kind, lat, lon, area))
        k = 0
        for grp in ALL_GROUPS:
            for comp, scale in (("PRBC", 1.0), ("PLATELETS", 0.4), ("FFP", 0.5), ("WHOLE_BLOOD", 0.3)):
                count = rng.randint(0, max(0, int(GROUP_WEIGHT[grp] * scale)))
                for _ in range(count):
                    k += 1
                    life_h = {"PLATELETS": 24 * rng.randint(2, 5), "FFP": 24 * 300}.get(comp, 24 * rng.randint(8, 35))
                    con.execute("INSERT INTO inventory_units VALUES (?,?,?,?,?,?,?)",
                                (f"U-{fid}-{k:03d}", fid, comp, grp, db.iso(now + dt.timedelta(hours=life_h)),
                                 "available", db.iso(now - dt.timedelta(minutes=rng.randint(5, 120)))))
                    n_units += 1
    for i, (name, grp, lang) in enumerate(EXTRA_DONORS, start=1):
        did = f"D-1{i:02d}"
        p = PARTNERS[i % len(PARTNERS)]
        lat, lon = p[4] + rng.uniform(-0.03, 0.03), p[5] + rng.uniform(-0.03, 0.03)
        last = (today - dt.timedelta(days=rng.randint(100, 400))).isoformat()
        con.execute("INSERT INTO donors(id, first_name, abo_rh, verified_group, age, lat, lon, last_donation_date, "
                    "deferred_until, available, language, consent_contact, consent_withdrawn_at, phone) "
                    "VALUES (?,?,?,1,?,?,?,?,NULL,1,?,1,NULL,?)",
                    (did, name, grp, rng.randint(21, 50), lat, lon, last, lang, f"+91-90000-2{i:03d}"))
    db.audit(con, "system", "partner_network_loaded", None, facilities=len(PARTNERS), units=n_units,
             donors=len(EXTRA_DONORS))
