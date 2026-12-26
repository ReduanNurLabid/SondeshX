"""
Finds the close-ups for the quick-cut Reel opening, free and on this machine.

Faces come first (OpenCV's YuNet model, which finds where faces are, not whose they are).
Without a clear face, the most eye-catching area is used: flames, sharp detail, and colours
that differ from their surroundings. A photo with one subject gives a close-up and then a
wider view of the same subject, never an empty wall.

Model: face_detection_yunet_2023mar.onnx from OpenCV Zoo (MIT licence, Shiqi Yu).
"""
import os
from typing import List, Optional

import cv2
import numpy as np

# OpenCV 5 prints a harmless warning for every photo; keep the job's log readable.
cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)

MODEL = os.path.join(os.path.dirname(__file__), "assets", "face_detection_yunet_2023mar.onnx")
LARGE_MIN, MEDIUM_MIN = 940, 565     # usable photo height in pixels
FRAME_W = 1080
MAX_UPSCALE = 3.4                    # beyond this a close-up looks blurry
TIGHTEST = 0.6                       # a close-up keeps at least this share of the height
WORK_W = 240                         # width of the small copy used for scoring
FACE_SURE = 0.8                      # surer than this that it is a face
FIRE_WORDS = ("আগুন", "অগ্নি", "দগ্ধ", "দাবানল")
FIRE_MIN = 0.004                     # share of flame-coloured pixels that means a fire
GRAPHIC_FLAT = 0.45                  # more plain background than this: a logo or illustration
WIDER = 1.4                          # how much wider the second view of one subject is


def usable_rows(img: np.ndarray) -> int:
    """Where the picture ends: above a publisher's logo bar, else a small trim for corner marks.
    A bar is a thin flat strip; a plain background goes on much higher and is not one."""
    h, w = img.shape[:2]
    small = cv2.resize(img, (WORK_W, max(1, round(h * WORK_W / w))), interpolation=cv2.INTER_AREA).astype(int)
    n = len(small)
    colour = np.median(small[-3:].reshape(-1, 3), axis=0)
    flat = (np.abs(small - colour).sum(axis=2) < 40).mean(axis=1) > 0.55
    top = n
    while top > 0 and flat[max(0, top - 3):top].any():
        top -= 1
    if 0.03 * n <= n - top <= 0.17 * n:
        return int((top - 1) * h / n)
    return round(h * 0.91)


def find_faces(img: np.ndarray) -> List[tuple]:
    """(x, y, w, h) of each face, largest first."""
    h, w = img.shape[:2]
    k = min(1.0, 1000 / max(h, w))
    small = cv2.resize(img, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)
    net = cv2.FaceDetectorYN.create(MODEL, "", (small.shape[1], small.shape[0]), FACE_SURE, 0.3, 200)
    _, found = net.detect(small)
    boxes = [tuple(float(v) / k for v in f[:4]) for f in (found if found is not None else [])]
    return sorted(boxes, key=lambda b: -b[2] * b[3])


def fire_map(img: np.ndarray) -> np.ndarray:
    """1 where a pixel has the colour of flames, else 0."""
    b, g, r = (img[:, :, i].astype(np.float32) for i in range(3))
    return ((r > 190) & (r > g * 1.25) & (g > b * 1.15)).astype(np.float32)


def flat_share(img: np.ndarray) -> float:
    """Share of the picture that is plain background. High for logos and illustrations."""
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    low, high = cv2.erode(grey, np.ones((5, 5))), cv2.dilate(grey, np.ones((5, 5)))
    return float((high.astype(int) - low < 8).mean())


def interest_map(img: np.ndarray, fire_story: bool = False) -> np.ndarray:
    """0..1 per pixel of a small copy: how much each spot stands out."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    grey = lab[:, :, 0]
    detail = np.hypot(cv2.Sobel(grey, cv2.CV_32F, 1, 0), cv2.Sobel(grey, cv2.CV_32F, 0, 1)) / 250
    around = cv2.GaussianBlur(lab, (0, 0), img.shape[1] / 6)
    differs = np.linalg.norm(lab - around, axis=2) / 90
    m = 0.55 * np.minimum(1, detail) + 0.45 * np.minimum(1, differs)
    if fire_story:
        m = m + 0.8 * fire_map(img)
    m = cv2.GaussianBlur(m, (0, 0), 2)
    m = np.clip(m - np.percentile(m, 35), 0, None)
    return m / (m.max() or 1)


def _centre_of_interest(img: np.ndarray) -> float:
    """0..1 across the photo: the middle of what stands out."""
    rows = max(1, round(img.shape[0] * WORK_W / img.shape[1]))
    columns = interest_map(cv2.resize(img, (WORK_W, rows), interpolation=cv2.INTER_AREA)).sum(axis=0)
    return float((columns * np.arange(WORK_W)).sum() / (columns.sum() or 1) / WORK_W) if columns.sum() else 0.5


def _box(cx: float, top: float, h: float, aspect: float, W: float, H: float) -> dict:
    h = min(h, H, W / aspect)
    w = h * aspect
    return {"x": min(max(0.0, cx - w / 2), W - w), "y": min(max(0.0, top), H - h), "w": w, "h": h}


def _around_face(face: tuple, h: float, aspect: float, W: float, H: float) -> dict:
    x, y, fw, fh = face
    h = max(h, fh * 1.9)
    return _box(x + fw / 2, y + fh / 2 - 0.4 * h, h, aspect, W, H)


def _wider(box: dict, aspect: float, W: float, H: float, face: Optional[tuple] = None) -> Optional[dict]:
    """A clearly wider view of the same subject, or None if the photo has no room for one."""
    if face:
        out = _around_face(face, box["h"] * WIDER, aspect, W, H)
    else:
        h = box["h"] * WIDER
        out = _box(box["x"] + box["w"] / 2, box["y"] + box["h"] / 2 - h / 2, h, aspect, W, H)
    return out if out["h"] >= box["h"] * 1.18 else None


def _overlap(a: dict, b: dict) -> float:
    w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    return max(0, w) * max(0, h) / min(a["w"] * a["h"], b["w"] * b["h"])


def _side_cut(m: np.ndarray, box: dict, W: float) -> float:
    """How much the left and right edges of a box slice through something (a word, a logo),
    compared with what is inside it. 0 is a clean cut."""
    k = m.shape[1] / W
    x0, x1 = int(box["x"] * k), int((box["x"] + box["w"]) * k)
    y0, y1 = int(box["y"] * k), int((box["y"] + box["h"]) * k)
    inside = float(m[y0:y1, x0:x1].mean()) or 1.0
    left = float(m[y0:y1, x0].mean()) if x0 > 1 else 0.0
    right = float(m[y0:y1, min(x1, m.shape[1] - 1)].mean()) if x1 < m.shape[1] - 1 else 0.0
    return max(left, right) / inside


def _windows(m: np.ndarray, faces: List[tuple], shares: list, aspect: float, W: float, H: float) -> List[tuple]:
    """(score, box) for every candidate: interest inside, minus empty space and minus
    whatever its edges would cut through (words, faces)."""
    rows, cols = m.shape
    k = W / cols
    total = cv2.integral(m)
    whole = float(m.sum()) or 1.0
    out = []
    for share in shares:
        h = min(rows, int(rows * share))
        w = min(cols, int(h * aspect))
        for y in range(0, rows - h + 1, 3):
            for x in range(0, cols - w + 1, 3):
                inside = float(total[y + h, x + w] - total[y, x + w] - total[y + h, x] + total[y, x]) / whole
                cut = 0.0
                if x > 0:
                    cut += float(m[y:y + h, x].mean())
                if x + w < cols:
                    cut += float(m[y:y + h, x + w - 1].mean())
                if y > 0:
                    cut += 0.5 * float(m[y, x:x + w].mean())
                score = inside - 0.55 * (w * h) / (rows * cols) - 0.22 * cut
                x0, y0, x1, y1 = x * k, y * k, (x + w) * k, (y + h) * k
                for fx, fy, fw, fh in faces:
                    seen_w = min(x1, fx + fw) - max(x0, fx)
                    seen_h = min(y1, fy + fh) - max(y0, fy - 0.35 * fh)
                    if seen_w <= 0 or seen_h <= 0:
                        continue
                    whole_face = seen_w >= fw * 0.98 and seen_h >= fh * 1.3
                    score += 0.05 if whole_face else -0.12
                out.append((score, {"x": x0, "y": y0, "w": w * k, "h": h * k}))
    return sorted(out, key=lambda s: -s[0])


def is_fire_story(text: str) -> bool:
    return any(w in (text or "") for w in FIRE_WORDS)


def find_shots(img: np.ndarray, fire_story: bool = False) -> dict:
    """{"size", "frame_height", "usable_height", "shots", "focus", "face"}; boxes are in photo pixels,
    focus (0..1 across) is where the wide view should come to rest, face: a clear face was found. A small
    photo gets no close-ups, and a subject that fills the photo gets one. fire_story: the text
    is about a fire, so flame colours are flames and not bricks or a red carpet."""
    H, W = float(usable_rows(img)), float(img.shape[1])
    size = "large" if H >= LARGE_MIN else "medium" if H >= MEDIUM_MIN else "small"
    frame_h = 1920 if size == "large" else 1280
    result = {"size": size, "frame_height": frame_h, "usable_height": int(H), "shots": [], "focus": 0.5, "face": False}
    img = img[:int(H)]
    if size == "small":
        faces = [f for f in find_faces(img) if f[3] >= 0.09 * H]
        result["face"] = bool(faces)
        result["focus"] = (faces[0][0] + faces[0][2] / 2) / W if faces else _centre_of_interest(img)
        return result
    aspect = FRAME_W / frame_h
    share = min(1.0, max(TIGHTEST, frame_h / MAX_UPSCALE / H))
    faces = find_faces(img)
    big = [f for f in faces if f[3] >= 0.09 * H]

    if big:
        # The largest face, then a wider view of the same person. Never a cut to somebody
        # else's face: that could put a bystander under a headline that is not about them.
        first = _around_face(big[0], share * H, aspect, W, H)
        second = _wider(first, aspect, W, H, big[0])
        result["focus"] = (big[0][0] + big[0][2] / 2) / W
        result["face"] = True
    else:                                    # no clear face: what stands out
        rows = max(1, round(H * WORK_W / W))
        small = cv2.resize(img, (WORK_W, rows), interpolation=cv2.INTER_AREA)
        m, fire = interest_map(small, fire_story), fire_map(small)
        shares = sorted({share, min(1.0, share * 1.25), 1.0})
        ranked = _windows(m, faces, shares, aspect, W, H)
        top, first = ranked[0]
        if fire_story and fire.mean() > FIRE_MIN:           # a real fire: open on the flames
            ys, xs = np.nonzero(fire)
            h = share * H
            first = _box(float(np.median(xs)) * W / WORK_W, float(np.median(ys)) * W / WORK_W - 0.3 * h, h, aspect, W, H)
        result["focus"] = (first["x"] + first["w"] / 2) / W
        result["flat"], result["side_cut"] = round(flat_share(small), 2), round(_side_cut(m, first, W), 2)
        if result["flat"] > GRAPHIC_FLAT and result["side_cut"] > 0.5:
            result["focus"] = _centre_of_interest(img)
            return result                    # a logo or word that any close-up would slice
        second = next((b for s, b in ranked if _overlap(first, b) < 0.25 and s > 0 and s >= 0.5 * top), None)
        second = second or _wider(first, aspect, W, H)
    # Scaling back up from the small copy can overshoot the edge by a few pixels.
    result["shots"] = [_box(b["x"] + b["w"] / 2, b["y"], b["h"], b["w"] / b["h"], W, H)
                       for b in (first, second) if b]
    return result
