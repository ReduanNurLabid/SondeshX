// Scene Reels (1080x1920): a story told in short scenes, made by pipeline/social/scene_reel.py.
// The kind of scene follows from the news (photo, number, statement, list, place, advice), and
// the way photos move follows from how many there are: one photo changes shape and place, two
// push each other out, three land like prints and are swiped, four or more open from a wall.
//
// Everything is drawn on a 400 x 711 grid and scaled up. Text stays out of the bottom 400px
// and, in the lower part, the right 150px, where Facebook and TikTok put their buttons.
//
// No borders: Facebook limits videos that look framed. A photo always reaches all four edges,
// and shading is strongest behind the words and fades again towards the bottom edge, so no
// solid strip appears there. Only cards without a photo have a plain background.

export interface SceneCaption {
  at: number;
  words: [number, string][];
  exact: boolean; // the voice told us when each word is spoken; otherwise times are estimates
}

export interface ReelScene {
  kind: 'hook' | 'photo' | 'number' | 'statement' | 'list' | 'place' | 'advice' | 'end';
  start: number;
  end: number;
  image: number; // index into photos, -1 for none
  captions: SceneCaption[];
  hook?: string;
  number?: string;
  label?: string;
  dots?: number;
  text?: string;
  who?: string;
  quoted?: boolean;
  title?: string;
  items?: string[];
  times?: number[];
  place?: string;
  area?: string;
  plate?: string;
}

export interface ScenePhoto {
  image: HTMLImageElement;
  credit: string;
  usable: number; // share of the height above a publisher's strip
  focus: number; // 0..1 across the photo: where the eye should rest
}

export interface SceneReel {
  language: 'bn' | 'en';
  photos: ScenePhoto[];
  scenes: ReelScene[];
  duration: number;
  logo: HTMLImageElement | null;
}

const W = 400;
const H = 712;
const SCALE = 2.7;
const LEFT = 20;
const FULL_W = 360;
const LOW_W = 322; // beside the buttons
const LOW_END = 556;
const HEAD = '"Anek Bangla", "Hind Siliguri", sans-serif';
const BODY = '"Hind Siliguri", sans-serif';
const MAROON = '#6b0f24';
const YELLOW = '#ffb31f';
const INK = '#25060d';
const WHITE = '#ffffff';

type Ctx = CanvasRenderingContext2D;
const clamp = (x: number) => Math.max(0, Math.min(1, x));
const ease = (x: number) => 1 - Math.pow(1 - clamp(x), 4);
/** 0..1 progress of a move that begins at `at` and takes `d` seconds. */
const move = (t: number, at: number, d = 0.45) => ease((t - at) / d);

// ---------------------------------------------------------------- text
function wrap(c: Ctx, text: string, width: number): string[] {
  const lines: string[] = [];
  let line = '';
  for (const word of text.split(/\s+/).filter(Boolean)) {
    const next = line ? `${line} ${word}` : word;
    if (line && c.measureText(next).width > width) {
      lines.push(line);
      line = word;
    } else line = next;
  }
  if (line) lines.push(line);
  return lines;
}

/** The largest size at which the text fits in the given lines; never drops a word. */
function fit(c: Ctx, text: string, width: number, max: number, min: number, maxLines: number, weight = 800) {
  for (let size = max; ; size -= 1) {
    c.font = `${weight} ${size}px ${HEAD}`;
    const lines = wrap(c, text, width);
    const wide = Math.max(...lines.map((l) => c.measureText(l).width), 0) > width;
    if ((lines.length <= maxLines && !wide) || (size <= min && !wide) || size <= 12) return { size, lines };
  }
}

function write(c: Ctx, text: string, x: number, y: number, size: number, color = WHITE, weight = 800) {
  c.font = `${weight} ${size}px ${HEAD}`;
  c.fillStyle = color;
  c.textBaseline = 'alphabetic';
  c.fillText(text, x, y);
}

function block(c: Ctx, text: string, x: number, y: number, width: number, max: number, min: number, lines: number, color = WHITE, weight = 800) {
  const f = fit(c, text, width, max, min, lines, weight);
  f.lines.forEach((l, i) => write(c, l, x, y + f.size + i * f.size * 1.22, f.size, color, weight));
  return y + f.lines.length * f.size * 1.22;
}

function clip(c: Ctx, x: number, y: number, w: number, h: number, draw: () => void) {
  c.save();
  c.beginPath();
  c.rect(x, y, w, h);
  c.clip();
  draw();
  c.restore();
}

function plate(c: Ctx, text: string, x: number, y: number, size: number, bg: string, color: string, k = 1) {
  c.font = `800 ${size}px ${HEAD}`;
  const w = c.measureText(text).width + 20;
  clip(c, x, y, w * k, size * 1.34, () => {
    c.fillStyle = bg;
    c.fillRect(x, y, w, size * 1.34);
    write(c, text, x + 10, y + size * 0.99, size, color);
  });
}

// ---------------------------------------------------------------- pictures
/** Fills the box with the photo. pan: 0..1 across the spare part of the photo. */
function cover(c: Ctx, p: ScenePhoto, x: number, y: number, w: number, h: number, pan: number, tilt = 0.6) {
  const iw = p.image.naturalWidth || p.image.width;
  const ih = (p.image.naturalHeight || p.image.height) * p.usable;
  const s = Math.max(w / iw, h / ih);
  const sw = w / s;
  const sh = h / s;
  c.drawImage(p.image, (iw - sw) * clamp(pan), (ih - sh) * clamp(tilt), sw, sh, x, y, w, h);
}

/** The pan at which the photo's point of interest sits in the middle of the box. */
function panTo(p: ScenePhoto, w: number, h: number) {
  const iw = p.image.naturalWidth || p.image.width;
  const ih = (p.image.naturalHeight || p.image.height) * p.usable;
  const sw = w / Math.max(w / iw, h / ih);
  return iw - sw < 1 ? 0.5 : clamp((p.focus * iw - sw / 2) / (iw - sw));
}

function shade(c: Ctx) {
  const g = c.createLinearGradient(0, 0, 0, H);
  g.addColorStop(0, '#25060d90');
  g.addColorStop(0.16, '#25060d00');
  g.addColorStop(0.44, '#25060d00');
  g.addColorStop(0.62, '#25060d9c');
  g.addColorStop(0.78, '#25060d9c');
  g.addColorStop(1, '#25060d30');
  c.fillStyle = g;
  c.fillRect(0, 0, W, H);
}

/** A photo from edge to edge, dark enough to read a card's text on. */
function backdrop(c: Ctx, draw: () => void) {
  draw();
  c.fillStyle = '#5a0b1dd9';
  c.fillRect(0, 0, W, H);
}

const pine = (c: Ctx) => {
  c.fillStyle = MAROON;
  c.fillRect(0, 0, W, H);
};

/** How often this photo was the picture of an earlier scene, so each visit shows another part. */
const visits = (r: SceneReel, k: number) =>
  r.scenes.slice(0, k).filter((s) => s.image === r.scenes[k].image && s.kind !== 'hook').length;

function drift(r: SceneReel, k: number, t: number, w: number, h: number) {
  const s = r.scenes[k];
  const p = r.photos[s.image];
  const rest = panTo(p, w, h);
  const go = clamp((t - s.start) / Math.max(0.1, s.end - s.start));
  const side = visits(r, k) % 2 === 0 ? 1 : -1;
  const from = rest + (rest > 0.5 ? -0.42 : 0.42) * side;
  return { pan: from + (rest - from) * go, tilt: 0.45 + 0.2 * go * side };
}

/** The scene's photo, from edge to edge. zoom > 1 shows a closer part of it. */
function picture(c: Ctx, r: SceneReel, k: number, t: number, zoom = 1) {
  const p = r.photos[r.scenes[k].image];
  if (!p) return pine(c);
  const d = drift(r, k, t, W, H);
  c.save();
  c.translate((W * (1 - zoom)) / 2, H * (1 - zoom) * 0.35);
  c.scale(zoom, zoom);
  cover(c, p, 0, 0, W, H, d.pan, d.tilt);
  c.restore();
}

function print(c: Ctx, p: ScenePhoto, k: number, x: number, y: number, turn: number) {
  if (k <= 0) return;
  const w = 300;
  const h = 200;
  c.save();
  c.translate(x, y - (1 - k) * 640);
  c.rotate(turn * (0.3 + 0.7 * k));
  c.shadowColor = '#0009';
  c.shadowBlur = 30 * SCALE;
  c.fillStyle = WHITE;
  c.fillRect(-w / 2 - 7, -h / 2 - 7, w + 14, h + 14);
  c.shadowBlur = 0;
  c.shadowColor = 'transparent';
  cover(c, p, -w / 2, -h / 2, w, h, panTo(p, w, h));
  c.restore();
}

const cell = (i: number) => ({ x: i % 2 ? W / 2 : 0, y: i > 1 ? H / 2 : 0, w: W / 2, h: H / 2 });

function wall(c: Ctx, r: SceneReel) {
  r.photos.slice(0, 4).forEach((p, i) => {
    const b = cell(i);
    cover(c, p, b.x, b.y, b.w, b.h, panTo(p, b.w, b.h));
  });
}

// ---------------------------------------------------------------- scenes
function drawHook(c: Ctx, r: SceneReel, s: ReelScene, t: number) {
  const n = r.photos.length;
  pine(c);
  if (n === 1) {
    const p = r.photos[0];
    for (let i = 0; i < 5; i++) {
      const k = move(t, i * 0.08 - 0.12);
      c.save();
      c.translate((1 - k) * (i % 2 ? W : -W), 0);
      clip(c, 0, (i * H) / 5, W, H / 5 + 1, () => cover(c, p, 0, 0, W, H, panTo(p, W, H) + 0.03 * t));
      c.restore();
    }
  } else if (n === 2) {
    const k = move(t, -0.1, 0.5);
    const m = H / 2;
    r.photos.forEach((p, i) =>
      clip(c, 0, i * m, W, m, () => cover(c, p, (i ? 1 : -1) * (1 - k) * W, i * m, W, m, panTo(p, W, m) + (i ? -0.04 : 0.04) * t)),
    );
  } else if (n === 3) {
    const d = t * 3;
    const back = r.photos[0];
    backdrop(c, () => cover(c, back, 0, 0, W, H, panTo(back, W, H) + 0.03 * t));
    print(c, r.photos[0], move(t, -0.35, 0.4), 160, 168 + d, -0.07);
    print(c, r.photos[1], move(t, 0.3, 0.4), 242, 306 + d * 0.6, 0.06);
    print(c, r.photos[2], move(t, 0.7, 0.4), 172, 446 + d * 0.3, -0.04);
  } else if (n >= 4) {
    const cut = Math.floor(t / 0.42);
    if (cut < 4) cover(c, r.photos[cut], 0, 0, W, H, panTo(r.photos[cut], W, H));
    else wall(c, r);
  }
  if (n && n !== 3) shade(c);
  const f = fit(c, s.hook || '', LOW_W - 20, 42, 27, 4);
  const step = f.size * 1.42;
  const top = Math.min(n ? 408 : 260, LOW_END - f.lines.length * step);
  f.lines.forEach((line, i) => {
    const last = i === f.lines.length - 1 && f.lines.length > 1;
    plate(c, line, LEFT, top + i * step, f.size, last ? YELLOW : WHITE, INK, move(t, i * 0.16 - 0.12, 0.28));
  });
}

function drawPhoto(c: Ctx, r: SceneReel, k: number, t: number) {
  if (r.scenes[k].image < 0) return pine(c);
  const near = shotCuts(r.scenes[k]).filter((at) => at <= t).length % 2 === 1;
  picture(c, r, k, t, (closer(r, k) ? 1.3 : 1) * (near ? PUNCH : 1));
  shade(c);
}

const PUNCH = 1.22;
const SHOT = 2.4; // seconds a picture stays before the next cut
const REST = 1.3; // and the least that must be left of the scene after it

/** Cuts inside a long scene, each at the start of a new caption. They step closer to the same
 * middle and back, and never pick out a face: the people in a news photo may be bystanders. */
export function shotCuts(s: ReelScene): number[] {
  const cuts: number[] = [];
  for (const g of s.captions) {
    const last = cuts.length ? cuts[cuts.length - 1] : s.start;
    if (g.at - last >= SHOT && s.end - g.at >= REST) cuts.push(g.at);
  }
  return cuts;
}

/** With one photo every other photo scene shows a closer part of it. */
const closer = (r: SceneReel, k: number) => r.photos.length === 1 && visits(r, k) % 2 === 1;

function drawCaption(c: Ctx, r: SceneReel, k: number, t: number) {
  const s = r.scenes[k];
  const group = s.captions.filter((g) => g.at - 0.06 <= t).pop() || s.captions[0];
  if (!group) return;
  let size = 33;
  let rows: { word: [number, string]; x: number; w: number }[][] = [];
  for (; ; size--) {
    c.font = `800 ${size}px ${HEAD}`;
    const space = c.measureText(' ').width + 3;
    rows = [[]];
    let x = 0;
    for (const word of group.words) {
      const w = c.measureText(word[1]).width;
      if (x + w > LOW_W - 8 && rows[rows.length - 1].length) {
        rows.push([]);
        x = 0;
      }
      rows[rows.length - 1].push({ word, x, w });
      x += w + space;
    }
    if (size <= 18 || (rows.length <= 3 && rows.every((row) => row.every((i) => i.w <= LOW_W - 8)))) break;
  }
  const y0 = s.image < 0 ? 330 : 478;
  const line = size * 1.5;
  const now = group.words.filter((w) => w[0] - 0.04 <= t).pop();
  rows.forEach((row, n) => {
    const y = y0 + n * line;
    // Without exact word times a wrong word would light up, so the last line is marked instead.
    const marked = !group.exact && n === rows.length - 1;
    if (marked) {
      const end = row[row.length - 1];
      c.fillStyle = YELLOW;
      c.fillRect(LEFT - 4, y - size * 0.97, (end.x + end.w + 14) * move(t, group.at + 0.1, 0.3), size * 1.34);
    }
    row.forEach((i) => {
      const lit = group.exact && i.word === now;
      if (lit) {
        c.fillStyle = YELLOW;
        c.beginPath();
        c.roundRect(LEFT + 2 + i.x - 6, y - size * 0.97, i.w + 12, size * 1.34, 5);
        c.fill();
      }
      const shown = marked ? move(t, group.at + 0.1, 0.3) > 0.7 : lit;
      c.save();
      if (!shown) {
        c.shadowColor = '#000c';
        c.shadowBlur = 7 * SCALE;
      }
      write(c, i.word[1], LEFT + 2 + i.x, y, size, shown ? INK : WHITE);
      c.restore();
    });
  });
}

function drawNumber(c: Ctx, r: SceneReel, k: number, t: number) {
  const s = r.scenes[k];
  const u = t - s.start;
  if (s.image >= 0 && !s.dots) backdrop(c, () => picture(c, r, k, t));
  else pine(c);
  const f = fit(c, s.number || '', FULL_W, 220, 60, 1);
  const base = 90 + f.size * 0.92;
  const a = move(u, 0.12, 0.4);
  write(c, s.number || '', LEFT - 4 - (1 - a) * 380, base, f.size, YELLOW);
  c.save();
  c.globalAlpha = move(u, 0.4, 0.35);
  const under = block(c, s.label || '', LEFT, base + 26, FULL_W, 40, 26, 2);
  c.restore();
  if (s.dots) {
    const step = 46;
    for (let i = 0; i < s.dots; i++) {
      c.beginPath();
      c.arc(LEFT + 17 + (i % 7) * step, under + 42 + Math.floor(i / 7) * step, 15 * move(u, 0.6 + (i * 1.1) / s.dots, 0.22), 0, Math.PI * 2);
      c.fillStyle = YELLOW;
      c.fill();
    }
  }
}

function drawStatement(c: Ctx, r: SceneReel, k: number, t: number) {
  const s = r.scenes[k];
  const u = t - s.start;
  if (s.image >= 0) backdrop(c, () => picture(c, r, k, t));
  else pine(c);
  let y = 150;
  if (s.quoted) {
    write(c, '“', LEFT - 4, y + 62, 100, YELLOW);
    y += 34;
  }
  const inner = LEFT + 20;
  const f = fit(c, s.text || '', LOW_W - 20, 46, 22, 6);
  const words = Math.max(1, (s.end - s.start) * 0.35);
  const top = y;
  f.lines.forEach((l, i) => {
    c.save();
    c.globalAlpha = move(u, 0.25 + (i * words) / f.lines.length, 0.35);
    write(c, l, inner, top + f.size + i * f.size * 1.26, f.size);
    c.restore();
  });
  const end = top + f.lines.length * f.size * 1.26 + 6;
  c.fillStyle = YELLOW;
  c.fillRect(LEFT, top + 4, 6, (end - top) * move(u, 0.2, 0.5));
  c.save();
  c.globalAlpha = move(u, 0.5, 0.35);
  block(c, s.who || '', inner, end + 10, LOW_W - 20, 25, 18, 2, YELLOW, 700);
  c.restore();
}

function drawList(c: Ctx, r: SceneReel, k: number, t: number) {
  const s = r.scenes[k];
  if (s.image >= 0) backdrop(c, () => picture(c, r, k, t));
  else pine(c);
  let y = 110;
  y = block(c, s.title || '', LEFT, y, FULL_W, 36, 24, 2, YELLOW) + 20;
  const items = s.items || [];
  const step = Math.min(76, (LOW_END - y) / items.length);
  items.forEach((item, i) => {
    const a = move(t, (s.times || [])[i] ?? s.start, 0.35);
    if (a <= 0) return;
    c.fillStyle = '#ffffff30';
    c.fillRect(LEFT, y + i * step, LOW_W * a, 2);
    const f = fit(c, item, LOW_W, 32, 19, 1);
    write(c, item, LEFT - (1 - a) * 340, y + i * step + step * 0.36 + f.size * 0.45, f.size);
  });
}

function drawPlace(c: Ctx, r: SceneReel, k: number, t: number) {
  const s = r.scenes[k];
  const u = t - s.start;
  if (s.image >= 0) {
    picture(c, r, k, t);
    c.fillStyle = '#25060d73';
    c.fillRect(0, 0, W, H);
    shade(c);
  } else pine(c);
  const drop = move(u, 0.15, 0.4);
  const x = LEFT + 34;
  const y = 392;
  c.save();
  c.globalAlpha = 0.5 * drop;
  c.strokeStyle = YELLOW;
  c.lineWidth = 3;
  c.beginPath();
  const ring = (u * 0.7) % 1;
  c.ellipse(x, y, 14 + 40 * ring, 5 + 13 * ring, 0, 0, Math.PI * 2);
  c.globalAlpha = 0.7 * (1 - ring) * drop;
  c.stroke();
  c.restore();
  const py = y - (1 - drop) * 420;
  c.fillStyle = YELLOW;
  c.beginPath();
  c.arc(x, py - 62, 32, Math.PI * 0.85, Math.PI * 0.15);
  c.lineTo(x, py);
  c.closePath();
  c.fill();
  c.fillStyle = MAROON;
  c.beginPath();
  c.arc(x, py - 62, 12, 0, Math.PI * 2);
  c.fill();
  c.save();
  c.globalAlpha = move(u, 0.4, 0.35);
  const end = block(c, s.place || '', LEFT, 408, LOW_W, 58, 30, 2);
  if (s.area) block(c, s.area, LEFT, end + 2, LOW_W, 28, 20, 1, YELLOW, 700);
  c.restore();
}

function drawAdvice(c: Ctx, s: ReelScene, t: number) {
  const u = t - s.start;
  c.fillStyle = YELLOW;
  c.fillRect(0, 0, W, H);
  const y = block(c, s.title || '', LEFT + 2, 150, FULL_W - 4, 60, 32, 3, INK) + 24;
  const b = move(u, Math.min(1.2, (s.end - s.start) * 0.3), 0.4);
  c.fillStyle = INK;
  c.fillRect(LEFT, y, 330 * b, 5);
  c.save();
  c.globalAlpha = b;
  block(c, s.text || '', LEFT + 2, y + 24, LOW_W, 38, 24, 4, INK);
  c.restore();
}

function drawEnd(c: Ctx, r: SceneReel, s: ReelScene, t: number) {
  const u = t - s.start;
  const n = Math.min(3, r.photos.length);
  pine(c);
  for (let i = 0; i < n; i++) {
    const h = H / n;
    const k = move(u, i * 0.1);
    const p = r.photos[i];
    clip(c, 0, i * h, W, h + 1, () =>
      cover(c, p, (i % 2 ? 1 : -1) * (1 - k) * W, i * h, W, h + 1, panTo(p, W, h) + (i % 2 ? 0.06 : -0.06) * u * 0.3),
    );
  }
  if (n) {
    c.fillStyle = '#25060da6';
    c.fillRect(0, 0, W, H);
  }
  const y = block(c, s.title || '', LEFT + 2, 236, LOW_W, 48, 28, 4);
  const f = fit(c, s.plate || '', LOW_W - 20, 34, 20, 1);
  plate(c, s.plate || '', LEFT, y + 18, f.size, YELLOW, INK, move(u, Math.min(1.3, (s.end - s.start) * 0.4), 0.3));
}

function drawScene(c: Ctx, r: SceneReel, k: number, t: number) {
  const s = r.scenes[k];
  if (s.kind === 'hook') drawHook(c, r, s, t);
  else if (s.kind === 'photo') {
    drawPhoto(c, r, k, t);
    drawCaption(c, r, k, t);
  } else if (s.kind === 'number') drawNumber(c, r, k, t);
  else if (s.kind === 'statement') drawStatement(c, r, k, t);
  else if (s.kind === 'list') drawList(c, r, k, t);
  else if (s.kind === 'place') drawPlace(c, r, k, t);
  else if (s.kind === 'advice') drawAdvice(c, s, t);
  else drawEnd(c, r, s, t);
}

// ---------------------------------------------------------------- cuts and frame
const CUT = 0.5;

/** The new scene arrives over the last picture of the one before. */
function drawCut(c: Ctx, r: SceneReel, k: number, t: number) {
  const x = move(t - r.scenes[k].start, 0, CUT);
  const before = () => drawScene(c, r, k - 1, r.scenes[k].start - 0.001);
  const after = () => drawScene(c, r, k, t);
  const card = r.scenes[k].kind !== 'photo' && r.scenes[k].kind !== 'place';
  const n = r.photos.length;
  if (card && k % 2 === 0) {
    before(); // a card sweeps in on a slant
    c.save();
    c.beginPath();
    const q = (W + 200) * x;
    c.moveTo(W + 200 - q, 0);
    c.lineTo(W, 0);
    c.lineTo(W, H);
    c.lineTo(W - q, H);
    c.closePath();
    c.clip();
    after();
    c.restore();
  } else if (!card && n >= 4 && r.scenes[k].image >= 0) {
    wall(c, r); // the photo opens from its place on the wall
    const b = cell(r.scenes[k].image);
    const at = (from: number, to: number) => from + (to - from) * x;
    const w = at(b.w, W);
    clip(c, at(b.x, 0), at(b.y, 0), w, at(b.h, H), () => {
      c.translate(at(b.x, 0) - (W - w) / 2, at(b.y, 0) - (H - at(b.h, H)) / 2);
      after();
    });
  } else if (n === 3 || (n === 1 && k % 2 === 1)) {
    after(); // the old scene is swiped away like a card
    c.save();
    c.translate(-W * 1.25 * x + W / 2, H);
    c.rotate(-0.25 * x);
    c.translate(-W / 2, -H);
    clip(c, 0, 0, W, H, before);
    c.restore();
  } else {
    c.save(); // one pushes the other up and out
    c.translate(0, -H * x);
    clip(c, 0, 0, W, H, before);
    c.translate(0, H);
    clip(c, 0, 0, W, H, after);
    c.restore();
  }
}

function creditOf(r: SceneReel, k: number, t: number): string {
  const s = r.scenes[k];
  const all = () => {
    const names = [...new Set(r.photos.map((p) => p.credit).filter(Boolean))];
    return names.map((n, i) => (i ? n.replace(/^[^:]+:\s*/, '') : n)).join(', ');
  };
  if (s.kind === 'end') return '';
  if (s.kind === 'hook') return r.photos.length >= 4 && t < 1.68 ? r.photos[Math.floor(t / 0.42)].credit : all();
  if (s.kind === 'advice' || (s.kind === 'number' && s.dots) || s.image < 0) return '';
  return r.photos[s.image].credit;
}

function drawTop(c: Ctx, r: SceneReel, k: number, t: number) {
  const dark = r.scenes[k].kind === 'advice';
  const color = dark ? INK : WHITE;
  if (r.logo) {
    c.save();
    c.beginPath();
    c.arc(LEFT + 13, 42, 13, 0, Math.PI * 2);
    c.clip();
    c.drawImage(r.logo, LEFT, 29, 26, 26);
    c.restore();
  }
  c.textBaseline = 'alphabetic';
  c.fillStyle = color;
  c.save();
  if (!dark) {
    c.shadowColor = '#000a';
    c.shadowBlur = 4 * SCALE;
  }
  c.font = `700 14px ${BODY}`;
  c.fillText(r.language === 'en' ? 'Sondesh Express' : 'সন্দেশ এক্সপ্রেস', LEFT + 33, 47);
  const credit = creditOf(r, k, t);
  if (credit) {
    let size = 11.5;
    do c.font = `600 ${size}px ${BODY}`;
    while (c.measureText(credit).width > 205 && (size -= 0.5) > 7);
    c.fillText(credit, W - LEFT - c.measureText(credit).width, 47);
  }
  c.restore();
}

export function drawSceneReelFrame(c: Ctx, r: SceneReel, t: number) {
  c.save();
  c.setTransform(SCALE, 0, 0, SCALE, 0, 0);
  let k = 0;
  r.scenes.forEach((s, i) => {
    if (t >= s.start) k = i;
  });
  if (k > 0 && t - r.scenes[k].start < CUT) drawCut(c, r, k, t);
  else drawScene(c, r, k, t);
  drawTop(c, r, k, t);
  c.restore();
}
