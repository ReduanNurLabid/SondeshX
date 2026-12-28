"""
"Post as it is": a finished video sent to the Telegram bot goes out unchanged.

Someone on the team sends a video without a story link and taps the first button. The bot asks
for a caption if the video came without one, then sends the video back with the usual approval
buttons. After approval the normal posting job (post_reel.telegram_post) puts it on Facebook,
Instagram, YouTube and TikTok. No website story is needed and nothing is rendered.

The clip has media_type "own" and keeps its caption in "caption".
"""
import json
import re
import subprocess
from typing import Optional

from pipeline.social import team

KIND = "own"
MIN_SECONDS, MAX_SECONDS = 3, 90          # what Facebook takes as a Reel
MAX_CAPTION = 2000                        # Instagram and TikTok stop at 2200
CAPTION_WAIT_HOURS = 0.5
FILE_TYPES = ("video/mp4", "video/quicktime")
BUTTON = "📤 যেমন আছে তেমনই পোস্ট"
ASK_CAPTION = ("ভিডিওর ক্যাপশনটি লিখে পাঠান (৩০ মিনিটের মধ্যে)। প্রথম লাইনটি ইউটিউবের শিরোনাম হবে।")


# ---------------------------------------------------------------- the video
def facts(msg: dict) -> dict:
    """What Telegram says about a video. One sent as a file comes without size and length."""
    v = msg.get("video") or msg.get("document") or {}
    return {"unique": v.get("file_unique_id"), "as_file": not msg.get("video"), "mime": v.get("mime_type") or "",
            "seconds": v.get("duration"), "width": v.get("width"), "height": v.get("height")}


def problem(about: dict) -> str:
    """Why the platforms would refuse this video ('' if nothing is wrong or it is not known yet)."""
    if about.get("mime") and about["mime"] not in FILE_TYPES:
        return "ভিডিওটি MP4 ফাইল নয়। MP4 করে আবার পাঠান।"
    seconds, width, height = (about.get(k) for k in ("seconds", "width", "height"))
    if seconds and not MIN_SECONDS <= seconds < MAX_SECONDS + 1:
        return "ভিডিওটি ৩ থেকে ৯০ সেকেন্ডের মধ্যে হতে হবে।"
    if width and height and width >= height:
        return "ভিডিওটি লম্বালম্বি (৯:১৬) নয়, তাই রিল হিসেবে যাবে না।"
    return ""


def check_file(path: str) -> float:
    """Looks at the downloaded file itself, before anything is uploaded. Returns its length."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-show_format",
                          "-of", "json", path], capture_output=True, encoding="utf-8", check=True).stdout
    info = json.loads(out)
    stream = (info.get("streams") or [{}])[0]
    turn = [d["rotation"] for d in stream.get("side_data_list") or [] if "rotation" in d]
    turn = float(turn[0] if turn else (stream.get("tags") or {}).get("rotate") or 0)
    width, height = stream.get("width"), stream.get("height")
    if round(abs(turn)) % 180 == 90:          # filmed on a phone: stored lying down
        width, height = height, width
    seconds = float(info["format"]["duration"])
    if not width or not height:
        raise ValueError("ফাইলটিতে কোনো ভিডিও নেই।")
    wrong = problem({"seconds": seconds, "width": width, "height": height})
    if wrong:
        raise ValueError(wrong)
    return seconds


# ---------------------------------------------------------------- the caption
def headline(caption: str) -> str:
    """The first line that is not only hashtags: the YouTube title and the name in our lists."""
    lines = [ln.strip() for ln in caption.splitlines() if ln.strip()]
    return next((ln for ln in lines if re.sub(r"#\S+", "", ln).strip()), lines[0] if lines else "")


def as_story(clip: dict) -> dict:
    """The least a story must have for the posting code. It is never saved."""
    title = headline(clip.get("caption") or "")
    return {"story_id": None, "own_video": True, "_lang": "bn" if re.search(r"[\u0980-\u09ff]", title) else "en",
            "daily_buzz": {"title_bn": title, "title_en": title}}


def _state(db):
    return db.collection("admin_config").document("telegram")


def waiting_clip(db, chat_id) -> Optional[str]:
    """The video this person still owes a caption for."""
    from pipeline.social.telegram_clips import _hours_ago
    wait = ((_state(db).get().to_dict() or {}).get("caption_by") or {}).get(str(chat_id)) or {}
    if not wait.get("id") or (wait.get("at") or "") <= _hours_ago(CAPTION_WAIT_HOURS):
        return None
    clip = db.collection("telegram_clips").document(wait["id"]).get().to_dict() or {}
    return wait["id"] if clip.get("status") == "need_caption" else None       # not if it was cancelled


def wait_for_caption(db, chat_id, clip_id: str):
    """clip_id '' ends the waiting."""
    from pipeline.social.telegram_clips import _now
    _state(db).set({"caption_by": {str(chat_id): {"id": clip_id, "at": _now()}}}, merge=True)


# ---------------------------------------------------------------- the steps
def _already_out(db, clip: dict) -> bool:
    """The very same video was approved or posted before."""
    unique = (clip.get("video") or {}).get("unique")
    if not unique:
        return False
    for d in db.collection("telegram_clips").where("unique", "==", unique).stream():
        other = d.to_dict() or {}
        if other.get("clip_id") != clip["clip_id"] and other.get("media_type") == KIND and (
                other.get("status") in ("approved_now", "approved_slot", "posting", "posted")):
            return True
    return False


def choose(db, chat_id, clip: dict):
    """Someone tapped "post as it is"."""
    from pipeline.social import telegram_clips as tgc
    about = clip.get("video") or {}
    wrong = problem(about)
    if not wrong and _already_out(db, clip):
        wrong = "এই ভিডিওটি আগেই অনুমোদন পেয়েছে বা পোস্ট হয়েছে, তাই আবার পোস্ট হবে না।"
    if wrong:
        tgc.move_clip(db, clip["clip_id"], "cancelled", ("need_story",))
        return tgc.send(chat_id, wrong)
    if not tgc.move_clip(db, clip["clip_id"], "need_caption", ("need_story",), media_type=KIND, credit="",
                         unique=about.get("unique")):
        return
    if (clip.get("text") or "").strip():
        return set_caption(db, chat_id, clip["clip_id"], clip["text"])
    tgc.set_waiting_for_news(db, chat_id, False)       # the next message is the caption, not news
    wait_for_caption(db, chat_id, clip["clip_id"])
    tgc.send(chat_id, ASK_CAPTION, [[{"text": "✖ বাতিল", "callback_data": f"x:{clip['clip_id']}"}]])


def set_caption(db, chat_id, clip_id: str, text: str):
    """The caption is here: the video goes to whoever may approve it."""
    from pipeline.social import telegram_clips as tgc
    text = text.strip()
    if len(text) > MAX_CAPTION:
        wait_for_caption(db, chat_id, clip_id)
        return tgc.send(chat_id, "ক্যাপশনটি ২০০০ অক্ষরের বেশি। ছোট করে আবার পাঠান।")
    wait_for_caption(db, chat_id, "")
    clip = db.collection(tgc.COLLECTION).document(clip_id).get().to_dict() or {}
    if not tgc.move_clip(db, clip_id, "preview_sent", ("need_caption",), caption=text, preview_file_id=clip.get("file_id"),
                         duration_s=(clip.get("video") or {}).get("seconds")):
        return tgc.send(chat_id, "এই ভিডিওটি আর অপেক্ষায় নেই।")
    clip["caption"] = text
    try:
        _ask_approval(db, clip)
    except Exception:
        tgc.move_clip(db, clip_id, "need_caption", ("preview_sent",))      # sending the caption again retries
        wait_for_caption(db, chat_id, clip_id)
        raise


def _ask_approval(db, clip: dict):
    from pipeline.social import telegram_clips as tgc
    chat, owner = clip["chat_id"], team.owner_id()
    approver = chat if not owner or team.can_publish(team.role(db, chat)) else owner
    text = clip["caption"]
    note = ("যেমন আছে তেমনই যাবে: ফেসবুক, ইনস্টাগ্রাম, ইউটিউব, টিকটক।\n"
            "⚠️ ভিডিও ও এর শব্দ আমাদের নিজের বা অনুমতি নেওয়া হলে তবেই পোস্ট করুন।\n\n"
            f"ক্যাপশন:\n{text[:600]}{'…' if len(text) > 600 else ''}")
    if str(approver) != str(chat):
        note = f"{team.name_of(db, chat)} এর পাঠানো ভিডিও।\n{note}"
    # Telegram keeps a file a file: one that came as a document cannot be sent back as a video.
    kind = "document" if (clip.get("video") or {}).get("as_file") else "video"
    tgc.tg(f"send{kind.capitalize()}", chat_id=approver, caption=note, **{kind: clip["file_id"]},
           reply_markup={"inline_keyboard": tgc.approval_buttons(clip["clip_id"])})
    if str(approver) != str(chat):
        tgc.tell(chat, "ভিডিওটি অ্যাডমিনের কাছে গেছে। অনুমোদন দিলে পোস্ট হবে।")
