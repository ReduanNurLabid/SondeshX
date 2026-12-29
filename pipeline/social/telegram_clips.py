"""Telegram inbox for editor-supplied video clips and photos.

The editor sends a short news video (under 20 MB), or 1-4 photos as one album, to the
Sondesh bot (several photos: a different one behind each key point), with the story
link from sondesh.web.app in the caption (or picks one of the latest top stories from
buttons). A Reel is rendered from the clip with the story's hook, key points, voice and
music, sent back as a preview, and posted to Facebook and Instagram only after the
editor taps "Post now" or "Post at next slot". A finished video can also go out unchanged
("post as it is", own_video.py).

This module is the light part that runs every few minutes (telegram_poll.yml): it
reads new Telegram updates, keeps the queue in Firestore (collection telegram_clips)
and starts the heavy render / post runs of facebook_reels.yml.

Statuses: need_story (-> need_caption, for a finished video) -> rendering -> preview_sent -> approved_now | approved_slot
          -> posting -> posted; or cancelled / failed.
"""
import os
import re
import sys
from datetime import datetime, timezone
from typing import Optional

import requests

from pipeline import news_requests
from pipeline.social import own_video, photo_brief, reel_language, reel_slot, team
from pipeline.storage.firebase_service import get_firestore_client

API = "https://api.telegram.org"
SITE = "sondesh.web.app"
STORY_RE = re.compile(r"sondesh\.web\.app/(?:story/|\?story=)([0-9a-f-]{36})", re.I)
MAX_BYTES = 20 * 1024 * 1024        # Telegram bots cannot download larger files
COLLECTION = "telegram_clips"


# ---------------------------------------------------------------- Telegram API
def _token() -> str:
    return os.environ["TELEGRAM_BOT_TOKEN"]


class TelegramUnavailable(RuntimeError):
    """Telegram's servers did not answer (502/503/504, timeouts): a short outage on their side."""


def tg(method: str, **params) -> dict:
    """Calls the Bot API. Telegram has brief outages ("Bad Gateway"), so server errors and
    network failures are retried a few times before giving up."""
    import time
    files = params.pop("files", None)
    last = ""
    for attempt in range(4):
        if files:  # an upload's file handles must be rewound before a retry
            for item in files.values():
                if hasattr(item[1], "seek"):
                    item[1].seek(0)
        try:
            r = requests.post(f"{API}/bot{_token()}/{method}", data=params if files else None,
                              json=None if files else params, files=files, timeout=120)
        except requests.RequestException as err:
            last = str(err)[:200]
        else:
            data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            if data.get("ok"):
                return data["result"]
            if r.status_code < 500 and r.status_code != 429:
                raise RuntimeError(f"Telegram {method} failed: {data.get('description') or r.status_code}")
            last = str(data.get("description") or r.status_code)
        time.sleep(3 * (attempt + 1))
    raise TelegramUnavailable(f"Telegram {method} failed: {last}")


def download_file(file_id: str, path: str) -> str:
    info = tg("getFile", file_id=file_id)
    with requests.get(f"{API}/file/bot{_token()}/{info['file_path']}", stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return path


def send(chat_id, text: str, buttons: Optional[list] = None) -> dict:
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    return tg("sendMessage", **params)


def send_video(chat_id, path: str, caption: str, buttons: Optional[list] = None) -> dict:
    import json
    params = {"chat_id": str(chat_id), "caption": caption[:1000], "supports_streaming": "true"}
    if buttons:
        params["reply_markup"] = json.dumps({"inline_keyboard": buttons})
    with open(path, "rb") as f:
        return tg("sendVideo", files={"video": ("reel.mp4", f, "video/mp4")}, **params)


def telegram_ready() -> bool:
    return bool(os.getenv("TELEGRAM_CHAT_ID", "").strip() and os.getenv("TELEGRAM_BOT_TOKEN"))


def notify_editor(text: str):
    """Message the editor (posted / failed alerts). Silent when the bot is not set up."""
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not chat or not os.getenv("TELEGRAM_BOT_TOKEN"):
        return
    try:
        send(chat, text)
    except Exception as err:  # noqa: BLE001 - an alert must never break posting
        print(f"Telegram alert failed: {err}")


def tell(chat_id, text: str, buttons: Optional[list] = None):
    """Message a team member. Someone who blocked the bot must not stop anyone else's work."""
    try:
        send(chat_id, text, buttons)
    except Exception as err:  # noqa: BLE001
        print(f"Message to a team member failed: {err}")


def tell_about_clip(db, clip: dict, text: str):
    """News about a Reel, to whoever sent it and, if that was a team member, to the owner."""
    if str(clip["chat_id"]) == team.owner_id():
        send(clip["chat_id"], text)
        return
    tell(clip["chat_id"], text)
    title = clip_title(db, clip)
    notify_editor(f"{team.name_of(db, clip['chat_id'])} এর রিল: {title}\n{text}")


def offer_again(db, clip: dict, text: str):
    """A Reel that was refused before it went out: the approval buttons again, for whoever may use them."""
    chat, owner = clip["chat_id"], team.owner_id()
    text = f"⚠️ {clip_title(db, clip)}\n{text}"
    may = not owner or team.can_publish(team.role(db, chat))
    if may:
        tell(chat, f"{text}\n\nসমস্যা মিটলে আবার চাপুন:", approval_buttons(clip["clip_id"]))
    else:
        tell(chat, text)
    if owner and str(owner) != str(chat):
        tell(owner, f"{text}\n\nসমস্যা মিটলে আবার চাপুন:", approval_buttons(clip["clip_id"]))


def deliver_preview(db, clip: dict, path: str, caption: str) -> str:
    """Sends the preview to whoever may approve it; returns Telegram's id of the video.
    A helper sees their Reel too, but the buttons go to the owner."""
    chat, owner, buttons = clip["chat_id"], team.owner_id(), approval_buttons(clip["clip_id"])
    if not owner or team.can_publish(team.role(db, chat)):
        return send_video(chat, path, caption, buttons)["video"]["file_id"]
    sender = team.name_of(db, chat)
    file_id = send_video(owner, path, f"{sender} এর পাঠানো ছবি/ভিডিও দিয়ে তৈরি।\n{caption}", buttons)["video"]["file_id"]
    try:
        tg("sendVideo", chat_id=chat, video=file_id, caption=f"{caption}\n\nঅ্যাডমিন অনুমোদন দিলে পোস্ট হবে।"[:1000])
    except Exception as err:  # noqa: BLE001 - the owner already has it
        print(f"Preview to a team member failed: {err}")
    return file_id


def approval_buttons(clip_id: str) -> list:
    return [[{"text": "✅ Post now", "callback_data": f"a:{clip_id}:now"},
             {"text": "🕒 Next slot", "callback_data": f"a:{clip_id}:slot"}],
            [{"text": "✖ Cancel", "callback_data": f"x:{clip_id}"}]]


# ---------------------------------------------------------------- GitHub
def dispatch(inputs: dict):
    """Starts a facebook_reels.yml run (render a preview or post an approved clip)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    r = requests.post(
        f"https://api.github.com/repos/{repo}/actions/workflows/facebook_reels.yml/dispatches",
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}",
                 "Accept": "application/vnd.github+json"},
        json={"ref": "main", "inputs": inputs}, timeout=30)
    if r.status_code >= 300:
        raise RuntimeError(f"could not start the Reel job: {r.status_code} {r.text[:200]}")


# ---------------------------------------------------------------- stories
def latest_top_stories(db, n: int = 5) -> list:
    from firebase_admin import firestore
    docs = (db.collection("daily_buzz").order_by("published_at", direction=firestore.Query.DESCENDING)
            .limit(40).stream())
    stories = []
    for d in docs:
        s = d.to_dict()
        if (s.get("fact_check") or {}).get("status") != "passed" or not (s.get("daily_buzz") or {}).get("title_bn"):
            continue
        s["story_id"] = s.get("story_id") or d.id
        stories.append(s)
    stories.sort(key=lambda s: float(s.get("importance_score") or 0), reverse=True)
    return stories[:n]


def clip_title(db, clip: dict) -> str:
    """The story's headline, or the first caption line of a video posted as it is."""
    return own_video.headline(clip.get("caption") or "") if clip.get("media_type") == own_video.KIND \
        else story_title(db, clip.get("story_id") or "") or ""


def story_title(db, story_id: str) -> Optional[str]:
    if not story_id:
        return None
    snap = db.collection("daily_buzz").document(story_id).get()
    return (snap.to_dict() or {}).get("daily_buzz", {}).get("title_bn") if snap.exists else None


def credit_from(text: str) -> str:
    """Any text the editor writes next to the link is used as the on-screen credit."""
    text = re.sub(r"(?:https?://)?\S*sondesh\.web\.app\S*", "", text or "")
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"^(?:source|credit|photo|উৎস|ভিডিও|ছবি)\s*[:：-]\s*", "", text.strip(), flags=re.I)
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return line[:40] or "সংগৃহীত"


# ---------------------------------------------------------------- inbox
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


HELP_TEXT = ("ভিডিও (২০ এমবির কম) অথবা ১-৩টি ছবি একসঙ্গে পাঠান, ক্যাপশনে sondesh.web.app এর খবরের লিংক দিন। "
             "লিংক না দিলে সাম্প্রতিক খবর থেকে বেছে নিতে বলব। লিংকের পাশে লেখা থাকলে সেটা সূত্র হিসেবে দেখাবে। "
             "একাধিক ছবি দিলে প্রতিটি মূল তথ্যের সঙ্গে আলাদা ছবি দেখাবে। "
             f"তৈরি ভিডিও হুবহু পোস্ট করতে লিংক ছাড়া, ক্যাপশনসহ পাঠিয়ে '{own_video.BUTTON}' চাপুন। "
             "/reels পাঠালে এখনই রিলের সম্ভাবনাময় খবরের তালিকা পাঠাব।\n"
             "⏳ পরের রিল: কোন রিল কখন যাবে, আর তা এখনই পোস্ট বা বন্ধ করা।\n"
             "➕ খবর দিন: কোনো শিরোনাম, লেখার অংশ বা সংবাদমাধ্যমের লিংক দিলে পরের আপডেটে খবরটি সাইটে তোলার চেষ্টা করব।")
TEAM_HELP = "\n/team পাঠালে টিমের সেটিংস: কাউকে যোগ করা, কে পোস্ট করতে পারবে, কাউকে বাদ দেওয়া।"
# Buttons that stay at the bottom of the chat. Telegram sends their label as a normal message.
MENU = {"🎯 রিলের খবর": "reels", "⏳ পরের রিল": "next", "➕ খবর দিন": "add", "❓ সাহায্য": "help", "👥 টিম": "team"}
MENU_VERSION = "2"      # raise it when the buttons change, so everyone gets the new ones


def menu_keyboard(who: str) -> dict:
    labels = [label for label, command in MENU.items() if command != "team" or who == team.OWNER]
    rows = [[{"text": label} for label in labels[i:i + 2]] for i in range(0, len(labels), 2)]
    return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True}


def show_menus(db):
    """Gives the owner and every member their buttons: once, and again if their role changes."""
    owner = team.owner_id()
    if not owner:
        return
    state_ref = db.collection("admin_config").document("telegram")
    shown = (state_ref.get().to_dict() or {}).get("menus") or {}
    people = team.load(db)["people"]
    for uid, who in {**{u: team.PUBLISHER if p.get("publish") else team.HELPER for u, p in people.items()},
                     owner: team.OWNER}.items():
        want = f"{MENU_VERSION}:{who}"
        if shown.get(uid) == want:
            continue
        try:
            tg("sendMessage", chat_id=uid, text="নিচের বোতামগুলো ব্যবহার করুন, আর কিছু লিখতে হবে না।",
               reply_markup=menu_keyboard(who))
        except TelegramUnavailable:
            continue                       # try again on the next run
        except RuntimeError as err:        # they blocked the bot: do not try every five minutes
            print(f"Buttons not sent to a team member: {err}")
        state_ref.set({"menus": {uid: want}}, merge=True)


MAX_PHOTOS = 4   # hook + three key points


def _media(msg: dict):
    """(kind, file_id, size) for a video or photo message, else None."""
    doc = msg.get("document") or {}
    mime = doc.get("mime_type", "")
    if msg.get("video"):
        v = msg["video"]
        return "video", v["file_id"], v.get("file_size") or 0
    if mime.startswith("video/"):
        return "video", doc["file_id"], doc.get("file_size") or 0
    if msg.get("photo"):
        p = msg["photo"][-1]                       # largest size Telegram made
        return "photo", p["file_id"], p.get("file_size") or 0
    if mime.startswith("image/"):
        return "photo", doc["file_id"], doc.get("file_size") or 0
    return None


def handle_message(db, msg: dict, allowed: str, groups: Optional[dict] = None):
    chat_id = msg["chat"]["id"]
    text = msg.get("caption") or msg.get("text") or ""
    who = team.role(db, chat_id, allowed)
    if not who:
        return handle_invite(db, msg, text)    # strangers are ignored unless they bring an invite
    media = _media(msg)
    if not media:
        plain = text.strip() and text.strip() not in MENU and not text.strip().startswith(("/", "／"))
        owed = own_video.waiting_clip(db, chat_id)
        if owed and plain:
            return own_video.set_caption(db, chat_id, owed, text)
        waiting = waits_for_news(db, chat_id)
        if waiting:
            set_waiting_for_news(db, chat_id, False)
        if waiting and plain:
            return take_news(db, chat_id, msg["message_id"], text)
        command = MENU.get(text.strip()) or text.strip().lstrip("/／").lower()
        if command.startswith(("reels", "candidates", "রিল")):
            # asking for the list again starts over: forget any "I'll send media" choice
            set_pending(db, chat_id, None)
            if not send_digest(db, chat_id, team.can_publish(who)):
                send(chat_id, "এখন রিলের মতো নতুন কোনো খবর নেই।")
        elif command == "next":
            show_next(db, chat_id, who)
        elif command == "add":
            own_video.wait_for_caption(db, chat_id, "")
            set_waiting_for_news(db, chat_id, True)
            send(chat_id, ADD_NEWS, [[{"text": "📋 এআই প্রম্পট নিন", "callback_data": "np:news"}],
                                     [{"text": "✖ থাক", "callback_data": "nc:news"}]])
        elif command.startswith(("team", "টিম")):
            if who == team.OWNER:
                show_team(db, chat_id)
            else:
                send(chat_id, "টিমের সেটিংস শুধু অ্যাডমিন বদলাতে পারেন।")
        elif command.startswith(("start", "help")):
            tg("sendMessage", chat_id=chat_id, text=HELP_TEXT + (TEAM_HELP if who == team.OWNER else ""),
               disable_web_page_preview=True, reply_markup=menu_keyboard(who))
        elif len(text.strip()) >= 15:
            send(chat_id, "এটি খবর হিসেবে দিতে চাইলে আগে ➕ খবর দিন বোতাম চাপুন, তারপর লেখাটি পাঠান।")
        return
    kind, file_id, size = media
    if size > MAX_BYTES:
        send(chat_id, "ফাইলটি ২০ এমবির বেশি। ছোট করে আবার পাঠান।")
        return

    # News with its photo: the filled-in form as the caption, or any text after tapping "add news".
    news = news_requests.is_form(text)
    if not news and waits_for_news(db, chat_id) and not pending_story(db, chat_id) and not STORY_RE.search(text):
        gathered = (groups or {}).get(msg.get("media_group_id")) or {}
        if text.strip() or gathered.get("news"):
            news = True
        elif not msg.get("media_group_id"):
            send(chat_id, "ছবির সঙ্গে খবরের লেখাও লাগবে। ছবিটি আবার পাঠান, ক্যাপশনে লেখাটি পেস্ট করুন।")
            return

    # An album arrives as one message per photo/video: gather them, start once per album.
    # Telegram numbers messages per chat, so a member's clip also carries their chat id.
    clip_id = str(msg["message_id"]) if who == team.OWNER else f"{chat_id}-{msg['message_id']}"
    gid = msg.get("media_group_id")
    if gid and groups is not None:
        g = groups.setdefault(gid, {"chat_id": chat_id, "clip_id": clip_id,
                                    "items": [], "text": "", "message_id": msg["message_id"]})
        g["news"] = g.get("news") or news
        g["items"].append((kind, file_id))
        if text and not g["text"]:
            g["text"] = text
        return
    if news:
        return take_news(db, chat_id, msg["message_id"], text, [(kind, file_id)])
    start_clip(db, chat_id, clip_id, [(kind, file_id)], text, video=own_video.facts(msg) if kind == "video" else None)


# ---------------------------------------------------------------- the team
def handle_invite(db, msg: dict, text: str):
    """/start <code> from the invite link: ask the owner to confirm this person."""
    words = text.split()
    chat, sender = msg["chat"], msg.get("from") or {}
    if len(words) != 2 or words[0] != "/start" or chat.get("type") != "private":
        return
    name = " ".join(filter(None, (sender.get("first_name"), sender.get("last_name"))))[:40] or "নাম নেই"
    if not team.use_invite(db, words[1], chat["id"], name):
        send(chat["id"], "এই লিংকটি আর কাজ করছে না। নতুন লিংক চেয়ে নিন।")
        return
    handle = f" (@{sender['username']})" if sender.get("username") else ""
    uid = chat["id"]
    send(team.owner_id(), f"👤 {name}{handle} টিমে যোগ দিতে চান। কী করতে পারবেন?",
         [[{"text": "📷 শুধু ছবি দেবেন", "callback_data": f"t:photo:{uid}"}],
          [{"text": "✅ ছবি দেবেন ও পোস্ট করবেন", "callback_data": f"t:post:{uid}"}],
          [{"text": "✖ না", "callback_data": f"t:no:{uid}"}]])
    send(uid, "অনুরোধ পাঠানো হয়েছে। অ্যাডমিন অনুমোদন দিলে জানাব।")


def show_team(db, chat_id, message_id=None):
    people = sorted(team.load(db)["people"].items(), key=lambda p: p[1].get("added_at") or "")
    lines, buttons = ["👥 টিম", "", "অ্যাডমিন: আপনি"], []
    for uid, p in people:
        lines.append(f"{p['name']}: {'ছবি দেন ও পোস্ট করেন' if p.get('publish') else 'শুধু ছবি দেন'}")
        buttons.append([{"text": f"{p['name'][:20]}: {'📷 শুধু ছবি' if p.get('publish') else '✅ পোস্ট করতে দিন'}",
                         "callback_data": f"t:flip:{uid}"},
                        {"text": "✖ বাদ দিন", "callback_data": f"t:del:{uid}"}])
    if not people:
        lines.append("এখনো আর কেউ নেই।")
    buttons.append([{"text": "➕ নতুন কাউকে যোগ করুন", "callback_data": "t:add"}])
    if message_id:
        try:
            tg("editMessageText", chat_id=chat_id, message_id=message_id, text="\n".join(lines),
               reply_markup={"inline_keyboard": buttons})
            return
        except RuntimeError:
            pass
    send(chat_id, "\n".join(lines), buttons)


ROLE_TEXT = {True: "আপনি এখন ছবি দিতে এবং রিল পোস্ট করতে পারবেন।",
             False: "আপনি এখন ছবি ও ভিডিও দিতে পারবেন। অ্যাডমিন অনুমোদন দিলে রিল পোস্ট হবে।"}


def handle_team(db, chat_id, message_id, action: str, uid: str = ""):
    """The owner's taps on the /team settings and on join requests."""
    if action == "add":
        code = team.new_invite(db)
        link = f"https://t.me/{tg('getMe')['username']}?start={code}"
        send(chat_id, f"এই লিংকটি তাকে পাঠান। তিনি লিংক খুলে Start চাপলে আপনার অনুমোদন চাইব।\n{link}\n\n"
                      f"লিংকটি একবার কাজ করবে, {str(team.INVITE_HOURS).translate(BN_NUM)} ঘণ্টা পর্যন্ত।")
    elif action in ("photo", "post", "no"):
        publish = None if action == "no" else action == "post"
        request = team.answer_request(db, uid, publish)
        try:
            tg("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id, reply_markup={"inline_keyboard": []})
        except RuntimeError:
            pass
        if not request:
            send(chat_id, "এই অনুরোধের উত্তর আগেই দেওয়া হয়েছে।")
        elif publish is None:
            send(chat_id, f"ঠিক আছে, {request['name']} যোগ হননি।")
        else:
            tell(uid, f"আপনি সন্দেশ এক্সপ্রেস টিমে যোগ হয়েছেন। {ROLE_TEXT[publish]}\n\n{HELP_TEXT}")
            show_team(db, chat_id)
    elif action == "flip":
        person = team.switch_publish(db, uid)
        if person:
            tell(uid, ROLE_TEXT[person["publish"]])
        show_team(db, chat_id, message_id)
    elif action == "del":
        if team.remove(db, uid):
            set_pending(db, uid, None)
            db.collection("admin_config").document("telegram").set({"menus": {uid: ""}}, merge=True)
            try:
                tg("sendMessage", chat_id=uid, text="আপনাকে টিম থেকে বাদ দেওয়া হয়েছে।",
                   reply_markup={"remove_keyboard": True})
            except RuntimeError as err:
                print(f"Message to a removed member failed: {err}")
        show_team(db, chat_id, message_id)


# "I'll send photos for this story", remembered separately for each person
def pending_story(db, chat_id) -> Optional[str]:
    state = db.collection("admin_config").document("telegram").get().to_dict() or {}
    choice = (state.get("pending_by") or {}).get(str(chat_id)) or {}
    return choice["id"] if choice.get("id") and (choice.get("at") or "") > _hours_ago(3) else None


def set_pending(db, chat_id, story_id: Optional[str]):
    choice = {"id": story_id, "at": _now()} if story_id else {}
    db.collection("admin_config").document("telegram").set({"pending_by": {str(chat_id): choice}}, merge=True)


def others_note(db, chat_id, story_id: str) -> str:
    """A line saying who else is already working on this story ('' if nobody)."""
    state = db.collection("admin_config").document("telegram").get().to_dict() or {}
    busy = {c for c in (state.get("pending_by") or {}) if pending_story(db, c) == story_id}
    busy |= {str(c["chat_id"]) for c in story_clips(db, story_id) if c.get("status") not in ("cancelled", "failed")}
    names = [team.name_of(db, c) for c in sorted(busy - {str(chat_id)})]
    return f"\n⚠️ এই খবর নিয়ে কাজ করছেন: {', '.join(names)}" if names else ""


def story_clips(db, story_id: str) -> list:
    return [d.to_dict() or {} for d in db.collection(COLLECTION).where("story_id", "==", story_id).stream()]


def start_clip(db, chat_id, clip_id: str, items: list, text: str, group_id: Optional[str] = None,
               story_id: Optional[str] = None, video: Optional[dict] = None):
    videos = [f for k, f in items if k == "video"]
    kind = "video" if videos else "photo"
    file_ids = videos[:1] if videos else [f for _, f in items][:MAX_PHOTOS]
    noun = "ভিডিও" if kind == "video" else ("ছবিগুলো" if len(file_ids) > 1 else "ছবি")
    clip = {"clip_id": clip_id, "chat_id": chat_id, "media_type": kind, "file_ids": file_ids,
            "file_id": file_ids[0], "credit": credit_from(text), "created_at": _now()}
    if group_id:
        clip["media_group_id"] = group_id
    m = STORY_RE.search(text or "")
    story_id = story_id or (m.group(1) if m else None)
    if not story_id:
        story_id = pending_story(db, chat_id)
        if story_id:
            set_pending(db, chat_id, None)
    if story_id and story_title(db, story_id):
        note = others_note(db, chat_id, story_id)
        ask = english_ready(db, story_id)
        clip.update(story_id=story_id, status="need_lang" if ask else "rendering", asked_at=_now())
        db.collection(COLLECTION).document(clip_id).set(clip)
        reel_slot.cancel(db, story_id)     # the editor's Reel replaces the automatic one
        if ask:
            ask_language(db, chat_id, clip_id, f"পেয়েছি ({noun})। খবর: {story_title(db, story_id)}{note}")
            return
        start_render(db, clip_id)
        send(chat_id, f"পেয়েছি ({noun})। খবর: {story_title(db, story_id)}\nরিল তৈরি হচ্ছে, কয়েক মিনিটের মধ্যে প্রিভিউ পাঠাব।{note}")
        return

    choices = latest_top_stories(db)
    if video:                          # a finished video needs no story at all
        clip.update(video=video, text=text or "")
    if not choices and not video:
        send(chat_id, "কোনো খবর পাওয়া যায়নি। ক্যাপশনে sondesh.web.app এর খবরের লিংক দিয়ে আবার পাঠান।")
        return
    clip.update(status="need_story", choices=[s["story_id"] for s in choices])
    db.collection(COLLECTION).document(clip_id).set(clip)
    buttons = [[{"text": s["daily_buzz"]["title_bn"][:60], "callback_data": f"s:{clip_id}:{i}"}]
               for i, s in enumerate(choices)]
    if video:
        buttons.insert(0, [{"text": own_video.BUTTON, "callback_data": f"o:{clip_id}"}])
    buttons.append([{"text": "✖ Cancel", "callback_data": f"x:{clip_id}"}])
    ask = f"এই {noun} কোন খবরের? বেছে নিন:" if choices else "ভিডিওটি পেয়েছি।"
    if video:
        ask = "ভিডিওটি কি তৈরি, হুবহু পোস্ট হবে?" + (" নাকি কোনো খবরের রিল বানাব? বেছে নিন:" if choices else "")
    send(chat_id, ask, buttons)


def handle_callback(db, cb: dict, allowed: str):
    chat_id = cb["message"]["chat"]["id"]
    try:  # stops the button's spinner; Telegram refuses this for taps older than a few minutes
        tg("answerCallbackQuery", callback_query_id=cb["id"])
    except RuntimeError:
        pass
    who = team.role(db, chat_id, allowed)
    if not who:
        return
    parts = (cb.get("data") or "").split(":")
    if parts[0] == "t":
        if who == team.OWNER:
            handle_team(db, chat_id, cb["message"]["message_id"], *parts[1:3])
        return
    if parts[0] == "tk" and len(parts) > 1:
        from pipeline.social import shorts
        return shorts.tiktok_done(db, chat_id, parts[1])
    if parts[0] == "np":
        return send_news_prompt(db, chat_id)
    if parts[0] in ("nc", "nx"):
        return handle_news_tap(db, chat_id, cb["message"]["message_id"], who, parts)
    if parts[0] in ("m", "n", "a", "p", "u") and not team.can_publish(who):   # also old buttons, after a change
        send(chat_id, "আপনি ছবি দিতে পারবেন, তবে রিল বানানো, পোস্ট বা বন্ধ করা অ্যাডমিনের কাজ।")
        return
    if parts[0] in ("m", "w") and len(parts) > 1:
        return handle_candidate(db, chat_id, parts[0], parts[1], parts[2] if len(parts) > 2 else "")
    if parts[0] == "n" and len(parts) > 1:
        return handle_reject(db, chat_id, cb["message"]["message_id"], parts[1])
    if parts[0] == "p" and len(parts) > 1:
        return post_held_now(db, chat_id, cb["message"]["message_id"], parts[1])
    if parts[0] == "u" and len(parts) > 1:
        clear_rejection(db, parts[1])
        send(chat_id, "ঠিক আছে, খবরটি আবার রিলের তালিকায় ফিরল।")
        return
    if parts[0] == "c":  # cancel "I'll send media" and show the candidates again
        set_pending(db, chat_id, None)
        try:
            tg("editMessageReplyMarkup", chat_id=chat_id, message_id=cb["message"]["message_id"],
               reply_markup={"inline_keyboard": []})
        except RuntimeError:
            pass
        send(chat_id, "বাতিল করা হয়েছে।")
        if not send_digest(db, chat_id, team.can_publish(who)):
            send(chat_id, "এখন রিলের মতো নতুন কোনো খবর নেই।")
        return
    ref = db.collection(COLLECTION).document(parts[1]) if len(parts) > 1 else None
    clip = ref.get().to_dict() if ref and ref.get().exists else None
    if not clip:
        send(chat_id, "এই ভিডিওটি আর তালিকায় নেই।")
        return
    mine = str(clip["chat_id"]) == str(chat_id)
    if not mine and not team.can_publish(who):
        return
    try:  # remove the buttons that were just used
        tg("editMessageReplyMarkup", chat_id=chat_id, message_id=cb["message"]["message_id"],
           reply_markup={"inline_keyboard": []})
    except RuntimeError:
        pass

    kind = parts[0]
    if kind == "x":
        cancel_clip(db, chat_id, who, clip)
    elif kind == "o" and clip.get("status") == "need_story" and clip.get("video"):
        own_video.choose(db, chat_id, clip)
    elif kind == "s" and clip.get("status") == "need_story":
        story_id = clip["choices"][int(parts[2])]
        ask = english_ready(db, story_id)
        if not move_clip(db, clip["clip_id"], "need_lang" if ask else "rendering", ("need_story",), story_id=story_id, asked_at=_now()):
            return
        clear_rejection(db, story_id)
        reel_slot.cancel(db, story_id)
        if ask:
            ask_language(db, chat_id, clip["clip_id"], f"খবর: {story_title(db, story_id)}")
            return
        start_render(db, clip["clip_id"])
        send(chat_id, f"খবর: {story_title(db, story_id)}\nরিল তৈরি হচ্ছে, কয়েক মিনিটের মধ্যে প্রিভিউ পাঠাব।")
    elif kind == "l" and clip.get("status") == "need_lang" and parts[-1] in reel_language.LANGUAGES:
        if move_clip(db, clip["clip_id"], "rendering", ("need_lang",), lang=parts[-1]):
            start_render(db, clip["clip_id"])
            send(chat_id, f"{reel_language.LANGUAGES[parts[-1]]} রিল তৈরি হচ্ছে, কয়েক মিনিটের মধ্যে প্রিভিউ পাঠাব।")
    elif kind == "a" and clip.get("status") in ("preview_sent", "approved_slot") and clip.get("story_id") and already_posted(db, clip["story_id"]):
        send(chat_id, "এই খবরের রিল আগেই পোস্ট হয়েছে, তাই আবার পোস্ট হবে না।")
    elif kind == "a" and clip.get("status") in ("preview_sent", "approved_slot") and clip.get("story_id") and any(
            str(c["chat_id"]) != str(clip["chat_id"]) and c.get("status") in ("approved_now", "approved_slot", "posting", "posted")
            for c in story_clips(db, clip["story_id"])):
        send(chat_id, "এই খবরের আরেকজনের রিল আগেই অনুমোদন পেয়েছে, তাই এটি পোস্ট হবে না।")
    elif kind == "a" and clip.get("status") in ("preview_sent", "approved_slot"):
        was = clip["status"]
        if parts[2] == "now":
            if not move_clip(db, clip["clip_id"], "approved_now", (was,)):
                return send(chat_id, "রিলটির অবস্থা এইমাত্র বদলেছে। ⏳ পরের রিল চাপলে এখনকার অবস্থা দেখবেন।")
            try:
                dispatch({"telegram_post": clip["clip_id"], "dry_run": "false"})
            except Exception as err:  # noqa: BLE001 - nothing was posted: give the buttons back
                move_clip(db, clip["clip_id"], was, ("approved_now",))
                print(f"Could not start posting {clip['clip_id']}: {err}")
                send(chat_id, "পোস্ট শুরু করা যায়নি। একটু পরে আবার চাপুন।", approval_buttons(clip["clip_id"]))
                return
            send(chat_id, "পোস্ট করা হচ্ছে (ফেসবুক, ইনস্টাগ্রাম, ইউটিউব, টিকটক)। কয়েক মিনিট লাগবে।"
                 if clip.get("media_type") == own_video.KIND else "পোস্ট করা হচ্ছে (ফেসবুক, তারপর ইনস্টাগ্রাম)।")
        elif was == "approved_slot" or move_clip(db, clip["clip_id"], "approved_slot", ("preview_sent",)):
            send(chat_id, f"পরের রিল স্লটে পোস্ট হবে ({_clock_bn(next_slot_time())} এর দিকে)।",
                 [[{"text": "✖ বাতিল", "callback_data": f"x:{clip['clip_id']}"}]])
    else:
        send(chat_id, f"রিলটি {CLIP_STATE.get(clip.get('status'), 'আর তালিকায় নেই')}।")


# ---------------------------------------------------------------- stopping and changing Reels
CLIP_STATE = {"need_story": "খবর বাছার অপেক্ষায়", "need_caption": "ক্যাপশনের অপেক্ষায়", "need_lang": "ভাষা বাছার অপেক্ষায়", "rendering": "তৈরি হচ্ছে", "preview_sent": "আপনার অনুমোদনের অপেক্ষায়",
              "approved_now": "এখনই পোস্ট হচ্ছে", "approved_slot": "পরের স্লটে যাবে", "posting": "এখনই পোস্ট হচ্ছে",
              "posted": "পোস্ট হয়ে গেছে", "cancelled": "আগেই বাতিল হয়েছে", "failed": "তৈরি বা পোস্ট করা যায়নি"}
CAN_CANCEL = ("need_story", "need_caption", "need_lang", "rendering", "preview_sent", "approved_now", "approved_slot")
SLOT_HOURS = (9, 11, 13, 17, 19, 20, 21, 22)      # Bangladesh time, as in pipeline_cron.yml


def move_clip(db, clip_id: str, to: str, came_from: tuple, **fields) -> bool:
    """Changes a clip's status only if it still has one of the expected ones. The Reel job and
    this bot run at the same time, so a cancelled Reel can never be brought back or posted."""
    return reel_slot._change(db, lambda c: {"status": to, "updated_at": _now(), **fields}
                             if c.get("status") in came_from else None,
                             db.collection(COLLECTION).document(clip_id)) is not None


LANGUAGE_WAIT_MIN = 10     # nobody chose a language by then: the Reel is made in Bangla


def english_ready(db, story_id: str) -> bool:
    return reel_language.has_english(db.collection("daily_buzz").document(story_id).get().to_dict() or {})


def ask_language(db, chat_id, clip_id: str, about: str):
    wait = str(LANGUAGE_WAIT_MIN).translate(BN_NUM)
    send(chat_id, f"{about}\n\nরিল কোন ভাষায় হবে? {wait} মিনিটের মধ্যে না বাছলে বাংলায় হবে।",
         [[{"text": f"{'🇧🇩' if k == 'bn' else '🇬🇧'} {name}", "callback_data": f"l:{clip_id}:{k}"}
           for k, name in reel_language.LANGUAGES.items()],
          [{"text": "✖ বাতিল", "callback_data": f"x:{clip_id}"}]])


def start_unanswered(db):
    """Someone sent media but chose no language: make the Reel in Bangla instead of losing it."""
    for d in db.collection(COLLECTION).where("status", "==", "need_lang").stream():
        clip = d.to_dict() or {}
        if (clip.get("asked_at") or "") > _hours_ago(LANGUAGE_WAIT_MIN / 60):
            continue
        if move_clip(db, clip["clip_id"], "rendering", ("need_lang",), lang="bn"):
            start_render(db, clip["clip_id"])
            tell(clip["chat_id"], "ভাষা বাছা হয়নি, তাই রিলটি বাংলায় তৈরি হচ্ছে।")


def start_render(db, clip_id: str):
    try:
        dispatch({"telegram_clip": clip_id, "dry_run": "true"})
    except Exception as err:
        move_clip(db, clip_id, "failed", ("rendering",), error=str(err)[:400])
        raise


def already_posted(db, story_id: str) -> bool:
    posts = db.collection("social_posts")
    return posts.document(story_id).get().exists or any(True for _ in posts.where("story_id", "==", story_id).stream())


def stop_clip(db, clip: dict) -> bool:
    """Cancels a clip if it has not started uploading, and the Studio request behind it."""
    if not move_clip(db, clip["clip_id"], "cancelled", CAN_CANCEL):
        return False
    if clip.get("request_id"):
        db.collection("studio_requests").document(clip["request_id"]).set(
            {"status": "failed", "error": "cancelled on Telegram", "updated_at": _now()}, merge=True)
    return True


def cancel_clip(db, chat_id, who: str, clip: dict):
    title = clip_title(db, clip)
    if not stop_clip(db, clip):
        now = (db.collection(COLLECTION).document(clip["clip_id"]).get().to_dict() or {}).get("status")
        late = now in ("posting", "posted")
        send(chat_id, "দেরি হয়ে গেছে, রিলটি পোস্ট হচ্ছে বা হয়ে গেছে। দরকার হলে ফেসবুক ও ইনস্টাগ্রাম থেকে মুছে দিন।" if late
             else f"রিলটি {CLIP_STATE.get(now, 'আর তালিকায় নেই')}।")
        return
    if clip.get("story_id") and team.can_publish(who):
        send(chat_id, f"এই রিলটি বাতিল হয়েছে: {title}\nখবরটি পরে সাধারণ রিল হিসেবে যেতে পারে।",
             [[{"text": "✖ এই খবরের কোনো রিলই নয়", "callback_data": f"n:{clip['story_id']}"}]])
    else:
        send(chat_id, "বাতিল করা হয়েছে।")
    if str(clip["chat_id"]) != str(chat_id):
        tell(clip["chat_id"], f"আপনার রিলটি বাতিল করা হয়েছে ({team.name_of(db, chat_id)}): {title}")
    elif who != team.OWNER and clip.get("status") in ("preview_sent", "approved_now", "approved_slot"):
        notify_editor(f"{team.name_of(db, chat_id)} নিজের রিলটি বাতিল করেছেন: {title}")


def clear_rejection(db, story_id: str):
    if story_id in rejected_stories(db):
        db.collection("admin_config").document("telegram").set({"rejected": {story_id: ""}}, merge=True)


def next_slot_time(now: Optional[datetime] = None) -> datetime:
    from datetime import timedelta
    local = (now or datetime.now(timezone.utc)) + timedelta(hours=6)
    day = local.replace(minute=0, second=0, microsecond=0)
    hour = next((h for h in SLOT_HOURS if h > local.hour), None)
    slot = day.replace(hour=hour) if hour else (day + timedelta(days=1)).replace(hour=SLOT_HOURS[0])
    return slot - timedelta(hours=6)


def show_next(db, chat_id, who: str):
    """What is waiting to be posted, when, and buttons to post it now or stop it."""
    may, shown = team.can_publish(who), 0
    rec = reel_slot.get(db)
    if reel_slot.is_open(rec) and not reel_slot.is_expired(rec, datetime.now(timezone.utc)):
        shown += 1
        stop = {"text": "✖ বন্ধ করুন", "callback_data": f"n:{rec['story_id']}"}
        if rec["status"] == "waiting":
            late = datetime.fromisoformat(rec["due_at"]) <= datetime.now(timezone.utc)
            when = "কয়েক মিনিটের মধ্যে" if late else f"{_clock_bn(rec['due_at'])} এর পর"
            send(chat_id, f"⏳ পরের রিল: {rec['title']}\nপোস্ট হবে {when}। ({'ভয়েসসহ' if rec.get('voiced', True) else 'শুধু মিউজিক'})",
                 [[{"text": "✅ এখনই পোস্ট করুন", "callback_data": f"p:{rec['story_id']}"}, stop],
                  [{"text": "📷 ছবি দেব", "callback_data": f"w:{rec['story_id']}"}]] if may else None)
        else:
            send(chat_id, f"🎬 এখন তৈরি হচ্ছে: {rec['title']}\nকয়েক মিনিটের মধ্যে পোস্ট হবে।", [[stop]] if may else None)
    elif rec.get("status") == "posting":
        shown += 1
        send(chat_id, f"📤 এখন পোস্ট হচ্ছে: {rec.get('title', '')}")
    clips = [d.to_dict() or {} for s in ("approved_now", "posting", "approved_slot", "preview_sent", "rendering", "need_lang", "need_caption", "need_story")
             for d in db.collection(COLLECTION).where("status", "==", s).stream()]
    since, first_slot = _hours_ago(12), next_slot_clip(db)
    for clip in [c for c in clips if (c.get("updated_at") or c.get("created_at") or "") > since
                 or c.get("status") == "approved_slot"][:6]:
        shown += 1
        status, cid = clip["status"], clip["clip_id"]
        state = CLIP_STATE[status]
        if status == "approved_slot" and first_slot and cid == first_slot["clip_id"]:
            state = f"পোস্ট হবে {_clock_bn(next_slot_time())} এর দিকে"
        mine = str(clip["chat_id"]) == str(chat_id)
        buttons = [{"text": "✅ এখনই পোস্ট করুন", "callback_data": f"a:{cid}:now"}] if may and status in ("approved_slot", "preview_sent") else []
        if (may or mine) and status in CAN_CANCEL:
            buttons.append({"text": "✖ বাতিল", "callback_data": f"x:{cid}"})
        sender = "" if mine else f" ({team.name_of(db, clip['chat_id'])})"
        send(chat_id, f"🎬 {clip_title(db, clip) or 'খবর বাছা হয়নি'}{sender}\n{state}।", [buttons] if buttons else None)
    if not shown:
        send(chat_id, f"এখন কোনো রিল অপেক্ষায় নেই। পরের রিলের সময়: {_clock_bn(next_slot_time())}।\n"
                      "নিজে বাছতে চাইলে 🎯 রিলের খবর চাপুন।")


def post_held_now(db, chat_id, message_id, story_id: str):
    try:
        tg("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id, reply_markup={"inline_keyboard": []})
    except RuntimeError:
        pass
    if reel_slot.hurry(db, story_id):          # start_due_reel starts it right after this batch
        send(chat_id, "ঠিক আছে, রিল তৈরি শুরু হচ্ছে। কয়েক মিনিটের মধ্যে পোস্ট হবে।")
        return
    rec = reel_slot.get(db)
    if rec.get("story_id") != story_id or rec.get("status") in ("cancelled", "failed"):
        send(chat_id, "এই রিলটি আর অপেক্ষায় নেই।")
    else:
        send(chat_id, "রিলটি আগেই পোস্ট হয়েছে।" if rec["status"] == "posted" else "রিলটি এখনই তৈরি বা পোস্ট হচ্ছে।")


# ---------------------------------------------------------------- news from the team
NEWS_WAIT_MIN = 30         # after tapping "add news", how long the next message counts as news
NEWS_OPEN_EACH = 5         # requests one person may have waiting


def waits_for_news(db, chat_id) -> bool:
    state = db.collection("admin_config").document("telegram").get().to_dict() or {}
    return ((state.get("news_by") or {}).get(str(chat_id)) or "") > _hours_ago(NEWS_WAIT_MIN / 60)


def set_waiting_for_news(db, chat_id, on: bool):
    db.collection("admin_config").document("telegram").set({"news_by": {str(chat_id): _now() if on else ""}}, merge=True)


ADD_NEWS = ("➕ খবর দিন\n\n"
            "সবচেয়ে ভালো উপায়:\n"
            "১. নিচের 📋 বোতাম থেকে প্রম্পটটি কপি করুন।\n"
            "২. ChatGPT, Gemini বা Claude-এ পেস্ট করে বিষয়টি লিখুন।\n"
            "৩. উত্তরের লিংক খুলে মিলিয়ে দেখুন।\n"
            "৪. ছবি বেছে নিয়ে উত্তরটি ক্যাপশনে পেস্ট করে এখানে পাঠান। ছবি না থাকলে শুধু লেখাটি পাঠান।\n\n"
            "তাড়া থাকলে শুধু শিরোনাম বা সংবাদমাধ্যমের লিংক দিলেও হবে।")


def send_news_prompt(db, chat_id):
    import html
    set_waiting_for_news(db, chat_id, True)      # they need time to use it
    tg("sendMessage", chat_id=chat_id, parse_mode="HTML", disable_web_page_preview=True,
       text="👇 লেখাটির ওপর চাপ দিলে কপি হবে। [ ] এর ভেতরে বিষয়টি লিখে দিন।\n\n"
            f"<pre>{html.escape(news_requests.prompt(), quote=False)}</pre>")


def take_news(db, chat_id, message_id, text: str, media: Optional[list] = None, group_id: Optional[str] = None):
    set_waiting_for_news(db, chat_id, False)
    problem = news_requests.problem_with(text)
    waiting = [r for r in news_requests.queued(db) if str(r["chat_id"]) == str(chat_id)]
    if not problem and news_requests.is_repeat(db, text):
        problem = "এই খবরটি আগেই নেওয়া হয়েছে, খোঁজা হচ্ছে।"
    elif not problem and len(waiting) >= NEWS_OPEN_EACH:
        problem = "আপনার আগের খবরগুলো এখনো খোঁজা হচ্ছে। সেগুলো শেষ হলে আবার দিন।"
    if problem:
        send(chat_id, problem)
        return
    rid = news_requests.add(db, chat_id, message_id, text, media, group_id)
    stop = [[{"text": "✖ বাতিল", "callback_data": f"nx:{rid}"}]]
    send(chat_id, ("ছবিসহ পেয়েছি। " if media else "পেয়েছি। ") + "পরের খবর আপডেটে (ঘণ্টায় একবার) পরিচিত সংবাদমাধ্যমে খবরটি খুঁজব, যাচাই করে সাইটে তুলব, "
                  "তারপর এখানে রিলের বোতামসহ জানাব।", stop)
    if str(chat_id) != team.owner_id():
        tell(team.owner_id(), f"➕ {team.name_of(db, chat_id)} একটি খবর দিয়েছেন:\n{text.strip()[:300]}", stop)


def handle_news_tap(db, chat_id, message_id, who: str, parts: list):
    try:
        tg("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id, reply_markup={"inline_keyboard": []})
    except RuntimeError:
        pass
    if parts[0] == "nc":
        set_waiting_for_news(db, chat_id, False)
        send(chat_id, "ঠিক আছে।")
        return
    req = news_requests.get(db, parts[1])
    if not req or (who != team.OWNER and str(req["chat_id"]) != str(chat_id)):
        return
    if news_requests.finish(db, parts[1], "cancelled"):
        send(chat_id, "খবরটি বাতিল করা হয়েছে।")
        if str(req["chat_id"]) != str(chat_id):
            tell(req["chat_id"], f"অ্যাডমিন আপনার দেওয়া খবরটি বাতিল করেছেন: {req['text'][:100]}")
    elif req["status"] == "cancelled":
        send(chat_id, "খবরটি আগেই বাতিল হয়েছে।")
    else:
        send(chat_id, "এই খবরের কাজ আগেই শেষ হয়েছে।")


def deliver_news_results(db) -> int:
    """Tells people what became of the news they sent, with the Reel buttons if it is published."""
    done = 0
    for rid, req in news_requests.untold(db):
        news_requests.mark_told(db, rid)       # first, so a failure here never repeats the message
        done += 1
        chat, status, short = req["chat_id"], req["status"], req["text"].strip()[:100]
        who = team.role(db, chat)
        if not who:
            continue
        if status in ("published", "exists"):
            sid = req["story_id"]
            head = "✅ আপনার দেওয়া খবরটি সাইটে উঠেছে" if status == "published" else "ℹ️ খবরটি আগে থেকেই সাইটে আছে"
            story = db.collection("daily_buzz").document(sid).get().to_dict() or {}
            ready = (story.get("fact_check") or {}).get("status") == "passed" and not already_posted(db, sid)
            buttons = [{"text": "📷 ছবি দিয়ে রিল", "callback_data": f"w:{sid}"}] if ready else []
            if ready and team.can_publish(who):
                buttons.insert(0, {"text": "🎬 রিল বানাও", "callback_data": f"m:{sid}"})
            media = [(m["kind"], m["file_id"]) for m in req.get("media") or []] if ready else []
            ask = "\n\nআপনার ছবি দিয়ে রিল বানাচ্ছি।" if media else "\n\nএটি দিয়ে রিল বানাবেন?" if ready else ""
            tell(chat, f"{head}: {story_title(db, sid) or short}\n{SITE}/story/{sid}/{ask}", [buttons] if buttons and not media else None)
            if media:                          # the photo came with the news: straight to its Reel
                start_clip(db, chat, f"n{rid}", media, req.get("photo_credit") or "", story_id=sid)
            if status == "published":          # the rest of the team hears about it too
                for other in {team.owner_id(), *team.load(db)["people"]} - {str(chat), ""}:
                    theirs = buttons if team.can_publish(team.role(db, other)) else buttons[-1:]
                    if ready and team.can_publish(team.role(db, other)) and len(theirs) == 1:
                        theirs = [{"text": "🎬 রিল বানাও", "callback_data": f"m:{sid}"}, *theirs]
                    tell(other, f"📰 {team.name_of(db, chat)} এর দেওয়া খবর সাইটে উঠেছে: {story_title(db, sid) or short}\n{SITE}/story/{sid}/",
                         [theirs] if theirs else None)
        elif status == "queued":
            tell(chat, f"🔎 এখনো পাইনি: {short}\n{news_requests.WHY.get(req.get('reason'), '')} পরের আপডেটে আবার চেষ্টা করব।",
                 [[{"text": "✖ বাতিল", "callback_data": f"nx:{rid}"}]])
        else:
            tell(chat, f"✖ খবরটি সাইটে তোলা যায়নি: {short}\n{news_requests.WHY.get(req.get('reason'), '')}")
    return done


def next_slot_clip(db) -> Optional[dict]:
    """Oldest clip the editor approved for the next Reel slot."""
    docs = db.collection(COLLECTION).where("status", "==", "approved_slot").stream()
    clips = sorted((d.to_dict() for d in docs), key=lambda c: c.get("updated_at") or "")
    return clips[0] if clips else None


# ---------------------------------------------------------------- Reel candidates
DIGEST_HOURS = (8, 13, 18)        # Bangladesh time; sent at :30
DIGEST_SIZE = 5
CANDIDATE_HOURS = 6               # same freshness window as the automatic Reels
BN_NUM = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")


def _hours_ago(h: float) -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) - timedelta(hours=h)).isoformat()


def reel_candidates(db, n: int = DIGEST_SIZE) -> list:
    """Unposted, fact-checked stories from the last few hours, best Reel prospects first
    (the same score the automatic Reels use, including what past Reels taught us)."""
    from firebase_admin import firestore
    from pipeline.social.post_reel import learned_section_bonus, posted_story_ids, reel_score
    posted = posted_story_ids(db)
    posted |= rejected_stories(db)
    since = _hours_ago(CANDIDATE_HOURS)
    stories = []
    for d in (db.collection("daily_buzz").where(filter=firestore.FieldFilter("published_at", ">=", since))
              .order_by("published_at", direction=firestore.Query.DESCENDING).limit(80).stream()):
        st = d.to_dict()
        sid = st.get("story_id") or d.id
        buzz = st.get("daily_buzz") or {}
        if sid in posted or str(st.get("published_at") or "") < since:
            continue
        if (st.get("fact_check") or {}).get("status") != "passed" or not buzz.get("title_bn"):
            continue
        if len(buzz.get("bullets_bn") or []) < 2 or float(st.get("importance_score") or 0) < 6:
            continue
        st["story_id"] = sid
        stories.append(st)
    learned = learned_section_bonus(db)
    stories.sort(key=lambda st: reel_score(st, learned), reverse=True)
    return stories[:n]


def _age_bn(published_at) -> str:
    try:
        then = datetime.fromisoformat(str(published_at).replace("Z", "+00:00"))
        mins = int((datetime.now(timezone.utc) - then).total_seconds() // 60)
    except (TypeError, ValueError):
        return "সময় অজানা"
    text = f"{mins} মিনিট আগে" if mins < 60 else f"{mins // 60} ঘণ্টা আগে"
    return text.translate(BN_NUM)


def send_digest(db, chat_id, can_publish: bool = True) -> bool:
    stories = reel_candidates(db)
    if not stories:
        return False
    lines, buttons = ["🎯 এখন রিলের জন্য সম্ভাবনাময় খবর:"], []
    for i, st in enumerate(stories, 1):
        n = str(i).translate(BN_NUM)
        buzz = st["daily_buzz"]
        extra = " • কাজের খবর" if buzz.get("share_value") else ""
        lines.append(f"\n{n}. {buzz['title_bn']}{extra} ({_age_bn(st.get('published_at'))})\n{SITE}/story/{st['story_id']}/")
        make = [{"text": f"🎬 {n} রিল বানাও", "callback_data": f"m:{st['story_id']}"}] if can_publish else []
        buttons.append([*make, {"text": f"📷 {n} ছবি/ভিডিও দেব", "callback_data": f"w:{st['story_id']}"}])
    lines.append(("\n🎬 = সাধারণ রিলের প্রিভিউ পাঠাব। " if can_publish else "\n") + "📷 = এরপর যে ছবি/ভিডিও পাঠাবেন তা এই খবরের হবে।")
    send(chat_id, "\n".join(lines), buttons)
    return True


def handle_candidate(db, chat_id, kind: str, story_id: str, lang: str = ""):
    title = story_title(db, story_id)
    if not title:
        send(chat_id, "খবরটি পাওয়া যায়নি।")
        return
    if already_posted(db, story_id):
        send(chat_id, f"এই খবরের রিল আগেই পোস্ট হয়েছে: {title}")
        return
    clear_rejection(db, story_id)              # choosing it now overrides an earlier no
    note = others_note(db, chat_id, story_id)
    if kind == "w":
        set_pending(db, chat_id, story_id)
        rec = reel_slot.extend(db, story_id)
        wait = f"\n{_clock_bn(rec['due_at'])} এর মধ্যে না পাঠালে আগের ছবি দিয়েই রিল পোস্ট হবে।" if rec else ""
        send(chat_id, f"ঠিক আছে। এখন ছবি (১-৪টি) বা ভিডিও পাঠান, লিংক লাগবে না।\nখবর: {title}{wait}{note}",
             [[{"text": "✖ বাতিল, তালিকায় ফিরুন", "callback_data": "c:pending"}]])
        if not photo_asked_at(db, story_id):   # otherwise the list came with the photo request
            story = db.collection("daily_buzz").document(story_id).get().to_dict() or {}
            tell(chat_id, photo_brief.text(db, {**story, "story_id": story_id}))
        return
    if any(c.get("media_type") == "auto" and c.get("status") == "rendering" and str(c["chat_id"]) == str(chat_id)
           and (c.get("created_at") or "") > _hours_ago(0.5) for c in story_clips(db, story_id)):
        send(chat_id, "এই রিলটি আগে থেকেই তৈরি হচ্ছে, কয়েক মিনিট অপেক্ষা করুন।")   # tapped twice
        return
    if lang not in reel_language.LANGUAGES:
        if english_ready(db, story_id):
            send(chat_id, f"রিল কোন ভাষায় হবে?\nখবর: {title}{note}",
                 [[{"text": "🇧🇩 বাংলা", "callback_data": f"m:{story_id}:bn"},
                   {"text": "🇬🇧 English", "callback_data": f"m:{story_id}:en"}]])
            return
        lang = "bn"
    clip_id = "a" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    db.collection(COLLECTION).document(clip_id).set({
        "clip_id": clip_id, "chat_id": chat_id, "media_type": "auto", "story_id": story_id,
        "lang": lang, "credit": "", "status": "rendering", "created_at": _now()})
    reel_slot.cancel(db, story_id)
    start_render(db, clip_id)
    send(chat_id, f"রিল তৈরি হচ্ছে, কয়েক মিনিটের মধ্যে প্রিভিউ পাঠাব।\nখবর: {title}{note}")


def _clock_bn(when) -> str:
    """A time as the editor reads it: Bangladesh time, 12-hour, Bangla digits."""
    from datetime import timedelta
    t = (when if isinstance(when, datetime) else datetime.fromisoformat(when)).astimezone(timezone.utc) + timedelta(hours=6)
    part = ("রাত" if t.hour < 4 else "ভোর" if t.hour < 6 else "সকাল" if t.hour < 12 else "দুপুর" if t.hour < 15
            else "বিকেল" if t.hour < 18 else "সন্ধ্যা" if t.hour < 20 else "রাত")
    return f"{part} {t.hour % 12 or 12}:{t.minute:02d}".translate(BN_NUM)


def rejected_stories(db) -> set:
    """Stories the editor said no to; they are never picked or suggested again."""
    said_no = (db.collection("admin_config").document("telegram").get().to_dict() or {}).get("rejected") or {}
    return {sid for sid, when in said_no.items() if when}


def handle_reject(db, chat_id, message_id, story_id: str):
    db.collection("admin_config").document("telegram").set({"rejected": {story_id: _now()}}, merge=True)
    stopped = reel_slot.cancel(db, story_id)
    rec = reel_slot.get(db)
    late = not stopped and rec.get("story_id") == story_id and rec.get("status") in ("posting", "posted")
    # "No Reel of this story" also stops Reels being made from someone's photos, and forgets
    # who was about to send some.
    for clip in story_clips(db, story_id):
        if clip.get("status") in ("posting", "posted"):
            late = True
        elif stop_clip(db, clip) and str(clip["chat_id"]) != str(chat_id):
            tell(clip["chat_id"], f"এই খবরের রিল হবে না ({team.name_of(db, chat_id)}): {story_title(db, story_id) or ''}")
    state = db.collection("admin_config").document("telegram").get().to_dict() or {}
    for person in (state.get("pending_by") or {}):
        if pending_story(db, person) == story_id:
            set_pending(db, person, None)
    try:
        tg("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id, reply_markup={"inline_keyboard": []})
    except RuntimeError:
        pass
    if late:
        send(chat_id, "দেরি হয়ে গেছে, এই রিলটি পোস্ট হয়ে গেছে বা হচ্ছে।")
    else:
        send(chat_id, "ঠিক আছে, এই খবরের রিল হবে না।", [[{"text": "↩ ভুল হয়েছে, ফিরিয়ে আনুন", "callback_data": f"u:{story_id}"}]])
        if str(chat_id) != team.owner_id():
            notify_editor(f"{team.name_of(db, chat_id)} এই খবরের রিল বন্ধ করেছেন: {story_title(db, story_id) or ''}")


def start_due_reel(db) -> bool:
    """Starts the Reel job for the held story once its waiting time is over. Runs after the
    editor's new messages were handled, so photos sent in time always win."""
    from datetime import timedelta
    from pipeline.social.post_reel import _parse_time, recent_posts
    now = datetime.now(timezone.utc)
    rec = reel_slot.get(db)
    if reel_slot.is_expired(rec, now):
        if reel_slot.expire(db, now):
            notify_editor(f"⚠️ রিল সময়মতো পোস্ট করা যায়নি, বাদ দেওয়া হয়েছে: {rec['title']}")
        return False
    if not reel_slot.is_ready(rec, now):
        return False
    from pipeline import breaking
    if not rec.get("now") and breaking.reel_on_its_way(db, now):
        return False                           # the big story goes first; this one follows after the usual gap
    sid = rec["story_id"]
    if clip_in_progress(db, sid):
        reel_slot.cancel(db, sid)
        return False
    last = recent_posts(db, 1, "facebook_reel")
    last_at = _parse_time(last[0].get("posted_at")) if last else None
    if not rec.get("now") and last_at and now - last_at < timedelta(minutes=reel_slot.GAP_MIN):
        return False                           # another Reel just went out: a little later
    if not reel_slot.claim(db, now):
        return False
    try:
        dispatch({"story_id": sid, "auto": "true", "dry_run": "false", "format": "reel",
                  "voice": "true" if rec.get("voiced", True) else "false"})
    except Exception:
        reel_slot.release(db, sid)             # the next run tries again
        raise
    print(f"Started the held Reel: {rec['title']}")
    return True


def photo_asked_at(db, story_id: str) -> str:
    """When the editor was last asked for photos of this story ('' if never)."""
    asked = (db.collection("admin_config").document("telegram").get().to_dict() or {}).get("photo_asked") or {}
    return asked.get(story_id) or ""


def clip_in_progress(db, story_id: str) -> bool:
    """True if the editor already sent media for this story and it is not cancelled, so the
    automatic Reel must not post the same story a second time."""
    for d in db.collection(COLLECTION).where("story_id", "==", story_id).stream():
        clip = d.to_dict() or {}
        # A Reel that failed while uploading may still have reached Facebook; one that failed
        # earlier never did, so the automatic Reel may use the story.
        if clip.get("status") != "cancelled" and not (clip.get("status") == "failed" and not clip.get("post_failed")):
            return True
    return False


def ask_for_photos(db, story: dict, post_at: Optional[datetime] = None) -> bool:
    """Ask the editor on Telegram for photos of the story the next automatic Reel would use:
    more photos (a different one behind each key point) hold viewers longer. Returns True
    if a request went out (False: no Telegram set up). post_at: when the Reel is due to go
    out with the photo it has; None for a story with no usable photo, which never posts alone."""
    if not telegram_ready():
        return False
    chat = os.environ["TELEGRAM_CHAT_ID"].strip()
    sid = story["story_id"]
    title = story["daily_buzz"]["title_bn"]
    if post_at:
        why = (f"📷 পরের রিলের জন্য এই খবরটি বাছা হয়েছে। এর একটি ছবি আছে, তবে আরও ছবি দিলে রিল ভালো চলে।\n"
               f"{_clock_bn(post_at)} এর মধ্যে ছবি না পাঠালে এই ছবি দিয়েই রিল পোস্ট হবে (আরও কয়েক মিনিট লাগতে পারে)।")
        skip = "🎬 এই ছবি দিয়েই রিল বানাও"
    else:
        why = "📷 এই খবরের রিলের জন্য কোনো ছবি পাওয়া যায়নি। ছবি ছাড়া রিল ভালো চলে না।"
        skip = "🎬 ছবি ছাড়াই রিল বানাও"
    text = (f"{why}\n\nখবর: {title}\n{SITE}/story/{sid}/\n\n{photo_brief.text(db, story)}\n\n"
            "১-৪টি ছবি একসঙ্গে, অথবা একটি ভিডিও (২০ এমবির কম)। আগে নিচের 📷 বোতামে চাপ দিন, তারপর পাঠান।")
    photos = [[{"text": "📷 ছবি দেব", "callback_data": f"w:{sid}"}]]
    decide = [[{"text": skip, "callback_data": f"m:{sid}"}],
              [{"text": "✖ এই খবর নয়", "callback_data": f"n:{sid}"}]]
    send(chat, text, photos + decide)
    for uid, person in team.load(db)["people"].items():
        tell(uid, text, photos + (decide if person.get("publish") else []))
    db.collection("admin_config").document("telegram").set({"photo_asked": {sid: _now()}}, merge=True)
    return True


def maybe_send_digest(db, state_ref, allowed: str):
    from datetime import timedelta
    local = datetime.now(timezone.utc) + timedelta(hours=6)
    if local.hour not in DIGEST_HOURS or local.minute < 30:
        return
    key = local.strftime("%Y-%m-%d-%H")
    if (state_ref.get().to_dict() or {}).get("last_digest") == key:
        return
    sent = send_digest(db, allowed)
    state_ref.set({"last_digest": key}, merge=True)
    print(f"Reel candidate digest {'sent' if sent else 'skipped (no candidates)'} for {key}.")


AWAKE_SECONDS = 8 * 60     # keep listening this long after the editor's last message or tap
RUN_LIMIT = 11 * 60        # one run never listens longer than this (the next run takes over)
LONG_POLL = 25             # seconds Telegram holds each request open while awake


def handle_updates(db, updates: list, allowed: str) -> int:
    """Handles one batch of Telegram updates; returns the next offset (or 0 if empty)."""
    groups: dict = {}
    offset = 0
    for u in updates:
        offset = u["update_id"] + 1
        msg, cb = u.get("message"), u.get("callback_query")
        try:
            if not allowed:
                chat = (msg or (cb or {}).get("message") or {}).get("chat", {})
                if chat.get("id"):
                    send(chat["id"], f"Setup: save {chat['id']} as the GitHub secret TELEGRAM_CHAT_ID, then send the video again.")
                continue
            if msg:
                handle_message(db, msg, allowed, groups)
            elif cb:
                handle_callback(db, cb, allowed)
        except Exception as err:  # noqa: BLE001 - one bad update must not block the rest
            print(f"Update {u['update_id']} failed: {err}")
            try:
                chat_id = (msg or cb["message"])["chat"]["id"]
                if team.role(db, chat_id, allowed):
                    send(chat_id, f"সমস্যা হয়েছে: {str(err)[:300]}")
            except Exception:  # noqa: BLE001
                pass
    for gid, g in groups.items():
        try:
            if g.get("news"):
                take_news(db, g["chat_id"], g["message_id"], g["text"], g["items"], gid)
            elif not (not g["text"] and news_requests.add_media(db, g["chat_id"], gid, g["items"])):
                start_clip(db, g["chat_id"], g["clip_id"], g["items"], g["text"], group_id=gid)
        except Exception as err:  # noqa: BLE001
            print(f"Album {gid} failed: {err}")
            tell(g["chat_id"], f"সমস্যা হয়েছে: {str(err)[:300]}")
    return offset


def write_studio_scenes(db) -> int:
    """The Studio asked for a scene script: write it, with the photos newspapers have of the event."""
    from firebase_admin import firestore as fs
    done = 0
    for d in db.collection("studio_requests").where(filter=fs.FieldFilter("status", "==", "scenes_wanted")).stream():
        req = d.to_dict() or {}
        done += 1
        try:
            from pipeline.social import reel_photos, reel_script
            story = db.collection("daily_buzz").document(req["story_id"]).get().to_dict()
            if not story:
                raise ValueError("story not found")
            story.update(story_id=req["story_id"], _lang="en" if req.get("lang") == "en" and reel_language.has_english(story) else "bn")
            script = reel_script.write(db, story)
            result = {"status": "scenes_ready", "scenes": script["scenes"], "written": script["written"],
                      "reel_photos": reel_photos.addresses(story, script["same_event"])}
        except Exception as err:  # noqa: BLE001 - shown in the Studio
            result = {"status": "scenes_failed", "error": str(err)[:300]}
        d.reference.set({**result, "updated_at": _now()}, merge=True)
    return done


def handle_studio_requests(db, allowed: str) -> int:
    """Publish requests made in the editorial Studio (Reel preview > Publish). Each becomes a
    clip that is rendered and then posted at once ('now') or at the next slot ('slot')."""
    from firebase_admin import firestore as fs
    done = 0
    for d in db.collection("studio_requests").where(filter=fs.FieldFilter("status", "==", "queued")).stream():
        req = d.to_dict() or {}
        title = story_title(db, req.get("story_id") or "")
        if not title:
            d.reference.set({"status": "failed", "error": "story not found", "updated_at": _now()}, merge=True)
            continue
        clip_id = "s" + d.id[:12]
        photos = req.get("photos") or []
        db.collection(COLLECTION).document(clip_id).set({
            "clip_id": clip_id, "chat_id": int(allowed) if allowed.lstrip("-").isdigit() else allowed,
            "media_type": "studio_scenes" if req.get("design") == "scenes" else "studio_photo" if photos else "auto",
            "lang": "en" if req.get("lang") == "en" else "bn", "story_id": req["story_id"],
            "request_id": d.id, "credit": (req.get("credit") or "").strip(), "auto_approve": req.get("mode", "now"),
            "edits": req.get("edits") or {}, "voice": req.get("voice", True), "caption": req.get("caption") or "",
            "platforms": req.get("platforms") or ["facebook", "instagram"],
            "status": "rendering", "created_at": _now()})
        d.reference.set({"status": "rendering", "clip_id": clip_id, "updated_at": _now()}, merge=True)
        reel_slot.cancel(db, req["story_id"])
        start_render(db, clip_id)
        if allowed:
            when = "এখনই" if req.get("mode", "now") == "now" else "পরের স্লটে"
            send(allowed, f"স্টুডিও থেকে রিল {when} পোস্টের অনুরোধ এসেছে ({req.get('photo_count') or len(photos)}টি ছবি)।\nখবর: {title}")
        done += 1
    return done


def poll():
    """Reads the bot and Studio requests. Quiet runs end at once; after any activity the
    run stays awake (long polling) so replies and button taps are answered in seconds."""
    import time
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    db = get_firestore_client()
    state_ref = db.collection("admin_config").document("telegram")
    offset = (state_ref.get().to_dict() or {}).get("offset", 0)
    allowed = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    started = time.time()
    awake_until = 0.0
    total = 0
    while True:
        awake = time.time() < awake_until
        try:
            updates = tg("getUpdates", offset=offset, timeout=LONG_POLL if awake else 0,
                         allowed_updates=["message", "callback_query"])
        except TelegramUnavailable as err:
            # Telegram is down for a moment; messages wait on their side, the next run picks them up.
            print(f"Telegram is not answering right now ({err}); will try again on the next run.")
            break
        if updates:
            offset = handle_updates(db, updates, allowed) or offset
            state_ref.set({"offset": offset, "checked_at": _now()}, merge=True)
            total += len(updates)
            awake_until = time.time() + AWAKE_SECONDS
        try:
            if write_studio_scenes(db) + handle_studio_requests(db, allowed):
                awake_until = time.time() + AWAKE_SECONDS
        except Exception as err:  # noqa: BLE001
            print(f"Studio requests failed: {err}")
        try:
            if deliver_news_results(db):
                awake_until = time.time() + AWAKE_SECONDS
        except Exception as err:  # noqa: BLE001
            print(f"News results failed: {err}")
        try:
            start_unanswered(db)
        except Exception as err:  # noqa: BLE001
            print(f"Starting Reels without a language failed: {err}")
        try:
            show_menus(db)
        except Exception as err:  # noqa: BLE001
            print(f"Showing the buttons failed: {err}")
        try:
            start_due_reel(db)
        except Exception as err:  # noqa: BLE001
            print(f"Starting the held Reel failed: {err}")
        if time.time() >= awake_until or time.time() - started > RUN_LIMIT:
            break
    state_ref.set({"offset": offset, "checked_at": _now()}, merge=True)
    if allowed:
        try:
            maybe_send_digest(db, state_ref, allowed)
        except Exception as err:  # noqa: BLE001
            print(f"Digest failed: {err}")
    print(f"Handled {total} Telegram update(s) in {time.time() - started:.0f}s.")


if __name__ == "__main__":
    poll()
