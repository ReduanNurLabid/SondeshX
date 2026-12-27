// Headless reel renderer used by the automatic posting job (pipeline/social/post_reel.py).
// Served at /__reel: instead of the app, it exposes
//   window.renderReel(req)       records the reel and returns the video as base64
//   window.previewReelFrame(req, t)  draws one frame on screen (for checking the layout)
import { drawAutoReelFrame, renderAutoReel, ReelOpening, ReelSegment } from './services/reelAutoEngine';
import { drawSceneReelFrame, SceneReel } from './services/reelSceneEngine';
import { loadSafeCanvasImage } from './services/imageLoader';
import { CARD_H, CARD_W, drawPhotoCard, PhotoCardLayout } from './services/photoCardEngine';

export interface ReelRequest {
  headline: string;
  points: string[];
  sourceLine: string;
  language?: 'bn' | 'en';
  category: string;
  dateLine: string;
  kicker?: string;
  imageUrl?: string | null;
  imageUrls?: string[]; // editor photos, one per beat
  opening?: ReelOpening | null; // quick-cut opening (reel_opening.py), or none
  segments: ReelSegment[];
  duration: number;
}

function loadLogo(): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = '/icon-512.png';
  });
}

async function loadAssets(req: ReelRequest) {
  // Fonts load lazily, so request the weights the reel uses before drawing.
  await Promise.all(
    ['500', '600', '700'].map((w) => document.fonts.load(`${w} 48px "Hind Siliguri"`, 'বাংলা খবর News')),
  ).catch(() => undefined);
  const load = (url: string) =>
    loadSafeCanvasImage(url).then((r) => (r.status === 'preview_only' ? null : r.image)).catch(() => null);
  const [logo, image, extra] = await Promise.all([
    loadLogo(),
    req.imageUrl ? load(req.imageUrl) : Promise.resolve(null),
    Promise.all((req.imageUrls || []).map(load)),
  ]);
  const images = extra.filter((i): i is HTMLImageElement => !!i);
  return { logo, image: image || images[0] || null, images };
}

async function blobToBase64(blob: Blob): Promise<string> {
  const buf = new Uint8Array(await blob.arrayBuffer());
  let binary = '';
  for (let i = 0; i < buf.length; i += 0x8000) {
    binary += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

export function installReelRenderHost() {
  document.title = 'reel renderer';
  document.body.style.margin = '0';
  document.body.style.background = '#111';

  (window as any).renderReel = async (req: ReelRequest) => {
    const { logo, image, images } = await loadAssets(req);
    const result = await renderAutoReel({ ...req, logo, image, images });
    return { base64: await blobToBase64(result.blob), mimeType: result.mimeType };
  };

  // Photo card as a PNG (base64) for the automatic photo posts.
  (window as any).renderPhotoCard = async (req: ReelRequest & { layout: PhotoCardLayout }) => {
    const { logo, image } = await loadAssets(req);
    const canvas = document.createElement('canvas');
    canvas.width = CARD_W;
    canvas.height = CARD_H;
    drawPhotoCard(canvas.getContext('2d')!, {
      layout: req.layout,
      headline: req.headline,
      points: req.points,
      category: req.category,
      dateLine: req.dateLine,
      sourceLine: req.sourceLine,
      image,
      logo,
    });
    return canvas.toDataURL('image/png').split(',')[1];
  };

  // Text layers for a Reel made from a real video clip: one transparent PNG (base64) per
  // requested time; pipeline/social/post_reel.py lays them over the footage with ffmpeg.
  (window as any).renderOverlayFrames = async (req: ReelRequest, times: number[]) => {
    const { logo } = await loadAssets({ ...req, imageUrl: null });
    const canvas = document.createElement('canvas');
    canvas.width = 1080;
    canvas.height = 1920;
    const ctx = canvas.getContext('2d')!;
    return times.map((t) => {
      drawAutoReelFrame(ctx, { ...req, logo, image: null, overlayOnly: true }, t);
      return canvas.toDataURL('image/png').split(',')[1];
    });
  };

  (window as any).previewReelFrame = async (req: ReelRequest, t: number) => {
    const { logo, image, images } = await loadAssets(req);
    let canvas = document.getElementById('reel-preview') as HTMLCanvasElement | null;
    if (!canvas) {
      canvas = document.createElement('canvas');
      canvas.id = 'reel-preview';
      canvas.width = 1080;
      canvas.height = 1920;
      canvas.style.height = '100vh';
      document.body.appendChild(canvas);
    }
    drawAutoReelFrame(canvas.getContext('2d')!, { ...req, logo, image, images }, t);
    return true;
  };

  // Scene Reels (pipeline/social/scene_reel.py): load once, then ask for frames by number.
  // Frames are drawn one by one, not recorded live, so a slow machine never drops any.
  let scene: { reel: SceneReel; canvas: HTMLCanvasElement } | null = null;
  (window as any).prepareSceneReel = async (req: any) => {
    const sample = req.language === 'en' ? 'News 21' : 'বাংলা খবর News 21';
    await Promise.all(
      ['700 40px "Anek Bangla"', '800 40px "Anek Bangla"', '600 20px "Hind Siliguri"', '700 20px "Hind Siliguri"'].map((f) =>
        document.fonts.load(f, sample),
      ),
    );
    const load = (src: string) =>
      new Promise<HTMLImageElement>((resolve, reject) => {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error('a photo did not load'));
        img.src = src;
      });
    const photos = await Promise.all(req.photos.map(async (p: any) => ({ ...p, image: await load(p.src) })));
    const canvas = document.createElement('canvas');
    canvas.width = 1080;
    canvas.height = 1920;
    scene = { reel: { ...req, photos, logo: await loadLogo() }, canvas };
    return true;
  };
  (window as any).sceneReelFrames = (from: number, to: number, fps: number) => {
    if (!scene) throw new Error('prepareSceneReel first');
    const ctx = scene.canvas.getContext('2d', { alpha: false })!;
    const frames: string[] = [];
    for (let f = from; f < to; f++) {
      drawSceneReelFrame(ctx, scene.reel, f / fps);
      frames.push(scene.canvas.toDataURL('image/jpeg', 0.92).split(',')[1]);
    }
    return frames;
  };

  (window as any).reelHostReady = true;
}
