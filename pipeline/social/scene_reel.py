"""
Makes a scene Reel: script, photos, voice, picture, sound (web/src/services/reelSceneEngine.ts
draws it). The voice sets the timing, so words, cards and cuts always belong together.
"""
import asyncio
import base64
import os
import re
import subprocess
from typing import List, Optional

from pipeline.social import post_reel, reel_language, reel_photos, reel_script

FPS = 25
FIRST_VOICE = 0.12
GAP = 0.32                  # a breath between two scenes
TAIL = 0.8
CUT_LEAD = 0.06             # the picture changes just before the voice goes on
WORKERS = 3


# ---------------------------------------------------------------- voice
def _words(text: str) -> List[str]:
    return text.split()


def _estimated_words(text: str, length: float, silences: list) -> list:
    """[start, word] from how long each word takes to say, skipping the voice's pauses."""
    words = _words(text)
    sizes = [post_reel._spoken_size(w) or 0.5 for w in words]
    pauses = [(max(0.0, s), min(length, e)) for s, e in silences if e > 0 and s < length]
    talk = max(0.1, length - sum(e - s for s, e in pauses))
    out, said = [], 0.0
    for w, size in zip(words, sizes):
        at = said / sum(sizes) * talk
        for s, e in pauses:
            if at >= s - 1e-6:
                at += e - s
        out.append([round(min(at, length), 3), w])
        said += size
    return out


def _gemini_lines(texts: list, workdir: str, english: bool, voice: str = "Orus") -> Optional[list]:
    """[{path, length, words, exact}] cut at real pauses, or None."""
    raw, cuts = os.path.join(workdir, "voice_raw.wav"), []

    def cuttable(path: str) -> bool:
        cuts[:] = [post_reel._boundaries(texts, post_reel.media_duration(path), post_reel._silences(path))]
        return cuts[0] is not None

    model = post_reel._gemini_speech(texts, raw, english, cuttable, voice)
    if not model:
        return None
    edges, out = [0.0, *cuts[0], post_reel.media_duration(raw)], []
    paths = [os.path.join(workdir, f"line{n}.wav") for n in range(len(texts))]

    def cut(tempo: float):
        for n, path in enumerate(paths):
            post_reel._voice_piece(path, raw, edges[n], edges[n + 1], tempo)

    cut(1.0)
    pace = sum(len(t) for t in texts) / sum(post_reel.media_duration(p) for p in paths)      # without the pauses between lines
    slowest, fastest = post_reel.TTS_PACE
    tempo = min(max(slowest, min(fastest, pace)) / pace, post_reel.TEMPO[1])
    tempo = max(tempo, post_reel.TEMPO[0])
    changed = abs(tempo - 1) > 0.02
    if changed:
        cut(tempo)
    print(f"Voice {voice}: read at {pace:.1f} letters a second" + (f", set to {pace * tempo:.1f}" if changed else ""))
    for path, text in zip(paths, texts):
        seconds = post_reel.media_duration(path)
        out.append({"path": path, "length": seconds, "exact": False, "model": model,
                    "words": _estimated_words(text, seconds, post_reel._silences(path))})
    return out


def voice_lines(texts: list, workdir: str, lang: str, use_voice: bool = True, voice: str = "Orus") -> tuple:
    """(lines, which voice). Without a Gemini voice the Reel is text with music, timed for
    reading: a robotic backup voice cost viewers' trust."""
    lines = _gemini_lines(texts, workdir, lang == "en", voice) if use_voice else None
    if lines:
        return lines, "gemini"
    print("Scene Reel without a voice: " + ("no clean recording" if use_voice else "music only was chosen"))
    lengths = [max(2.4, len(t) / 14) for t in texts]
    return [{"path": None, "length": s, "exact": False, "words": _estimated_words(t, s, [])}
            for t, s in zip(texts, lengths)], "none"


# ---------------------------------------------------------------- timing
def captions(words: list, exact: bool) -> list:
    """Two to four words at a time, breaking where the sentence does: [{at, words, exact}]."""
    parts, now = [], []
    for w in words:
        now.append(w)
        if re.search(r"[।!?,;]$|[^.\s]{3,}\.$", w[1]) and len(now) > 1:
            parts.append(now)
            now = []
    if now:
        parts.append(now)
    out = []
    for part in parts:                     # 5 words become 3 + 2, never 4 + 1
        groups = -(-len(part) // 4)
        edges = [round(len(part) * g / groups) for g in range(groups + 1)]
        out += [part[a:b] for a, b in zip(edges, edges[1:])]
    return [{"at": g[0][0], "words": g, "exact": exact} for g in out]


def _said_at(item: str, words: list) -> Optional[float]:
    """When the voice reaches a list item, by its first word that is spoken."""
    for w in _words(item):
        key = reel_script._norm(w)
        for at, spoken in words:
            if len(key) > 2 and reel_script._norm(spoken).startswith(key[:max(3, len(key) - 2)]):
                return at
    return None


def _plain_card(scene: dict) -> bool:
    """No photo next to a named speaker (it may show somebody else) or a count of victims
    (whoever is in the photo would look responsible, or like one of them)."""
    return scene["kind"] == "statement" or (
        scene["kind"] == "number" and bool(reel_script.HARM.search(f"{scene.get('label')} {scene.get('say')}")))


def timeline(scenes: list, lines: list, photos: int) -> tuple:
    """(scenes with start, end, photo and captions; [(voice file, start)]; total seconds)."""
    clock, out, voices = FIRST_VOICE, [], []
    turn = 0
    for n, (scene, line) in enumerate(zip(scenes, lines)):
        start = 0.0 if n == 0 else round(clock - CUT_LEAD, 3)
        shift = lambda t: round(clock + t, 3)
        words = [[shift(t), w] for t, w in line["words"]]
        s = {k: v for k, v in scene.items() if k not in ("say", "photo")}
        if scene["kind"] == "hook":
            s["hook"] = scene["say"]
        s.update(start=start, image=-1, captions=captions(words, line["exact"]) if scene["kind"] == "photo" else [])
        if _plain_card(scene):
            pass
        elif photos and scene["kind"] not in ("hook", "end", "advice"):
            turn += 1
            s["image"] = turn % photos
        elif photos:
            s["image"] = turn % photos
        if s["image"] >= 0 and isinstance(scene.get("photo"), int):      # the editor's choice for this scene
            s["image"] = min(scene["photo"], photos - 1)
        if scene["kind"] == "list":
            times, last = [], clock - 0.25
            for i, item in enumerate(scene["items"]):
                even = clock + 0.3 + (line["length"] - 0.8) * i / len(scene["items"])
                at = _said_at(item, words)
                last = max(last + 0.25, at if at is not None else even)
                times.append(round(min(last, clock + line["length"]), 3))
            s["times"] = times
        if line["path"]:
            voices.append((line["path"], clock))
        clock += line["length"] + GAP
        out.append(s)
    total = round(clock - GAP + TAIL, 2)
    for n, s in enumerate(out):
        s["end"] = out[n + 1]["start"] if n + 1 < len(out) else total
    return out, voices, total


# ---------------------------------------------------------------- picture
async def _draw(request: dict, base_url: str, folder: str, frames: int):
    from playwright.async_api import async_playwright
    edges = [frames * k // WORKERS for k in range(WORKERS + 1)]

    async def part(browser, a, b):
        context = await browser.new_context(viewport={"width": 1080, "height": 1920})   # its own process
        page = await context.new_page()
        await page.goto(f"{base_url}/__reel", wait_until="networkidle")
        await page.wait_for_function("window.reelHostReady === true", timeout=30000)
        await page.evaluate("req => window.prepareSceneReel(req)", request)
        for f in range(a, b, 20):
            pictures = await page.evaluate("([a, b, fps]) => window.sceneReelFrames(a, b, fps)", [f, min(b, f + 20), FPS])
            for n, data in enumerate(pictures):
                with open(os.path.join(folder, f"{f + n:05d}.jpg"), "wb") as out:
                    out.write(base64.b64decode(data))
        await context.close()

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        await asyncio.gather(*[part(browser, a, b) for a, b in zip(edges, edges[1:])])
        await browser.close()


def render(db, story: dict, base_url: str, workdir: str, out_path: str,
           team: Optional[List[bytes]] = None, team_credit: str = "", studio: Optional[dict] = None,
           use_voice: bool = True, need_photo: bool = False) -> tuple:
    """Returns (seconds, what to record about this Reel). studio: a Studio request, whose
    scenes and photos are used exactly as the editor left them. need_photo: raise NoPhoto
    instead of making a Reel without one."""
    lang = reel_language.of(story)
    if studio:
        written = reel_script.from_studio(studio.get("scenes"))
        photos = reel_photos.from_studio(story, studio.get("reel_photos"), studio.get("photos") or [], studio.get("credit") or "")
    else:
        script = reel_photos.confirm(db, story)
        written = script["scenes"]
        photos = reel_photos.collect(story, script["same_event"], team, team_credit)
    if need_photo and not photos:
        raise reel_photos.NoPhoto("no photo is certain to belong to this story")
    speaker = post_reel.next_voice(db)
    lines, voice = voice_lines([s["say"] for s in written], workdir, lang,
                               studio.get("voice", True) if studio else use_voice, speaker)
    scenes, voices, total = timeline(written, lines, len(photos))
    print(f"Scene Reel: {' > '.join(s['kind'] for s in scenes)}; {len(photos)} photos; voice: {voice}; {total:.1f}s")

    folder = os.path.join(workdir, "frames")
    os.makedirs(folder, exist_ok=True)
    frames = int(total * FPS)
    asyncio.run(_draw({"language": lang, "photos": photos, "scenes": scenes, "duration": total}, base_url, folder, frames))
    if len(os.listdir(folder)) != frames:
        raise RuntimeError(f"only {len(os.listdir(folder))} of {frames} frames were drawn")

    track, _credit, start = post_reel.music_track(story)
    bed, audio = os.path.join(workdir, "bed.wav"), os.path.join(workdir, "soundtrack.wav")
    post_reel._music_bed(bed, track, total, 0.35 if voices else 0.7, start)
    post_reel._mix(voices, [], bed, total, audio)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", os.path.join(folder, "%05d.jpg"),
                    "-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-t", f"{total}", "-r", "30",
                    "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709,format=yuv420p",   # what phones expect
                    "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                    "-c:v", "libx264",
                    "-preset", "fast", "-profile:v", "high", "-crf", "20", "-c:a", "aac",
                    "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", out_path], check=True)
    story["_voice_used"] = voice != "none"
    return total, {"design": "scenes", "reel_photos": len(photos), "reel_voice": voice, "voice_model": lines[0].get("model"),
                   **({"tts_voice": speaker} if voice != "none" else {}), "scene_kinds": [s["kind"] for s in scenes]}
