"""
Who may use the Telegram bot besides the owner (TELEGRAM_CHAT_ID).

The owner sends /team, gets a one-time invite link and passes it on. Whoever opens it is
added only after the owner confirms. Everyone uses the bot from their own private chat.

    owner      everything, and the only one who can add or remove people
    publisher  sends photos, makes, posts and stops Reels
    helper     sends photos; the owner approves the Reel

One document (admin_config/team), changed only by the Telegram job, which never runs twice
at the same time.
"""
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

INVITE_HOURS = 24
OWNER, PUBLISHER, HELPER = "owner", "publisher", "helper"


def _ref(db):
    return db.collection("admin_config").document("team")


def load(db) -> dict:
    data = _ref(db).get().to_dict() or {}
    return {k: data.get(k) or {} for k in ("invites", "requests", "people")}


def owner_id() -> str:
    return os.getenv("TELEGRAM_CHAT_ID", "").strip()


def role(db, chat_id, owner: Optional[str] = None) -> Optional[str]:
    """What this chat may do; None for strangers and removed people."""
    if str(chat_id) == (owner_id() if owner is None else owner):
        return OWNER
    person = load(db)["people"].get(str(chat_id))
    return None if not person else PUBLISHER if person.get("publish") else HELPER


def can_publish(who: Optional[str]) -> bool:
    return who in (OWNER, PUBLISHER)


def name_of(db, chat_id) -> str:
    if str(chat_id) == owner_id():
        return "অ্যাডমিন"
    return (load(db)["people"].get(str(chat_id)) or {}).get("name") or "টিমের একজন"


def new_invite(db, now: Optional[datetime] = None) -> str:
    now = now or datetime.now(timezone.utc)
    data = load(db)
    code = secrets.token_urlsafe(12)
    data["invites"] = {c: t for c, t in data["invites"].items() if t > now.isoformat()}
    data["invites"][code] = (now + timedelta(hours=INVITE_HOURS)).isoformat()
    _ref(db).set(data)
    return code


def use_invite(db, code: str, chat_id, name: str, now: Optional[datetime] = None) -> bool:
    """Turns a valid invite into a request the owner must confirm. Each link works once."""
    now = now or datetime.now(timezone.utc)
    data = load(db)
    if data["invites"].get(code, "") <= now.isoformat():
        return False
    del data["invites"][code]
    data["requests"][str(chat_id)] = {"name": name, "at": now.isoformat()}
    _ref(db).set(data)
    return True


def answer_request(db, chat_id: str, publish: Optional[bool]) -> Optional[dict]:
    """The owner's answer (publish None = no). Returns the request, or None if it is gone."""
    data = load(db)
    request = data["requests"].pop(chat_id, None)
    if not request:
        return None
    if publish is not None:
        data["people"][chat_id] = {"name": request["name"], "publish": publish,
                                   "added_at": datetime.now(timezone.utc).isoformat()}
    _ref(db).set(data)
    return request


def switch_publish(db, chat_id: str) -> Optional[dict]:
    data = load(db)
    person = data["people"].get(chat_id)
    if person:
        person["publish"] = not person.get("publish")
        _ref(db).set(data)
    return person


def remove(db, chat_id: str) -> Optional[dict]:
    data = load(db)
    person = data["people"].pop(chat_id, None)
    if person:
        _ref(db).set(data)
    return person
