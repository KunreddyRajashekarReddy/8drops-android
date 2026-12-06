"""Transactional store.

SQLite stands in for the spec's PostgreSQL + PostGIS so the prototype runs
with no setup. The same guarantees the spec asks for are enforced here:
foreign keys, non-negative quantity checks, a unique active allocation per
unit, request versions, UTC timestamps, append-only audit log, and an
outbox event written in the same transaction as each change. Writers use
BEGIN IMMEDIATE, so concurrent reservations are serialised.
"""

import contextlib
import datetime as dt
import json
import os
import sqlite3
import uuid

from . import config

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, actor_role TEXT NOT NULL, actor_label TEXT NOT NULL, created_at TEXT NOT NULL,
  contact_name TEXT, contact_phone TEXT, profile_json TEXT NOT NULL DEFAULT '{}', language TEXT);

CREATE TABLE IF NOT EXISTS facilities (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, branch TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('hospital_with_blood_centre','hospital','blood_centre')),
  lat REAL NOT NULL, lon REAL NOT NULL, licence_valid INTEGER NOT NULL DEFAULT 1,
  safety_stock_json TEXT NOT NULL DEFAULT '{}',
  in_network INTEGER NOT NULL DEFAULT 1, area TEXT);

CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
  patient_ref TEXT NOT NULL, age INTEGER NOT NULL CHECK (age BETWEEN 0 AND 120),
  hospital_id TEXT NOT NULL REFERENCES facilities(id), reason TEXT NOT NULL,
  deadline_utc TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('draft','verification_pending','active','partially_covered',
        'fully_covered','delivery_in_progress','accepted_closed','on_hold','escalated','cancelled','reopened')),
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  allow_alternatives INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  contact_consent INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS request_line_items (
  id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
  component TEXT NOT NULL, abo_rh TEXT NOT NULL,
  prescribed_qty INTEGER NOT NULL CHECK (prescribed_qty > 0));

CREATE TABLE IF NOT EXISTS inventory_units (
  id TEXT PRIMARY KEY, facility_id TEXT NOT NULL REFERENCES facilities(id),
  component TEXT NOT NULL, abo_rh TEXT NOT NULL, expiry_utc TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('testing_pending','available','held','reserved','ready','in_transit',
        'received','accepted','released','rejected','quarantined','expired','recalled')),
  last_verified_utc TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS reservations (
  id TEXT PRIMARY KEY, line_item_id TEXT NOT NULL REFERENCES request_line_items(id),
  unit_id TEXT NOT NULL REFERENCES inventory_units(id), action_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('active','in_transit','accepted','released','failed')),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
-- One unit can back at most one live allocation.
CREATE UNIQUE INDEX IF NOT EXISTS ux_active_allocation ON reservations(unit_id)
  WHERE status IN ('active','in_transit','accepted');

CREATE TABLE IF NOT EXISTS external_arrangements (
  id TEXT PRIMARY KEY, line_item_id TEXT NOT NULL REFERENCES request_line_items(id),
  ref TEXT NOT NULL, units INTEGER NOT NULL CHECK (units > 0),
  status TEXT NOT NULL CHECK (status IN ('pending_verification','verified','failed')),
  created_at TEXT NOT NULL, UNIQUE (line_item_id, ref));

CREATE TABLE IF NOT EXISTS donors (
  id TEXT PRIMARY KEY, first_name TEXT NOT NULL, abo_rh TEXT NOT NULL, verified_group INTEGER NOT NULL,
  age INTEGER NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL, last_donation_date TEXT,
  deferred_until TEXT, available INTEGER NOT NULL DEFAULT 1, language TEXT NOT NULL,
  consent_contact INTEGER NOT NULL, consent_withdrawn_at TEXT, phone TEXT, session_id TEXT);

CREATE TABLE IF NOT EXISTS appointments (
  id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
  donor_id TEXT NOT NULL REFERENCES donors(id), action_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('invited','accepted','scheduled','screened','deferred','collected',
        'cancelled','no_show')),
  note TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  share_consent INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS ux_open_invitation ON appointments(request_id, donor_id)
  WHERE state IN ('invited','accepted','scheduled','screened','collected');

CREATE TABLE IF NOT EXISTS action_proposals (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
  request_id TEXT NOT NULL REFERENCES requests(id), request_version INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('reserve','outreach')), scope_json TEXT NOT NULL,
  challenge_code TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, expires_utc TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('proposed','confirmed','executed','rejected','expired','cancelled','failed')),
  attempts INTEGER NOT NULL DEFAULT 0, confirmed_utc TEXT, idempotency_key TEXT NOT NULL UNIQUE,
  result_json TEXT, created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS confirmations (
  id TEXT PRIMARY KEY, action_id TEXT NOT NULL REFERENCES action_proposals(id),
  session_id TEXT NOT NULL, channel TEXT NOT NULL CHECK (channel IN ('voice','voice_inline','text')),
  transcript TEXT NOT NULL, verdict TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);

-- Temporary network-wide block on a unit while the requester confirms (not coverage).
CREATE TABLE IF NOT EXISTS holds (
  id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
  unit_id TEXT NOT NULL REFERENCES inventory_units(id), expires_utc TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('active','converted','released','expired')), created_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS ux_active_hold ON holds(unit_id) WHERE state = 'active';

-- Direct donor <-> requester contact exchange, only after BOTH consented.
CREATE TABLE IF NOT EXISTS connections (
  id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id),
  appointment_id TEXT NOT NULL UNIQUE REFERENCES appointments(id), donor_id TEXT NOT NULL REFERENCES donors(id),
  state TEXT NOT NULL CHECK (state IN ('shared','closed')), created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS escalations (
  id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES requests(id), reason TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('open','resolved')), created_at TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS audit_logs (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, event TEXT NOT NULL,
  request_id TEXT, detail_json TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_logs
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_logs
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;

CREATE TABLE IF NOT EXISTS event_outbox (
  id TEXT PRIMARY KEY, at TEXT NOT NULL, topic TEXT NOT NULL, payload_json TEXT NOT NULL,
  published INTEGER NOT NULL DEFAULT 0);
"""


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"


def connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(config.DB_PATH) or ".", exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


@contextlib.contextmanager
def tx():
    """Serialised write transaction: BEGIN IMMEDIATE ... COMMIT (or ROLLBACK)."""
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException as exc:
        # Errors flagged commit=True keep the audit trail / state change made before them
        # (e.g. "execution blocked" or "scope changed"); everything else rolls back.
        con.execute("COMMIT" if getattr(exc, "commit", False) else "ROLLBACK")
        raise
    finally:
        con.close()


@contextlib.contextmanager
def read():
    con = connect()
    try:
        yield con
    finally:
        con.close()


def audit(con, actor: str, event: str, request_id: str | None, **detail) -> None:
    con.execute("INSERT INTO audit_logs(at, actor, event, request_id, detail_json) VALUES (?,?,?,?,?)",
                (iso(utcnow()), actor, event, request_id, json.dumps(detail, default=str)))


def outbox(con, topic: str, **payload) -> None:
    con.execute("INSERT INTO event_outbox(id, at, topic, payload_json) VALUES (?,?,?,?)",
                (new_id("EVT"), iso(utcnow()), topic, json.dumps(payload, default=str)))


def init_schema(con) -> None:
    con.executescript(SCHEMA)


def rows(cur) -> list:
    return [dict(r) for r in cur.fetchall()]
