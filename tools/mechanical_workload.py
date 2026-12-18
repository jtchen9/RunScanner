"""Durable cumulative per-registration snapshots. Only managed script motion opts in."""
from contextlib import contextmanager, closing
from contextvars import ContextVar
import json
import logging
import math
from pathlib import Path
import sqlite3
import time

DB = Path(__file__).resolve().parents[1] / ".cache" / "mechanical-workload.sqlite3"
FIELDS = ("forward_m", "backward_m", "cw_deg", "ccw_deg", "turn_motor_sec",
          "move_motor_sec", "turn_count", "move_count", "bump_in2out_count",
          "bump_out2in_count", "correction_count", "turn_failure_count",
          "move_failure_count", "collision_count")
_context = ContextVar("workload", default=None)
log = logging.getLogger(__name__)


@contextmanager
def command(scanner, fields):
    info = None
    if (fields.get("mobility_s1_managed") == "1" and fields.get("registration_uid")
            and fields.get("experiment_id") and "workload_correction" in fields):
        info = dict(scanner=scanner, uid=fields["registration_uid"],
                    experiment=fields["experiment_id"], correction=fields["workload_correction"] == "1")
    token = _context.set(info)
    try:
        yield
    finally:
        _context.reset(token)


@contextmanager
def _connection():
    DB.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(DB, timeout=1)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS runs (
            uid TEXT PRIMARY KEY, scanner TEXT, experiment TEXT, seq INTEGER,
            totals TEXT, updated REAL, ack INTEGER DEFAULT 0)""")
        yield db


def record(**changes):
    """Called after motor stop, never in the gyro control loop."""
    info = _context.get()
    if not info:
        return
    try:
        with _connection() as db:
            db.execute("BEGIN IMMEDIATE")
            uid = info["uid"]
            row = db.execute("SELECT seq, totals FROM runs WHERE uid=?", (uid,)).fetchone()
            seq, totals = (row[0], json.loads(row[1])) if row else (0, dict.fromkeys(FIELDS, 0))
            started = changes.get("move_count") or changes.get("turn_count")
            if started and info["correction"]:
                changes["correction_count"] = 1
            for field, value in changes.items():
                if not math.isfinite(value) or value < 0:
                    raise ValueError("Bad workload increment")
                totals[field] = round(totals[field] + value, 6)
            db.execute("INSERT OR REPLACE INTO runs VALUES(?,?,?,?,?,?,0)",
                       (uid, info["scanner"], info["experiment"], seq+1, json.dumps(totals), time.time()))
        if started:
            info["correction"] = False
    except Exception:
        log.exception("Could not persist mechanical workload")


def pending(scanner):
    try:
        if DB.exists():
            with _connection() as db:
                cutoff = time.time() - 7*86400
                db.execute("DELETE FROM runs WHERE updated < ?", (cutoff,))
                return [dict(registration_uid=uid, experiment_id=name, sequence=seq,
                             totals=json.loads(totals)) for uid, name, seq, totals in db.execute(
                    "SELECT uid,experiment,seq,totals FROM runs WHERE scanner=? AND ack=0 "
                    "ORDER BY updated DESC LIMIT 16", (scanner,))]
    except Exception:
        log.exception("Could not load mechanical workload")
    return []


def acknowledge(acks):
    if not acks:
        return
    try:
        with _connection() as db:
            db.executemany("UPDATE runs SET ack=1 WHERE uid=? AND seq=? AND ack=0", acks)
    except Exception:
        log.exception("Could not acknowledge mechanical workload")
