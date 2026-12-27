"""
The story waiting to become the next automatic Reel.

At a Reel slot the best story is held here while the editor is asked for photos. The
Telegram job (every 5 minutes) claims it once it is due and starts the Reel job, which
checks the record again right before uploading. One document, changed only inside
transactions, so two jobs can never post the same story and the editor can stop it
until the moment it is uploaded.

    waiting -> claimed -> posting -> posted      or cancelled / failed
"""
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

WAIT_MIN = 20            # after asking, how long the editor has to send photos
EXTRA_MIN = 20           # once more after tapping "I'll send photos"
GAP_MIN = 45             # shortest time between two Reels
RETRY_CLAIM_MIN = 20     # a claimed story with no result by then lost its job: try again
GIVE_UP_MIN = 60         # this long after it was due the story is dropped


def _ref(db):
    return db.collection("admin_config").document("reel_slot")


def _change(db, decide: Callable[[dict], Optional[dict]], ref=None) -> Optional[dict]:
    """Applies decide(current record) in a transaction. decide returns the changed fields,
    or None to leave the record alone. Returns the new record, or None if unchanged.
    ref: another record to change the same way (a Telegram clip)."""
    from firebase_admin import firestore
    ref = ref or _ref(db)

    @firestore.transactional
    def run(tx):
        rec = ref.get(transaction=tx).to_dict() or {}
        changes = decide(rec)
        if changes is None:
            return None
        rec.update(changes)
        tx.set(ref, rec)
        return rec

    return run(db.transaction())


def _utc(now: Optional[datetime]) -> datetime:
    return now or datetime.now(timezone.utc)


def _t(rec: dict, key: str) -> datetime:
    return datetime.fromisoformat(rec[key])


def get(db) -> dict:
    return _ref(db).get().to_dict() or {}


def is_open(rec: dict) -> bool:
    return rec.get("status") in ("waiting", "claimed")


def is_expired(rec: dict, now: datetime) -> bool:
    return is_open(rec) and now > _t(rec, "due_at") + timedelta(minutes=GIVE_UP_MIN)


def is_ready(rec: dict, now: datetime) -> bool:
    """Due and not yet taken, or taken by a job that never finished."""
    if not is_open(rec) or is_expired(rec, now):
        return False
    if rec["status"] == "waiting":
        return now >= _t(rec, "due_at")
    return now >= _t(rec, "claimed_at") + timedelta(minutes=RETRY_CLAIM_MIN)


def hold(db, story: dict, voiced: bool, now: Optional[datetime] = None) -> dict:
    now = _utc(now)
    rec = {"story_id": story["story_id"], "title": story["daily_buzz"]["title_bn"], "status": "waiting",
           "voiced": voiced, "asked_at": now.isoformat(),
           "due_at": (now + timedelta(minutes=WAIT_MIN)).isoformat()}
    _ref(db).set(rec)
    return rec


def extend(db, story_id: str, now: Optional[datetime] = None) -> Optional[dict]:
    """The editor is getting photos: more time, once. None if this story is not waiting."""
    now = _utc(now)

    def decide(rec):
        if rec.get("story_id") != story_id or rec.get("status") != "waiting":
            return None
        if rec.get("extended"):
            return {}
        return {"extended": True, "due_at": max(_t(rec, "due_at"), now + timedelta(minutes=EXTRA_MIN)).isoformat()}
    return _change(db, decide)


def hurry(db, story_id: str, now: Optional[datetime] = None) -> bool:
    """The editor wants the held story posted at once, whatever the gap to the last Reel."""
    now = _utc(now)
    return _change(db, lambda rec: {"due_at": now.isoformat(), "now": True}
                   if rec.get("story_id") == story_id and rec.get("status") == "waiting" else None) is not None


def cancel(db, story_id: str) -> bool:
    """Stops the automatic Reel of this story. False if there was nothing left to stop."""
    return _change(db, lambda rec: {"status": "cancelled"}
                   if rec.get("story_id") == story_id and is_open(rec) else None) is not None


def claim(db, now: Optional[datetime] = None, takeover: bool = False) -> Optional[dict]:
    """Takes the story if it is ready; only one caller gets it. A new slot run may also take
    over a story another job claimed (takeover): start_posting still lets only one post."""
    now = _utc(now)

    def decide(rec):
        taken = takeover and rec.get("status") == "claimed" and not is_expired(rec, now)
        return {"status": "claimed", "claimed_at": now.isoformat()} if taken or is_ready(rec, now) else None
    return _change(db, decide)


def release(db, story_id: str):
    """The Reel job could not be started: the next Telegram run tries again."""
    _change(db, lambda rec: {"status": "waiting"}
            if rec.get("story_id") == story_id and rec.get("status") == "claimed" else None)


def expire(db, now: Optional[datetime] = None) -> Optional[dict]:
    now = _utc(now)
    return _change(db, lambda rec: {"status": "failed", "reason": "too late"} if is_expired(rec, now) else None)


def start_posting(db, story_id: str) -> bool:
    """The last gate before uploading: True for exactly one job, and only if not cancelled."""
    return _change(db, lambda rec: {"status": "posting"}
                   if rec.get("story_id") == story_id and rec.get("status") == "claimed" else None) is not None


def finish(db, story_id: str, status: str, reason: str = ""):
    _change(db, lambda rec: {"status": status, "reason": reason} if rec.get("story_id") == story_id else None)
