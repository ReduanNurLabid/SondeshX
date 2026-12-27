// Automatic news reel renderer (1080x1920, 30 fps) for the Facebook posting job.
// The video follows a voiceover timeline produced by pipeline/social/post_reel.py:
// hook, then the key point, then a short end card. Video only; the job mixes in the
// voiceover, music and sound effects with ffmpeg.
//
// Look (modelled on how leading Bangla news pages make Reels): the photo fills the frame
// edge to edge, the hook sits in tight "sticker" boxes (white, then red) from the first
// frame, branding is a small corner mark, and the picture keeps moving: a new camera move
// on every beat travels across the photo, so a single still never looks like a still.
// No borders, bands or edge lines: Facebook limits videos that look framed.
//
// Layout respects Facebook Reels safe zones: nothing important in the bottom 400px
// (caption and buttons) or the right 150px (like/comment/share column).

export interface ReelSegment {
  kind: 'intro' | 'headline' | 'point' | 'outro';
  start: number; // seconds
  end: number;
  index?: number; // point number, 0-based
}

/** Quick-cut opening, planned by pipeline/social/reel_opening.py. Boxes are shares (0..1)
 *  of the photo, so they hold whatever size the photo is loaded at. */
export interface ReelOpening {
  shots: { image: number; x: number; y: number; w: number; h: number; frameH: number }[];
  wide: { image: number; h: number; focus: number; face: boolean }; // h: photo height without a logo bar
  imageCount: number;
  beats: string[]; // three flashes of 1-3 words; empty = the full hook from the first frame
  cuts: number[]; // seconds: first shot, second shot, wide view
  fullAt: number; // the full hook line is on screen from here
}

export interface AutoReelInput {
  headline: string; // the hook: short, shown from the first frame
  points: string[];
  sourceLine: string; // e.g. "সূত্র: প্রথম আলো, বাংলা ট্রিবিউন"
  language?: 'bn' | 'en'; // words the engine draws itself; Bangla when left out
  category: string;
  dateLine: string; // e.g. "১৫ নভেম্বর ২০২৬"
  kicker?: string; // optional 1-2 word label above the hook, e.g. "নতুন তারিখ"
  image: HTMLImageElement | null;
  images?: HTMLImageElement[]; // editor photos: a different one behind each beat (hook, points)
  opening?: ReelOpening | null; // quick cuts during the hook; without it, one slow push in
  overlayOnly?: boolean; // draw only the text layer, on a transparent canvas (video-clip Reels)
  logo: HTMLImageElement | null;
  segments: ReelSegment[];
  duration: number;
}

const brandName = (input: AutoReelInput) => (input.language === 'en' ? 'Sondesh Express' : 'সন্দেশ এক্সপ্রেস');

const W = 1080;
const H = 1920;
const PAD_L = 64;
const SAFE_R = 150;
const SAFE_BOTTOM = 400;
const TEXT_W = W - PAD_L - SAFE_R;
const FONT = '"Hind Siliguri", "Noto Sans Bengali", sans-serif';
const WATERMARK_TRIM = 0.09; // bottom share of the source photo left out (publisher marks)

const C = {
  ink: '#0b0b0c',
  paper: '#ffffff',
  red: '#d7191f',
  muted: 'rgba(255,255,255,0.85)',
};

const clamp01 = (t: number) => Math.min(1, Math.max(0, t));
const ease = (t: number) => 1 - Math.pow(1 - clamp01(t), 3);
const easeInOut = (t: number) => {
  const x = clamp01(t);
  return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
};

function wrap(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const words = text.split(/\s+/).filter(Boolean);
  const lines: string[] = [];
  let line = '';
  for (const word of words) {
    const test = line ? `${line} ${word}` : word;
    if (ctx.measureText(test).width > maxWidth && line) {
      lines.push(line);
      line = word;
    } else {
      line = test;
    }
  }
  if (line) lines.push(line);
  return lines;
}

/** Largest font size (from max down to min) at which text fits in maxLines. */
function fitText(ctx: CanvasRenderingContext2D, text: string, weight: number, max: number, min: number, maxLines: number, width = TEXT_W - 40) {
  for (let size = max; size >= min; size -= 2) {
    ctx.font = `${weight} ${size}px ${FONT}`;
    const lines = wrap(ctx, text, width);
    if (lines.length <= maxLines) return { size, lines };
  }
  // Never drop words: at the smallest size, use as many lines as the text needs.
  ctx.font = `${weight} ${min}px ${FONT}`;
  return { size: min, lines: wrap(ctx, text, width) };
}

function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}

// ---------------------------------------------------------------- picture
// The photo always reaches the left, right and top edges of the frame. Facebook flags
// videos whose picture sits inside bands (blurred copies, bars, frames) as a "border",
// which it treats as a sign of reposted content and shows to fewer people.

const PHOTO_H = 1280; // the photo takes the top two thirds; the bottom third is for the text

interface Prepared {
  sx: number; sy: number; sw: number; sh: number; // source rect, watermark strip removed
}

const prepared = new WeakMap<HTMLImageElement, Prepared>();

function prepare(img: HTMLImageElement): Prepared {
  const hit = prepared.get(img);
  if (hit) return hit;
  const sw = img.naturalWidth || img.width;
  const sh = Math.round((img.naturalHeight || img.height) * (1 - WATERMARK_TRIM));
  const p = { sx: 0, sy: 0, sw, sh };
  prepared.set(img, p);
  return p;
}

/** Camera move for each beat: zoom and pan (-1..1 of the spare room), eased. A wide news
 *  photo is cropped to the portrait frame, so the pans travel across it and show it all. */
function cameraFor(input: AutoReelInput, t: number) {
  const segs = input.segments;
  const i = Math.max(0, segs.findIndex((s) => t >= s.start && t < s.end));
  const seg = segs[i] || segs[segs.length - 1];
  const k = easeInOut((t - seg.start) / Math.max(0.1, seg.end - seg.start));
  const moves = [
    { z0: 1.0, z1: 1.1, x0: 0, x1: 0, y0: 0, y1: -0.3 },      // push in on the centre
    { z0: 1.05, z1: 1.08, x0: -0.9, x1: 0.2, y0: 0, y1: 0 },  // travel left to right
    { z0: 1.08, z1: 1.05, x0: 0.9, x1: -0.2, y0: 0, y1: 0 },  // travel right to left
    { z0: 1.12, z1: 1.0, x0: 0, x1: 0, y0: -0.2, y1: 0 },     // pull back
  ];
  const m = seg.kind === 'outro' ? moves[3] : i === 0 ? moves[0] : moves[1 + ((i - 1) % 2)];
  return {
    zoom: m.z0 + (m.z1 - m.z0) * k,
    panX: m.x0 + (m.x1 - m.x0) * k,
    panY: m.y0 + (m.y1 - m.y0) * k,
    beatStart: seg.start,
    k,
  };
}

function drawPicture(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number) {
  ctx.fillStyle = C.ink;
  ctx.fillRect(0, 0, W, H);
  const cam = cameraFor(input, t);

  // Several editor photos: the hook shows the first, each key point the next one.
  const segIndex = Math.max(0, input.segments.findIndex((s) => t >= s.start && t < s.end));
  const beatImage = input.images?.length
    ? input.images[Math.min(segIndex, input.segments.length - 1) % input.images.length]
    : input.image;
  if (!beatImage) {
    // No publisher photo: dark backdrop with a slowly drifting red glow, no big logo.
    const gx = W * (0.3 + 0.4 * Math.sin(t * 0.35));
    const g = ctx.createRadialGradient(gx, 700, 60, gx, 700, 1100);
    g.addColorStop(0, 'rgba(215,25,31,0.35)');
    g.addColorStop(1, 'rgba(11,11,12,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
    return;
  }

  const img = beatImage;
  const p = prepare(img);
  const scale = Math.max(W / p.sw, PHOTO_H / p.sh) * cam.zoom;
  const dw = p.sw * scale;
  const dh = p.sh * scale;
  const x = (W - dw) / 2 + ((dw - W) / 2) * cam.panX;
  const y = (PHOTO_H - dh) / 2 + ((dh - PHOTO_H) / 2) * cam.panY;
  // The photo is clipped to its two thirds and always covers them (zoom >= 1), so its
  // edge never moves. The fade is drawn after it and ends in the solid text-area colour
  // exactly at that edge, with eased steps so no band or line shows while the photo moves.
  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, W, PHOTO_H);
  ctx.clip();
  ctx.drawImage(img, p.sx, p.sy, p.sw, p.sh, x, y, dw, dh);
  ctx.restore();
  const FADE_TOP = 860;
  const fade = ctx.createLinearGradient(0, FADE_TOP, 0, PHOTO_H);
  for (let i = 0; i <= 8; i++) {
    const u = i / 8;
    fade.addColorStop(u, `rgba(11,11,12,${(u * u * (3 - 2 * u)).toFixed(3)})`); // smoothstep
  }
  ctx.fillStyle = fade;
  ctx.fillRect(0, FADE_TOP, W, PHOTO_H - FADE_TOP + 1);
  const top = ctx.createLinearGradient(0, 0, 0, 300);
  top.addColorStop(0, 'rgba(0,0,0,0.5)');
  top.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = top;
  ctx.fillRect(0, 0, W, 300);
}

/** A quick white flash at the start of each beat after the first: marks the cut. */
function drawBeatFlash(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number) {
  const cam = cameraFor(input, t);
  if (cam.beatStart <= 0) return;
  const a = 0.35 * (1 - clamp01((t - cam.beatStart) / 0.2));
  if (a <= 0) return;
  ctx.fillStyle = `rgba(255,255,255,${a})`;
  ctx.fillRect(0, 0, W, H);
}

// ---------------------------------------------------------------- quick-cut opening
const WIDE_H = 1180;
const SWEEP = 1.9; // seconds the wide view takes to come to rest

/** The photos the opening's plan refers to, or null if any is missing (old opening then). */
function openingImages(input: AutoReelInput): HTMLImageElement[] | null {
  if (!input.opening || input.overlayOnly) return null;
  const list = input.images?.length ? input.images : input.image ? [input.image] : [];
  return list.length === input.opening.imageCount ? list : null;
}

function drawOpeningPicture(ctx: CanvasRenderingContext2D, input: AutoReelInput, images: HTMLImageElement[], t: number, end: number) {
  const { shots, wide, cuts } = input.opening!;
  const wideAt = shots.length ? cuts[shots.length] : 0;
  ctx.fillStyle = C.ink;
  ctx.fillRect(0, 0, W, H);
  let bottom: number;
  if (t < wideAt) {
    // Close-up: starts tight and settles fast, so the picture moves most right at the cut.
    const n = shots.length > 1 && t >= cuts[1] ? 1 : 0;
    const age = t - cuts[n];
    const s = shots[n];
    const img = images[s.image];
    const zoom = Math.min(1.2, 1 + 0.12 * (1 - ease(age / 0.3)) + 0.05 * age);
    const bw = s.w * img.naturalWidth;
    const bh = s.h * img.naturalHeight;
    const w = bw / zoom;
    const h = bh / zoom;
    bottom = s.frameH;
    ctx.drawImage(img, s.x * img.naturalWidth + (bw - w) / 2, s.y * img.naturalHeight + (bh - h) / 2, w, h, 0, 0, W, bottom);
  } else {
    // Wide view: sweeps in from the farther side, rests on the subject, then keeps drifting.
    // After close-ups of a person it pulls back from them instead: a sweep would start on
    // whoever stands at the edge of the photo.
    const img = images[wide.image];
    const iw = img.naturalWidth;
    const ih = img.naturalHeight * wide.h;
    bottom = WIDE_H;
    const age = t - wideAt;
    const pullBack = wide.face && shots.length > 0;
    const zoom = 1.03 + 0.05 * clamp01(age / Math.max(1, end - wideAt)) + (pullBack ? 0.16 * (1 - ease(age / 0.6)) : 0);
    const scale = Math.max(W / iw, bottom / ih) * zoom;
    const w = W / scale;
    const h = bottom / scale;
    const rest = Math.min(iw - w, Math.max(0, wide.focus * iw - w / 2));
    const edge = rest > (iw - w) / 2 ? 0 : iw - w;
    // With no close-up before it, this is the first frame: keep the subject mostly in view.
    const reach = pullBack ? 0 : shots.length ? iw : 0.3 * w;
    const from = rest + Math.max(-reach, Math.min(reach, edge - rest));
    const x = from + (rest - from) * ease(age / SWEEP);
    ctx.drawImage(img, x, (ih - h) * 0.4, w, h, 0, 0, W, bottom);
  }
  const fadeTop = bottom - 560;
  const fade = ctx.createLinearGradient(0, fadeTop, 0, bottom);
  const strength = bottom === H ? 0.75 : 1;
  for (let i = 0; i <= 8; i++) {
    const u = i / 8;
    fade.addColorStop(u, `rgba(11,11,12,${(strength * u * u * (3 - 2 * u)).toFixed(3)})`);
  }
  ctx.fillStyle = fade;
  ctx.fillRect(0, fadeTop, W, bottom - fadeTop + 1);
  const top = ctx.createLinearGradient(0, 0, 0, 300);
  top.addColorStop(0, 'rgba(0,0,0,0.5)');
  top.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = top;
  ctx.fillRect(0, 0, W, 300);
}

/** One big flash of words, popping slightly as it lands. */
function drawBeat(ctx: CanvasRenderingContext2D, text: string, age: number, red: boolean) {
  const { size, lines } = fitText(ctx, text, 700, 150, 84, 1, 740);
  const lineH = Math.round(size * 1.42);
  const top = Math.min(1090, H - SAFE_BOTTOM - lines.length * lineH - 40);
  const pop = 1 + 0.06 * (1 - ease(age / 0.18));
  ctx.save();
  ctx.translate(PAD_L, top);
  ctx.scale(pop, pop);
  ctx.translate(-PAD_L, -top);
  drawSticker(ctx, lines, size, top, () => (red ? { bg: C.red, fg: C.paper } : { bg: C.paper, fg: C.ink }));
  ctx.restore();
}

function drawOpeningWords(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number, seg: ReelSegment) {
  const { beats, cuts, fullAt } = input.opening!;
  if (beats.length !== 3) return drawHook(ctx, input, t, seg);
  if (t >= fullAt) return drawHook(ctx, input, t, { ...seg, start: fullAt });
  const n = t >= cuts[2] ? 2 : t >= cuts[1] ? 1 : 0;
  drawBeat(ctx, beats[n], t - cuts[n], n !== 1);
}

// ---------------------------------------------------------------- text

/** Lines in tight boxes, one box per line, like a news sticker. */
function drawSticker(
  ctx: CanvasRenderingContext2D,
  lines: string[],
  size: number,
  top: number,
  styleFor: (i: number) => { bg: string; fg: string },
  appear = 1,
) {
  const padX = Math.round(size * 0.32);
  const lineH = Math.round(size * 1.42);
  ctx.font = `700 ${size}px ${FONT}`;
  ctx.textBaseline = 'middle';
  lines.forEach((line, i) => {
    const a = ease((appear * (lines.length + 1) - i) / 1.2);
    if (a <= 0) return;
    const { bg, fg } = styleFor(i);
    const w = ctx.measureText(line).width + padX * 2;
    const y = top + i * lineH;
    ctx.globalAlpha = a;
    ctx.fillStyle = bg;
    ctx.fillRect(PAD_L - (1 - a) * 40, y, w, lineH - 6);
    ctx.fillStyle = fg;
    ctx.fillText(line, PAD_L + padX - (1 - a) * 40, y + (lineH - 6) / 2 + size * 0.04);
  });
  ctx.globalAlpha = 1;
  ctx.textBaseline = 'alphabetic';
  return lines.length * lineH;
}

function drawHook(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number, seg: ReelSegment) {
  // Fully visible on the first frame: it is also the cover image.
  const local = t - seg.start;
  const { size, lines } = fitText(ctx, input.headline, 700, 92, 56, 4);
  const lineH = Math.round(size * 1.42);
  const blockH = lines.length * lineH;
  const top = Math.min(1060, H - SAFE_BOTTOM - blockH - 40);
  const punch = local < 0.6 ? 1 + 0.04 * Math.sin((local / 0.6) * Math.PI) : 1;
  ctx.save();
  ctx.translate(PAD_L, top);
  ctx.scale(punch, punch);
  ctx.translate(-PAD_L, -top);
  if (input.kicker) {
    ctx.font = `700 40px ${FONT}`;
    const kw = ctx.measureText(input.kicker).width + 32;
    ctx.fillStyle = C.red;
    ctx.fillRect(PAD_L, top - 74, kw, 58);
    ctx.fillStyle = C.paper;
    ctx.textBaseline = 'middle';
    ctx.fillText(input.kicker, PAD_L + 16, top - 44);
    ctx.textBaseline = 'alphabetic';
  }
  // First line(s) white with dark text, the last line red: the eye lands on the payoff.
  const last = lines.length - 1;
  drawSticker(ctx, lines, size, top, (i) =>
    i === last && lines.length > 1 ? { bg: C.red, fg: C.paper } : { bg: C.paper, fg: C.ink },
  );
  ctx.restore();
}

function drawPoint(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number, seg: ReelSegment) {
  const text = input.points[seg.index ?? 0] || '';
  const appear = clamp01((t - seg.start) / 0.6);
  const { size, lines } = fitText(ctx, text, 700, 64, 44, 6);
  const lineH = Math.round(size * 1.42);
  const top = Math.min(1080, H - SAFE_BOTTOM - lines.length * lineH - 40);
  drawSticker(ctx, lines, size, top, () => ({ bg: 'rgba(11,11,12,0.88)', fg: C.paper }), appear);
}

/** Small brand mark top-left, source and date top-right: present but quiet. */
function drawCorners(ctx: CanvasRenderingContext2D, input: AutoReelInput) {
  let x = 48;
  if (input.logo) {
    ctx.save();
    roundRect(ctx, x, 84, 56, 56, 12);
    ctx.clip();
    ctx.drawImage(input.logo, x, 84, 56, 56);
    ctx.restore();
    x += 68;
  }
  ctx.textBaseline = 'middle';
  ctx.fillStyle = C.paper;
  ctx.font = `700 30px ${FONT}`;
  ctx.fillText(brandName(input), x, 113);

  const right = W - 48;
  ctx.font = `500 26px ${FONT}`;
  const tags = [input.sourceLine.replace(/^(সূত্র|Source):\s*/, '').split(',')[0]?.trim(), input.dateLine].filter(Boolean) as string[];
  tags.forEach((label, i) => {
    const w = ctx.measureText(label).width + 20;
    const y = 86 + i * 46;
    ctx.fillStyle = 'rgba(0,0,0,0.55)';
    ctx.fillRect(right - w, y, w, 40);
    ctx.fillStyle = C.paper;
    ctx.fillText(label, right - w + 10, y + 21);
  });
  ctx.textBaseline = 'alphabetic';
}

function drawOutro(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number, seg: ReelSegment) {
  const appear = ease((t - seg.start) / 0.35);
  ctx.fillStyle = `rgba(11,11,12,${0.8 * appear})`;
  ctx.fillRect(0, 0, W, H);
  ctx.globalAlpha = appear;
  const cx = (W - SAFE_R / 2) / 2;
  if (input.logo) {
    ctx.save();
    roundRect(ctx, cx - 90, 640, 180, 180, 32);
    ctx.clip();
    ctx.drawImage(input.logo, cx - 90, 640, 180, 180);
    ctx.restore();
  }
  ctx.textAlign = 'center';
  ctx.fillStyle = C.paper;
  ctx.font = `700 60px ${FONT}`;
  ctx.fillText(brandName(input), cx, 900);
  ctx.font = `600 40px ${FONT}`;
  const cta = input.language === 'en' ? 'Full story: link in the comments' : 'পুরো খবর কমেন্টের লিংকে';
  const w = ctx.measureText(cta).width + 48;
  ctx.fillStyle = C.red;
  ctx.fillRect(cx - w / 2, 950, w, 72);
  ctx.fillStyle = C.paper;
  ctx.fillText(cta, cx, 999);
  ctx.textAlign = 'left';
  ctx.globalAlpha = 1;
}

export function drawAutoReelFrame(ctx: CanvasRenderingContext2D, input: AutoReelInput, t: number) {
  const seg = input.segments.find((s) => t >= s.start && t < s.end) || input.segments[input.segments.length - 1];
  const cutting = seg.kind === 'headline' && seg.start === 0 ? openingImages(input) : null;
  if (input.overlayOnly) {
    // Text layer for a real video clip (ffmpeg puts it over the footage): transparent,
    // with a soft shade at the top and bottom so the text reads over any picture.
    ctx.clearRect(0, 0, W, H);
    const top = ctx.createLinearGradient(0, 0, 0, 320);
    top.addColorStop(0, 'rgba(0,0,0,0.55)');
    top.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = top;
    ctx.fillRect(0, 0, W, 320);
    const low = ctx.createLinearGradient(0, 860, 0, H);
    low.addColorStop(0, 'rgba(0,0,0,0)');
    low.addColorStop(1, 'rgba(0,0,0,0.7)');
    ctx.fillStyle = low;
    ctx.fillRect(0, 860, W, H - 860);
  } else if (cutting) {
    drawOpeningPicture(ctx, input, cutting, t, seg.end);
  } else {
    drawPicture(ctx, input, t);
  }
  if (seg.kind === 'outro') {
    drawOutro(ctx, input, t, seg);
    return;
  }
  drawCorners(ctx, input);
  if (cutting) drawOpeningWords(ctx, input, t, seg);
  else if (seg.kind === 'headline' || seg.kind === 'intro') drawHook(ctx, input, t, seg);
  else if (seg.kind === 'point') drawPoint(ctx, input, t, seg);
  if (!input.overlayOnly) drawBeatFlash(ctx, input, t);
}

/** Records the reel in real time and returns a silent video blob. */
export async function renderAutoReel(input: AutoReelInput): Promise<{ blob: Blob; mimeType: string }> {
  const canvas = document.createElement('canvas');
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext('2d', { alpha: false })!;

  const mimeType = ['video/mp4;codecs=avc1', 'video/webm;codecs=vp9', 'video/webm'].find((m) =>
    MediaRecorder.isTypeSupported(m),
  ) || 'video/webm';
  const stream = canvas.captureStream(30);
  const recorder = new MediaRecorder(stream, { mimeType, videoBitsPerSecond: 8_000_000 });
  const chunks: Blob[] = [];
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  const stopped = new Promise<void>((resolve) => (recorder.onstop = () => resolve()));

  drawAutoReelFrame(ctx, input, 0);
  recorder.start(250);
  const t0 = performance.now();
  await new Promise<void>((resolve) => {
    const tick = () => {
      const t = (performance.now() - t0) / 1000;
      drawAutoReelFrame(ctx, input, Math.min(t, input.duration));
      if (t >= input.duration) return resolve();
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  recorder.stop();
  await stopped;
  return { blob: new Blob(chunks, { type: mimeType }), mimeType };
}
