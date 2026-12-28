"""
The finished Reel on YouTube and TikTok, after Facebook and Instagram.

YouTube: uploaded automatically as a Short (keys made once by youtube_connect.py).
TikTok:  its rules refuse apps made for one's own account, so Buffer, a public service, posts
         it (key saved once by buffer_connect.py). When that fails or is not set up, the bot
         sends the video and a ready caption to the people who may publish, with a "posted" button.

Nothing here may fail the job: the Reel is already out when this runs.
Off switches (repository variables): YT_POSTING=off, TIKTOK_POSTING=off (then by hand),
TIKTOK_HANDOFF=off (no videos in Telegram).
"""
import base64
import html
import json
import os
import re
import time
from datetime import datetime, timezone

import requests

from pipeline.social import reel_language, team

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
NEWS_AND_POLITICS = "25"
SITE_URL = "https://sondesh.web.app"
TIKTOK_LIMIT = 2200
BUFFER_API = "https://api.buffer.com"
BUFFER_UPLOAD = "https://uploads.buffer.com/uploads"


def is_on(name: str) -> bool:
    return (os.getenv(name) or "on").strip().lower() != "off"


# ---------------------------------------------------------------- texts
def with_link(story: dict, caption: str, link: str) -> str:
    """The Facebook caption says the link is in the comments; here it says where it really is."""
    line = f"{reel_language.word(story, 'full')}: {link}"
    old = reel_language.word(story, "link")
    return caption.replace(old, line) if old in caption else f"{caption}\n\n{line}"


def youtube_title(story: dict) -> str:
    """YouTube allows 100 characters and no angle brackets."""
    title = re.sub(r"\s+", " ", re.sub(r"[<>]", "", reel_language.field(story, "title") or "")).strip()
    if len(title) <= 100:
        return title
    return title[:99].rsplit(" ", 1)[0].rstrip(" ,;:।") + "…"


def youtube_description(story: dict, caption: str) -> str:
    from pipeline.social.post_reel import source_line
    own = story.get("own_video")          # a finished video has no page of its own
    text = f"{caption}\n\n{SITE_URL}" if own else with_link(story, caption, f"{SITE_URL}/story/{story['story_id']}/")
    if not own and source_line(story) not in text:
        text += f"\n{source_line(story)}"
    text = re.sub(r"[<>]", "", text)
    return text.encode()[:4900].decode(errors="ignore")   # the limit is 5000 bytes


def tiktok_caption(story: dict, caption: str) -> str:
    if reel_language.word(story, "link") in caption:     # a caption written in the Studio
        caption = with_link(story, caption, "sondesh.web.app")
    return caption[:TIKTOK_LIMIT]


# ---------------------------------------------------------------- youtube
def youtube_ready() -> bool:
    return is_on("YT_POSTING") and all(os.getenv(k) for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN"))


def _reason(resp) -> str:
    """Google's own words for a refusal. Never includes the request, which holds the keys."""
    try:
        error = resp.json().get("error")
    except ValueError:
        return f"HTTP {resp.status_code}"
    return (error.get("message") if isinstance(error, dict) else str(error)) or f"HTTP {resp.status_code}"


def _access_token() -> str:
    r = requests.post(TOKEN_URL, timeout=30, data={
        "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"})
    if r.status_code != 200:
        reason = _reason(r)
        if reason == "invalid_grant":
            reason = "the connection ended; run: python -m pipeline.social.youtube_connect"
        raise RuntimeError(f"YouTube sign-in: {reason}")
    return r.json()["access_token"]


def upload_short(video: str, title: str, description: str, language: str = "bn", privacy: str = "public") -> str:
    """Uploads one video and returns its id. After a broken connection it asks YouTube how much
    arrived and continues from there, so the same video can never be posted twice."""
    token, size = _access_token(), os.path.getsize(video)
    start = requests.post(UPLOAD_URL, timeout=60, params={"uploadType": "resumable", "part": "snippet,status"}, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)}, data=json.dumps({
            "snippet": {"title": title, "description": description, "categoryId": NEWS_AND_POLITICS,
                        "defaultLanguage": language, "defaultAudioLanguage": language},
            # Real news photos and a plain narrator: not "altered content" under YouTube's rule.
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "containsSyntheticMedia": False},
        }).encode())
    if start.status_code != 200:
        raise RuntimeError(f"YouTube: {_reason(start)}")
    address, sent, last = start.headers["Location"], 0, ""
    for attempt in range(4):
        if attempt:
            time.sleep(5 * attempt)
        try:
            if attempt:
                r = requests.put(address, timeout=60, headers={"Content-Range": f"bytes */{size}"})
                if r.status_code == 308:
                    got = re.search(r"-(\d+)$", r.headers.get("Range", ""))
                    sent = int(got.group(1)) + 1 if got else 0
            if not attempt or r.status_code == 308:
                with open(video, "rb") as f:
                    f.seek(sent)
                    r = requests.put(address, data=f, timeout=600, headers={
                        "Content-Type": "video/mp4", "Content-Length": str(size - sent),
                        "Content-Range": f"bytes {sent}-{size - 1}/{size}"})
        except requests.RequestException as err:
            last = type(err).__name__
            continue
        if r.status_code in (200, 201):
            return r.json()["id"]
        last = _reason(r)
        if r.status_code < 500 and r.status_code != 308:
            break
    raise RuntimeError(f"YouTube upload: {last}")


# ---------------------------------------------------------------- tiktok, through Buffer
class Unsure(RuntimeError):
    """The order was sent but no answer came: the video may be on TikTok already."""


def tiktok_ready() -> bool:
    return is_on("TIKTOK_POSTING") and bool(os.getenv("BUFFER_API_KEY"))


def _buffer(query: str, **variables) -> dict:
    r = requests.post(BUFFER_API, timeout=60, json={"query": query, "variables": variables},
                      headers={"Authorization": f"Bearer {os.environ['BUFFER_API_KEY']}"})
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or body.get("errors") or not body.get("data"):
        errors = body.get("errors") or [{}]
        raise RuntimeError(f"Buffer: {errors[0].get('message') or f'HTTP {r.status_code}'}")
    return body["data"]


def tiktok_channel() -> dict:
    """The connected TikTok account: its id, name and Buffer organization."""
    for org in _buffer("query { account { organizations { id } } }")["account"]["organizations"]:
        found = _buffer("query($org: OrganizationId!) { channels(input: {organizationId: $org}) "
                        "{ id name service isDisconnected } }", org=org["id"])["channels"]
        for channel in found:
            if channel["service"] == "tiktok":
                if channel["isDisconnected"]:
                    raise RuntimeError("TikTok is disconnected in Buffer; reconnect it at publish.buffer.com")
                return {**channel, "org": org["id"]}
    raise RuntimeError("no TikTok channel is connected in Buffer")


def _buffer_upload(video: str, org: str) -> str:
    b64 = lambda text: base64.b64encode(text.encode()).decode()
    with open(video, "rb") as f:
        r = requests.post(BUFFER_UPLOAD, data=f, timeout=300, headers={
            "Authorization": f"Bearer {os.environ['BUFFER_API_KEY']}", "Tus-Resumable": "1.0.0",
            "Content-Type": "application/offset+octet-stream", "Upload-Length": str(os.path.getsize(video)),
            "Upload-Metadata": f"filename {b64('reel.mp4')},organizationId {b64(org)}"})
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Buffer upload: {_reason(r)}")
    return r.json()["id"]


def post_tiktok(video: str, caption: str, test: bool = False) -> dict:
    """Posts through Buffer and waits until TikTok has it. Returns {"id", "link", "sent"}.
    test: checks the connection and the upload, and posts nothing."""
    channel = tiktok_channel()
    asset = _buffer_upload(video, channel["org"])
    if test:
        return {"id": None, "link": None, "sent": False}
    try:
        done = _buffer("mutation($input: CreatePostInput!) { createPost(input: $input) { "
                       "... on PostActionSuccess { post { id } } ... on MutationError { message } } }", input={
                           "text": caption, "channelId": channel["id"], "schedulingType": "automatic", "mode": "shareNow",
                           "assets": [{"video": {"id": asset}}], "metadata": {"tiktok": {"isAiGenerated": False}}})["createPost"]
    except requests.RequestException as err:
        raise Unsure(f"Buffer did not answer ({type(err).__name__})") from None
    if not done.get("post"):
        raise RuntimeError(f"Buffer: {done.get('message') or 'refused the post'}")
    post_id = done["post"]["id"]
    for _ in range(24):   # up to 4 minutes
        time.sleep(10)
        try:
            post = _buffer("query($input: PostInput!) { post(input: $input) { status externalLink error { message } } }",
                           input={"id": post_id})["post"]
        except (requests.RequestException, RuntimeError):
            continue      # the order stands; only this look failed
        if post["status"] == "sent":
            return {"id": post_id, "link": post.get("externalLink"), "sent": True}
        if post["status"] == "error":
            raise RuntimeError(f"TikTok: {(post.get('error') or {}).get('message') or 'refused the video'}")
    return {"id": post_id, "link": None, "sent": False}


# ---------------------------------------------------------------- tiktok, by hand
def _publishers(db) -> list:
    people = team.load(db)["people"]
    return [team.owner_id()] + [uid for uid, p in people.items() if p.get("publish")]


def send_for_tiktok(db, doc_id: str, story: dict, video: str, caption: str, test: bool = False,
                    warning: str = "") -> int:
    """The video and its caption to everyone who may publish. Returns how many got it."""
    from pipeline.social import telegram_clips as tgc
    title = reel_language.field(story, "title")
    note = (f"🎵 টিকটকের জন্য: {title}\n\n১. ভিডিওটি সেভ করুন\n২. নিচের ক্যাপশনে চাপ দিয়ে কপি করুন\n"
            "৩. টিকটকে পোস্ট করে এখানে জানান")
    if warning:
        note = f"⚠️ {warning}\n{note}"
    if test:
        note = "🧪 পরীক্ষা, পোস্ট করবেন না।\n" + note
    buttons = None if test else [[{"text": "✅ টিকটকে পোস্ট করেছি", "callback_data": f"tk:{doc_id}"}]]
    messages, file = [], None
    for chat in [team.owner_id()] if test else _publishers(db):
        try:
            if file:   # already on Telegram: no second upload
                sent = tgc.tg("sendVideo", chat_id=chat, video=file, caption=note[:1000],
                              reply_markup={"inline_keyboard": buttons or []})
            else:
                sent = tgc.send_video(chat, video, note, buttons)
                file = sent["video"]["file_id"]
            messages.append({"chat": str(chat), "id": sent["message_id"]})
            tgc.tg("sendMessage", chat_id=chat, text=f"<code>{html.escape(caption, quote=False)}</code>",
                   parse_mode="HTML", disable_web_page_preview=True)
        except Exception as err:  # noqa: BLE001 - someone who blocked the bot must not stop the others
            print(f"TikTok handoff to one person failed: {err}")
    if messages and not test:
        db.collection("social_posts").document(doc_id).set({"tiktok_messages": messages}, merge=True)
    return len(messages)


def tiktok_done(db, chat_id, doc_id: str):
    """Someone tapped "posted": the button goes away for everyone, so nobody posts it again."""
    from pipeline.social import telegram_clips as tgc
    ref = db.collection("social_posts").document(doc_id)
    post = ref.get().to_dict()
    if not post:
        return tgc.send(chat_id, "এই ভিডিওটি আর তালিকায় নেই।")
    if post.get("tiktok_posted_at"):
        return tgc.send(chat_id, f"এটি আগেই টিকটকে পোস্ট করেছেন: {post.get('tiktok_posted_by')}।")
    name = team.name_of(db, chat_id)
    ref.set({"tiktok_posted_at": datetime.now(timezone.utc).isoformat(), "tiktok_posted_by": name}, merge=True)
    for m in post.get("tiktok_messages") or []:
        try:
            tgc.tg("editMessageCaption", chat_id=m["chat"], message_id=m["id"],
                   caption=f"✅ টিকটকে পোস্ট হয়েছে ({name}): {post.get('headline') or ''}"[:1000],
                   reply_markup={"inline_keyboard": []})
        except Exception as err:  # noqa: BLE001
            print(f"TikTok message not updated: {err}")


# ---------------------------------------------------------------- both
def _save(db, doc_id: str, fields: dict, test: bool):
    if not test:
        db.collection("social_posts").document(doc_id).set(fields, merge=True)


def _share_youtube(db, doc_id: str, story: dict, video: str, caption: str, test: bool) -> str:
    try:
        vid = upload_short(video, youtube_title(story), youtube_description(story, caption),
                           reel_language.of(story), "private" if test else "public")
        print(f"Posted on YouTube{' (private test)' if test else ''}: video_id {vid}")
    except Exception as err:  # noqa: BLE001 - reported, then ignored
        print(f"YouTube posting failed: {err}")
        _save(db, doc_id, {"youtube_error": str(err)[:400]}, test)
        return f"\nইউটিউবে যায়নি: {str(err)[:200]}"
    _save(db, doc_id, {"youtube_video_id": vid, "youtube_posted_at": datetime.now(timezone.utc).isoformat()}, test)
    return f"\nইউটিউবেও পোস্ট হয়েছে: https://www.youtube.com/shorts/{vid}"


def _share_tiktok(db, doc_id: str, story: dict, video: str, caption: str, auto: bool, test: bool) -> str:
    from pipeline.social import telegram_clips as tgc
    text, note, warning = tiktok_caption(story, caption), "", ""
    if auto and tiktok_ready():
        try:
            post = post_tiktok(video, text, test)
            if test:
                print("TikTok test: Buffer took the video, nothing was posted")
                return ""
            print(f"TikTok through Buffer: {post}")
            _save(db, doc_id, {"buffer_post_id": post["id"], "tiktok_url": post["link"], "tiktok_posted_by": "Buffer",
                               "tiktok_posted_at": datetime.now(timezone.utc).isoformat()}, test)
            if post["sent"]:
                return f"\nটিকটকেও পোস্ট হয়েছে{': ' + post['link'] if post['link'] else '।'}"
            return "\nটিকটকের ভিডিও Buffer-এ জমা হয়েছে, এখনও প্রকাশ হয়নি। publish.buffer.com এ দেখুন।"
        except Exception as err:  # noqa: BLE001 - people take over
            print(f"TikTok posting failed: {err}")
            _save(db, doc_id, {"tiktok_error": str(err)[:400]}, test)
            note = f"\nটিকটকে নিজে থেকে যায়নি: {str(err)[:200]}"
            warning = ("ভিডিওটি হয়তো টিকটকে চলে গেছে। আগে দেখে নিন।" if isinstance(err, Unsure)
                       else "নিজে থেকে পোস্ট হয়নি, হাতে পোস্ট করতে হবে।")
    if is_on("TIKTOK_HANDOFF") and tgc.telegram_ready():
        print(f"TikTok video sent to {send_for_tiktok(db, doc_id, story, video, text, test, warning)}")
    return note


def share(db, doc_id: str, story: dict, video: str, caption: str, auto: bool = True, test: bool = False) -> str:
    """Sends a posted Reel on to YouTube and TikTok. Returns lines for the editor's message.
    auto=False: footage a person must decide about; the video only goes to the team.
    test: private on YouTube, nothing on TikTok."""
    note = ""
    try:
        if auto and youtube_ready():
            note += _share_youtube(db, doc_id, story, video, caption, test)
    except Exception as err:  # noqa: BLE001
        print(f"YouTube step failed: {err}")
    try:
        note += _share_tiktok(db, doc_id, story, video, caption, auto, test)
    except Exception as err:  # noqa: BLE001
        print(f"TikTok step failed: {err}")
    return note
