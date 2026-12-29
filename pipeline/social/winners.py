"""
Reels that take off, and what to do while they do.

Runs every hour after the views were read (reel_insights.py). A Reel far above the usual
gets one message to the team: a comment to pin, and newer stories on the same event. For
two days new stories on that event also count for more when an automatic Reel is chosen.
WINNER_ALERTS=off stops all of it.
"""
import os
import statistics
from datetime import datetime, timedelta, timezone
from typing import List, Optional

MIN_VIEWS = 2000
TIMES_TYPICAL = 5
TYPICAL_DAYS = 14
WATCH_HOURS = 48
FOLLOW_UPS_A_DAY = 2
FOLLOW_UP_BONUS = 2.0
TYPICAL_EVERY_HOURS = 12    # the usual number of views moves slowly: work it out twice a day
SETTLED_HOURS = 24          # a younger Reel is still collecting views: not "typical" yet
BN = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")


def on() -> bool:
    return os.getenv("WINNER_ALERTS", "").strip().lower() != "off"


def _ref(db):
    return db.collection("admin_config").document("winners")


def _before(now: datetime, hours: float) -> str:
    return (now - timedelta(hours=hours)).isoformat()


def views(post: dict) -> int:
    seen = post.get("insights") or {}
    return int(seen.get("plays") or seen.get("total_plays") or 0)


def reels(db, now: datetime, hours: float = 24 * TYPICAL_DAYS) -> List[dict]:
    from firebase_admin import firestore
    docs = db.collection("social_posts").where(
        filter=firestore.FieldFilter("posted_at", ">=", _before(now, hours))).stream()
    return [{**d.to_dict(), "_id": d.id} for d in docs
            if (d.to_dict() or {}).get("platform", "facebook_reel") == "facebook_reel"]


def typical(posts: List[dict], now: datetime) -> float:
    seen = [views(p) for p in posts if p["posted_at"] < _before(now, SETTLED_HOURS) and views(p)]
    return statistics.median(seen) if len(seen) >= 5 else 0.0


def new_winners(posts: List[dict], known: dict, now: datetime, usual: float) -> List[dict]:
    bar = max(MIN_VIEWS, TIMES_TYPICAL * usual)
    return [p for p in posts if p["_id"] not in known and p["posted_at"] >= _before(now, WATCH_HOURS) and views(p) >= bar]


def _prompt(headline: str, stories: List[dict]) -> str:
    lines = "\n".join(f"[{n}] {s['daily_buzz']['title_bn']}" for n, s in enumerate(stories, 1))
    return f"""A short video about this news did very well: {headline}

Which of these newer stories are about the SAME event or its direct consequences (new facts, arrests, reactions to it)? The same topic, place or person is not enough.
{lines}

Return JSON only: {{"same": [1]}}"""


def newest_stories(db) -> List[dict]:
    from firebase_admin import firestore
    docs = db.collection("daily_buzz").order_by("published_at", direction=firestore.Query.DESCENDING).limit(100).stream()
    return [{**(d.to_dict() or {}), "story_id": (d.to_dict() or {}).get("story_id") or d.id} for d in docs]


def related(newest: List[dict], win: dict, taken: set) -> List[dict]:
    """Newer, fact-checked stories on the winner's event that were not judged before."""
    from pipeline.processing.llm import generate_json
    from pipeline.processing.deduplicator import _stems
    from pipeline.processing.news_desk import _as_int_list
    words, judged = _stems(win["headline"]), set(win.get("judged") or [])
    found = []
    for s in newest:
        sid, title = s["story_id"], (s.get("daily_buzz") or {}).get("title_bn")
        if (not title or sid in taken or sid in judged or sid == win["story_id"]
                or str(s.get("published_at") or "") <= str(win.get("story_at") or "")
                or (s.get("fact_check") or {}).get("status") != "passed" or len(words & _stems(title)) < 2):
            continue
        found.append(dict(s))
    found = found[:25]
    if not found:
        return []
    reply = generate_json(_prompt(win["headline"], found), temperature=0.0)
    same = _as_int_list(reply.get("same") or []) if isinstance(reply, dict) else []
    win["judged"] = [*judged, *(s["story_id"] for s in found)]
    return [found[n - 1] for n in same if 1 <= n <= len(found)]


def _tell(db, win: dict, stories: List[dict]):
    from pipeline.social import team
    from pipeline.social.telegram_clips import SITE, tell
    text = (f"🔥 এই রিলটি দারুণ চলছে: {f'{win_views(win):,}'.translate(BN)} ভিউ\n{win['headline']}\n"
            f"https://www.facebook.com/reel/{win['video_id']}\n\n"
            "এখনই করুন: পরের মেসেজের লেখাটি কপি করে রিলে কমেন্ট করুন, তারপর কমেন্টটি পিন করুন।")
    buttons = []
    if stories:
        text += "\n\nএকই ঘটনার নতুন খবর:"
        for n, s in enumerate(stories[:3], 1):
            text += f"\n{str(n).translate(BN)}. {s['daily_buzz']['title_bn']}\n{SITE}/story/{s['story_id']}/"
            buttons.append([{"text": f"🎬 {str(n).translate(BN)} রিল বানাও", "callback_data": f"m:{s['story_id']}"}])
    else:
        text += "\n\nএকই ঘটনার নতুন খবর এলে সেটি রিলের জন্য এগিয়ে থাকবে।"
    pin = "এই ঘটনার সর্বশেষ খবর সবার আগে পেতে সন্দেশ এক্সপ্রেস ফলো করুন 🔔"
    people = [uid for uid, p in team.load(db)["people"].items() if p.get("publish")]
    for chat in [team.owner_id(), *people]:
        tell(chat, text, buttons or None)
        tell(chat, pin)


def win_views(win: dict) -> int:
    return int(win.get("views") or 0)


def run(db, now: Optional[datetime] = None) -> int:
    """Alerts for new winners, and looks for new stories on the current ones. Returns the alerts sent."""
    now = now or datetime.now(timezone.utc)
    from pipeline.social.telegram_clips import telegram_ready
    if not on() or not telegram_ready():      # nobody to tell: leave the winners for a run that can
        return 0
    saved = _ref(db).get().to_dict() or {}
    state, usual = saved.get("reels") or {}, saved.get("usual") or {}
    state = {k: w for k, w in state.items() if w["at"] >= _before(now, 24 * 7)}
    if (usual.get("at") or "") < _before(now, TYPICAL_EVERY_HOURS):
        posts = reels(db, now)
        usual = {"at": now.isoformat(), "views": typical(posts, now)}
    else:
        posts = reels(db, now, WATCH_HOURS + 24)
    taken = {p.get("story_id") for p in posts}
    fresh = new_winners(posts, state, now, usual["views"])
    newest = None           # read once, and only when there is a winner to match
    for p in fresh:
        state[p["_id"]] = {"story_id": p.get("story_id"), "headline": p.get("headline") or "", "video_id": p.get("video_id"),
                           "views": views(p), "at": now.isoformat(), "story_at": p.get("story_published_at") or p["posted_at"], "stories": []}
    for key, win in state.items():
        if win["at"] < _before(now, WATCH_HOURS):
            continue
        stories = []
        try:
            newest = newest_stories(db) if newest is None else newest
            stories = related(newest, win, taken)
            win["stories"] = [*win["stories"], *(s["story_id"] for s in stories)]
        except Exception as err:  # noqa: BLE001 - the alert matters more than its suggestions
            print(f"Looking for follow-ups failed: {err}")
        if any(p["_id"] == key for p in fresh):
            _tell(db, win, stories)
            print(f"Winner: {win['headline']} ({win['views']} views), {len(stories)} newer stories")
    _ref(db).set({"reels": state, "usual": usual, "checked_at": now.isoformat()})
    return len(fresh)


def follow_ups(db, now: Optional[datetime] = None) -> set:
    """Stories an automatic Reel should prefer now; empty once two went out in a day."""
    now = now or datetime.now(timezone.utc)
    if not on():
        return set()
    try:
        state = (_ref(db).get().to_dict() or {}).get("reels") or {}
        every = {sid for w in state.values() for sid in w.get("stories") or []}
        if not every:
            return set()
        today = sum(p.get("story_id") in every and p["posted_at"] >= _before(now, 24) for p in reels(db, now, 24))
        return set() if today >= FOLLOW_UPS_A_DAY else {
            sid for w in state.values() if w["at"] >= _before(now, WATCH_HOURS) for sid in w.get("stories") or []}
    except Exception as err:  # noqa: BLE001 - never stops a Reel
        print(f"Follow-ups unavailable: {err}")
        return set()
