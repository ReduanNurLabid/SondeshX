"""
Quick-cut Reel openings: which Reels get one, and what it shows.

The first two seconds cut between close-ups of the story's real photos, then a wide view
sweeps to rest behind the full hook. The drawing is in web/src/services/reelAutoEngine.ts.

Setting REEL_OPENING (a GitHub repository variable):
    classic  the old opening for every Reel (the default)
    test     old and new openings share the Reels evenly, and each Reel records which it had
    quick    the new opening for every Reel that has a photo
"""
import base64
import os
import re
import unicodedata
from typing import List, Optional

import requests

MODES = ("classic", "test", "quick")
CUTS = (0.0, 0.75, 1.5)        # seconds: first shot, second shot, wide view
FULL_HOOK_AT = 2.2             # the whole hook line is on screen from here
FULL_HOOK_MIN = 1.0            # and stays at least this long; a short hook squeezes the cuts
MAX_BEAT_WORDS, MAX_BEAT_CHARS = 3, 24
MAX_PHOTO_BYTES = 20_000_000
MAX_PHOTO_WIDTH = 2400

# Nobody's face is picked out automatically in these stories: the finder cannot tell a
# suspect or a victim from a bystander. Deaths are in post_reel.TRAGEDY_WORDS.
ACCUSATION_WORDS = (
    "গ্রেপ্তার", "গ্রেফতার", "আটক", "মামলা", "অভিযোগ", "অভিযুক্ত", "আসামি", "আসামী", "রিমান্ড", "কারাগার",
    "কারাদণ্ড", "দণ্ডিত", "দণ্ডাদেশ", "সাজাপ্রাপ্ত", "চার্জশিট", "অভিযোগপত্র", "পলাতক", "দুর্নীতি", "দুদক",
    "ঘুষ", "ঘুস", "আত্মসাৎ", "প্রতারণা", "প্রতারক", "জালিয়াতি", "চাঁদাবাজ", "ছিনতাই", "ডাকাত", "পাচার",
    "মাদক", "নির্যাতন", "যৌন", "সন্ত্রাসী", "জঙ্গি",
)
DEATH_WORDS = ("মরদেহ", "প্রাণ হারা", "প্রাণ গেল")          # besides TRAGEDY_WORDS
# Survivors: flames or wreckage may be shown close, a clear face may not.
VICTIM_WORDS = ("আহত", "দগ্ধ", "নিখোঁজ", "অপহরণ", "অপহৃত")


def mode() -> str:
    value = (os.getenv("REEL_OPENING") or "classic").strip().lower()
    return value if value in MODES else "classic"


def _plain(text: str) -> str:
    # Some Bangla letters can be stored in two ways; make both compare equal.
    return unicodedata.normalize("NFC", text or "")


def _mentions(text: str, words) -> bool:
    text = _plain(text)
    return any(_plain(w) in text for w in words)


def story_text(story: dict) -> str:
    b = story.get("daily_buzz") or {}
    return " ".join([b.get("title_bn") or "", b.get("hook_bn") or "", b.get("lead_bn") or b.get("summary_bn") or "",
                     *(b.get("bullets_bn") or [])])


def is_tragedy(story: dict) -> bool:
    from pipeline.social.post_reel import TRAGEDY_WORDS
    return _mentions(story_text(story), TRAGEDY_WORDS + DEATH_WORDS)


def is_about_a_death(story: dict) -> bool:
    """The headline or the hook reports a death: any face shown would look like the dead."""
    from pipeline.social.post_reel import TRAGEDY_WORDS
    b = story.get("daily_buzz") or {}
    text = " ".join(b.get(k) or "" for k in ("title_bn", "hook_bn"))
    return _mentions(text, TRAGEDY_WORDS + DEATH_WORDS)


def is_sensitive(story: dict) -> bool:
    """Deaths, arrests and accusations: no automatic close-ups at all."""
    return is_tragedy(story) or _mentions(story_text(story), ACCUSATION_WORDS)


def has_victims(story: dict) -> bool:
    return _mentions(story_text(story), VICTIM_WORDS)


def usable_beats(beats) -> Optional[List[str]]:
    """Exactly three short beats, or None (the full hook is then shown over the cuts)."""
    if not isinstance(beats, (list, tuple)) or len(beats) != 3:
        return None
    out = [re.sub(r"\s+", " ", b).strip(" ।,;:") if isinstance(b, str) else "" for b in beats]
    ok = all(b and len(b.split()) <= MAX_BEAT_WORDS and len(b) <= MAX_BEAT_CHARS for b in out)
    return out if ok else None


# ---------------------------------------------------------------- photos
def photo_copies(url: str) -> List[str]:
    """The photo's address, then addresses where the same publisher may keep a larger copy."""
    copies = [url]
    if "media.prothomalo.com" in url:
        copies.append(url.split("?")[0] + f"?w={MAX_PHOTO_WIDTH}&auto=format%2Ccompress")
    if "/styles/" in url and "/public/" in url:                 # Drupal sites: TBS, The Daily Star
        copies.append(re.sub(r"/styles/[^/]+/public/", "/", url))
    return copies


def _decode(raw: bytes):
    import cv2
    import numpy as np
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)


def _download(url: str) -> Optional[bytes]:
    try:
        with requests.get(url, timeout=20, stream=True, headers={"User-Agent": "Mozilla/5.0"}) as r:
            if not r.ok or not (r.headers.get("content-type") or "").startswith("image/"):
                return None
            raw = b""
            for chunk in r.iter_content(65536):
                raw += chunk
                if len(raw) > MAX_PHOTO_BYTES:
                    return None
            return raw
    except requests.RequestException:
        return None


def best_photo(url: str):
    """The largest copy that loads, as an image array, or None."""
    best = None
    for copy in photo_copies(url):
        raw = _download(copy)
        img = _decode(raw) if raw else None
        if img is not None and (best is None or img.shape[1] > best.shape[1]):
            best = img
    return best


def _shrink(img):
    import cv2
    k = MAX_PHOTO_WIDTH / img.shape[1]
    return cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img


def _data_url(img) -> str:
    import cv2
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not ok:
        raise ValueError("could not encode the photo")
    return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode()


# ---------------------------------------------------------------- the plan
def plan(story: dict, photos: list, editor_photos: bool = False) -> dict:
    """What the opening shows, for reelAutoEngine.ts. Boxes are shares (0..1) of the photo.
    photos: image arrays. The editor chose their own photos, so those may always be close-ups."""
    from pipeline.social.shot_finder import find_shots, is_fire_story
    fire = is_fire_story((story.get("daily_buzz") or {}).get("title_bn") or "")
    found = [find_shots(img, fire) for img in photos]
    close_ups = editor_photos or not (
        is_sensitive(story) or (has_victims(story) and any(f["face"] for f in found)))
    wide = 2 if len(photos) >= 3 else 0          # the wide view gets its own photo if there is one

    picks = []
    if close_ups and len(photos) == 1:
        picks = [(0, s) for s in found[0]["shots"]]
    elif close_ups:
        picks = [(n, found[n]["shots"][0]) for n in (0, 1) if found[n]["shots"]]
    shots = []
    for n, s in picks:
        h, w = photos[n].shape[:2]
        shots.append({"image": n, "x": s["x"] / w, "y": s["y"] / h, "w": s["w"] / w, "h": s["h"] / h,
                      "frameH": found[n]["frame_height"]})
    return {
        "shots": shots,
        "wide": {"image": wide, "h": found[wide]["usable_height"] / photos[wide].shape[0],
                 # Sensitive stories rest on the middle of the photo, not on anybody's face.
                 "focus": found[wide]["focus"] if close_ups else 0.5, "face": found[wide]["face"]},
        "imageCount": len(photos),
        "beats": usable_beats((story.get("daily_buzz") or {}).get("beats_bn")) or [],
        "cuts": list(CUTS),
        "fullAt": FULL_HOOK_AT,
        "hits": not is_tragedy(story),
    }


def fit_to_hook(opening: dict, hook_end: float) -> dict:
    """Squeezes the cuts when the spoken hook is very short, so the full line is still readable."""
    k = max(0.5, min(1.0, (hook_end - FULL_HOOK_MIN) / FULL_HOOK_AT))
    opening["cuts"] = [round(c * k, 3) for c in CUTS]
    opening["fullAt"] = round(FULL_HOOK_AT * k, 3)
    return opening


def hit_times(opening: Optional[dict]) -> List[float]:
    """When the picture cuts and a soft hit sounds. A sweep with no close-up never cuts."""
    if not opening or not opening.get("hits"):
        return []
    return opening["cuts"][1:1 + len(opening["shots"])]


def choose(db, story_id: str, voiced: bool) -> dict:
    """{"opening": "quick"|"classic", "opening_pair": 1|2} for the next Reel of the test.

    Reels are taken in pairs, one with each opening, and a coin decides which goes first.
    Voiced and music-only Reels are paired separately: their slots take turns through the
    day, so plain alternation could give every voiced Reel the same opening."""
    from pipeline.social.post_reel import recent_posts
    last = next((p for p in recent_posts(db, 20, "facebook_reel")
                 if p.get("opening_pair") and bool(p.get("voiced", True)) == voiced), None)
    if last and last["opening_pair"] == 1:
        return {"opening": "classic" if last["opening"] == "quick" else "quick", "opening_pair": 2}
    coin = sum(ord(c) * (i + 1) for i, c in enumerate(str(story_id))) % 2
    return {"opening": "quick" if coin else "classic", "opening_pair": 1}


def prepare(db, story: dict, voiced: bool, photo_url: Optional[str] = None,
            editor_photos: Optional[List[bytes]] = None) -> dict:
    """{"plan", "photo", "record"} for one Reel. plan is None for the old opening. photo is the
    larger copy (a data URL), used by BOTH openings in the test so only the opening differs.
    Any problem falls back to the old opening: it must never stop a Reel."""
    nothing = {"plan": None, "photo": None, "record": {}}
    setting = mode()
    if setting == "classic" or not (photo_url or editor_photos):
        return nothing
    try:
        if editor_photos:
            images = [_decode(raw) for raw in editor_photos]
            if any(i is None for i in images):
                return nothing
            photo = None
        else:
            img = best_photo(photo_url)
            if img is None:
                return nothing
            images = [_shrink(img)]
            photo = _data_url(images[0])
        opening = plan(story, images, editor_photos=bool(editor_photos))
        record = choose(db, story["story_id"], voiced) if setting == "test" else {"opening": "quick"}
        record["opening_shots"] = len(opening["shots"])      # what the new opening has, or would have had
        record["opening_beats"] = bool(opening["beats"])
        print(f"Opening: {record['opening']} ({len(opening['shots'])} close-ups, "
              f"{'short words' if opening['beats'] else 'full hook'})")
        return {"plan": opening if record["opening"] == "quick" else None, "photo": photo, "record": record}
    except Exception as err:  # noqa: BLE001 - reported, then the old opening is used
        print(f"Quick-cut opening not possible, using the old one: {err}")
        return nothing
