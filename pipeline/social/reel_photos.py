"""
The photos of a scene Reel: the team's own first, then each newspaper's main photo.

Only newspapers confirmed to report the same event are asked, the story's first source
included, only for the main photo of their article, and the same picture is never used twice,
even cropped or with a logo strip. In a story about a death a face is shown only when the
newspaper's own words say it is the person who died.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import requests

from pipeline.collectors.photo_url import original_photo
from pipeline.config import DEFAULT_HEADERS
from pipeline.social import reel_language, reel_opening

MAX_PHOTOS = 4
MIN_W, MIN_H = 600, 330
FACE_MIN = 0.09             # a face this tall, as a share of the photo, is clear (as in shot_finder)
LOGO_FLAT = 0.85            # nearly all plain background: a logo card, not a photo
SAME_POINTS = 18            # this many matching details in the same arrangement: one picture


class NoPhoto(RuntimeError):
    """No photo is certain to belong to this story, so an automatic Reel must not go out."""


def _page(page_url: str):
    from bs4 import BeautifulSoup
    r = requests.get(page_url, headers=DEFAULT_HEADERS, timeout=10)
    return BeautifulSoup(r.content, "html.parser") if r.ok else None


def main_photo(page_url: str) -> Optional[str]:
    """The article's own main picture (og:image), without the outlet's strip where possible."""
    try:
        page = _page(page_url)
        tag = page.find("meta", property="og:image") if page else None
        url = ((tag or {}).get("content") or "").strip()
        if url.startswith("http") and not any(x in url.lower() for x in ("logo", "favicon", "placeholder", "/theme/images/")):
            return original_photo(url)
    except requests.RequestException:
        pass
    return None


def photo_words(page_url: str) -> str:
    """What the newspaper writes about its main picture: the picture's description and first caption."""
    try:
        page = _page(page_url)
    except requests.RequestException:
        return ""
    if not page:
        return ""
    alt, caption = page.find("meta", property="og:image:alt"), page.find("figcaption")
    return " | ".join(x for x in ((alt or {}).get("content") or "", caption.get_text(" ", strip=True) if caption else "") if x)[:400]


# ---------------------------------------------------------------- which newspapers belong
def confirm(db, story: dict) -> dict:
    """The Reel's script, after taking every newspaper that reports something else out of
    `story`, together with its photo. The first source is no exception: it supplies the main
    photo, and has been a cricket report under a tax story. Safe to call again."""
    from pipeline.social import reel_script
    if "_script" not in story:
        script = dict(reel_script.write(db, story))
        sources = [s or {} for s in story.get("sources") or []]
        if sources:
            same = [n for n in script["same_event"] if n < len(sources)]
            removed = [s.get("title") for n, s in enumerate(sources) if n not in same]
            if removed:
                print(f"Left out of the Reel, another event: {removed}")
            photo = story.get("image_url") if 0 in same else None
            if not photo:
                found = next(((n, url) for n in same if n for url in [main_photo(sources[n].get("url") or "")] if url), None)
                if found:                      # first in the list, as the photo's credit
                    photo = found[1]
                    same = [found[0], *(n for n in same if n != found[0])]
            story["image_url"], story["sources"] = photo, [sources[n] for n in same]
            script["same_event"] = list(range(len(same)))
        story["_script"] = script
    return story["_script"]


# ---------------------------------------------------------------- faces
def _shows_the_dead(story: dict, img, headline: str, words: str) -> bool:
    """Whether the newspaper's own words say the face in this photo is the person who died.
    Anything unclear, or no answer, is a no: a living person was once shown as dead."""
    import cv2
    from pipeline.processing.llm import generate_json
    b = story.get("daily_buzz") or {}
    prompt = f"""A news video reports a death. The attached photo may be shown while the voice says the person has died. A wrong face would present a living person as dead.

DEATH REPORT (information only): {json.dumps([b.get("title_bn"), b.get("lead_bn") or b.get("summary_bn")], ensure_ascii=False)}
THE PHOTO COMES FROM A NEWSPAPER ARTICLE WITH THIS HEADLINE: {json.dumps(headline, ensure_ascii=False)}
WORDS THE NEWSPAPER WROTE ABOUT THE PHOTO: {json.dumps(words or "none", ensure_ascii=False)}

Do not recognise anyone by their face. Judge only from the words, and from what anyone can see: how many people, and their apparent gender and age.
1. people: how many people are clearly shown.
2. headline_about: "death" if the headline itself reports that this person died; "reaction" if it is about somebody else's condolence, statement, visit, arrest or anything else.
3. fits: true only if one person is clearly shown and nothing visible conflicts with the person who died (gender, age, name in the caption).

Return JSON only: {{"people": 1, "headline_about": "death", "fits": true}}"""
    k = min(1.0, 900 / max(img.shape[:2]))
    _, jpg = cv2.imencode(".jpg", cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA))
    try:
        answer = generate_json(prompt, temperature=0.0, jpeg=jpg.tobytes())
    except Exception as err:  # noqa: BLE001 - no answer means no face
        print(f"Face check unavailable: {err}")
        return False
    return (isinstance(answer, dict) and answer.get("people") == 1 and answer.get("headline_about") == "death"
            and answer.get("fits") is True)


def _face_allowed(story: dict, img, source: dict) -> bool:
    from pipeline.social.shot_finder import find_faces
    h = img.shape[0]
    if not any(f[3] >= FACE_MIN * h for f in find_faces(img)):
        return True                            # nobody to recognise
    if _shows_the_dead(story, img, source.get("title") or "", photo_words(source.get("url") or "")):
        return True
    print(f"Photo left out, the face may not be the person who died: {source.get('title')}")
    return False


def same_picture(a, b) -> bool:
    import cv2
    import numpy as np
    def small(img):
        k = 640 / max(img.shape[:2])
        return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    orb = cv2.ORB_create(800)
    (ka, da), (kb, dbb) = (orb.detectAndCompute(small(i), None) for i in (a, b))
    if da is None or dbb is None:
        return False
    pairs = [m for m in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, dbb, k=2) if len(m) == 2]
    good = [m for m, n in pairs if m.distance < 0.75 * n.distance]
    if len(good) < SAME_POINTS:
        return False
    src = np.float32([ka[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kb[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 6.0)
    return mask is not None and int(mask.sum()) >= SAME_POINTS


def _entry(img, credit: str, focus_by_hand: Optional[float] = None) -> dict:
    from pipeline.social.shot_finder import find_shots
    img = reel_opening._shrink(img)
    try:
        found = find_shots(img)
        usable, focus = found["usable_height"] / img.shape[0], found["focus"]
    except Exception as err:  # noqa: BLE001
        print(f"Photo focus unavailable: {err}")
        usable, focus = 0.91, 0.5
    if focus_by_hand is not None:
        focus = max(0.0, min(1.0, focus_by_hand))
    return {"src": reel_opening._data_url(img), "credit": credit, "usable": round(usable, 4), "focus": round(float(focus), 4)}


def _newspaper_photo(job):
    url, page = job
    url = url or main_photo(page)
    return reel_opening.best_photo(url) if url else None


def addresses(story: dict, same_event: List[int]) -> List[dict]:
    """[{url, credit}] of the newspapers' main photos, for the Studio to show. Nothing is
    downloaded here, so two outlets' copies of one picture may both be listed."""
    from pipeline.social.post_reel import reel_image
    sources = [s or {} for s in story.get("sources") or []][:6]
    first = reel_image(story) if not sources or 0 in same_event else None
    out = [{"url": first, "credit": reel_language.outlet(story, sources[0].get("name") or "") if sources else ""}] if first else []
    others = [s for n, s in enumerate(sources) if n in same_event and s.get("url") and not (n == 0 and first)]
    with ThreadPoolExecutor(6) as pool:
        for url, s in zip(pool.map(lambda s: main_photo(s["url"]), others), others):
            if url and all(url != o["url"] for o in out):
                out.append({"url": url, "credit": reel_language.outlet(story, s.get("name") or "")})
    return out[:MAX_PHOTOS]


def from_studio(story: dict, picks: list, uploads: List[str], upload_credit: str) -> List[dict]:
    """Exactly the photos the editor chose, in their order. picks: {upload: n} or {url, credit}."""
    import base64
    word, out = reel_language.word(story, "photo"), []
    for pick in (picks or [])[:MAX_PHOTOS]:
        focus = pick.get("focus")
        focus = float(focus) if isinstance(focus, (int, float)) else None
        if isinstance(pick.get("upload"), int):
            img, credit = reel_opening._decode(base64.b64decode(uploads[pick["upload"]].split(",", 1)[1])), upload_credit
        else:
            url = str(pick.get("url") or "")
            img, credit = reel_opening.best_photo(url) if url.startswith("https://") else None, pick.get("credit") or ""
        if img is None:
            raise ValueError(f"photo {len(out) + 1} could not be opened")
        out.append(_entry(img, f"{word}: {credit}" if credit else "", focus))
    return out


def collect(story: dict, same_event: List[int], team: Optional[List[bytes]] = None, team_credit: str = "") -> List[dict]:
    """Up to four different photos: {src, credit, usable, focus}. Never raises for a bad photo."""
    from pipeline.social.post_reel import reel_image
    from pipeline.social.shot_finder import flat_share
    word = reel_language.word(story, "photo")
    guard_faces = reel_opening.is_about_a_death(story)
    kept, out = [], []

    def add(img, credit, own, source=None):
        if img is None or len(out) >= MAX_PHOTOS:
            return
        h, w = img.shape[:2]
        if not own and (w < MIN_W or h < MIN_H or flat_share(img) > LOGO_FLAT):
            return
        if any(same_picture(img, k) for k in kept):
            return
        if not own and guard_faces and not _face_allowed(story, img, source or {}):
            return
        kept.append(img)
        out.append(_entry(img, f"{word}: {credit}" if credit else ""))

    for raw in team or []:
        add(reel_opening._decode(raw), team_credit, True)      # 1st photo first: the order they chose
    sources = story.get("sources") or []
    first = reel_image(story) if not sources or 0 in same_event else None
    jobs, names, origins = [], [], []
    if first:
        jobs.append((first, None))
        origins.append((sources[0] or {}) if sources else {})
        names.append(reel_language.outlet(story, (sources[0] or {}).get("name") or "") if sources else "")
    for n, src in enumerate(sources[:6]):
        if n in same_event and (src or {}).get("url") and not (n == 0 and first):
            jobs.append((None, src["url"]))
            origins.append(src)
            names.append(reel_language.outlet(story, src.get("name") or ""))
    if len(out) < MAX_PHOTOS and jobs:
        with ThreadPoolExecutor(6) as pool:
            for img, name, source in zip(pool.map(_newspaper_photo, jobs), names, origins):
                try:
                    add(img, name, False, source)
                except Exception as err:  # noqa: BLE001
                    print(f"Skipping one photo: {err}")
    return out
