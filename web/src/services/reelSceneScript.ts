// Scene Reels in the Studio: a first set of scenes from the story, and the same timing rules
// as pipeline/social/scene_reel.py, so the preview cuts and moves like the posted Reel. Only
// the voice's exact pace is unknown here; it is estimated from the length of the words.
import type { CapsuleStory } from '../types';
import type { ReelScene, SceneCaption } from './reelSceneEngine';

export type Lang = 'bn' | 'en';
export type SceneKind = ReelScene['kind'];

export interface EditScene {
  kind: SceneKind;
  say: string;
  number?: string;
  label?: string;
  dots?: number;
  text?: string;
  who?: string;
  quoted?: boolean;
  title?: string;
  items?: string[];
  place?: string;
  area?: string;
  plate?: string;
  photo?: number; // the editor's photo for this scene; otherwise the photos take turns
}

export interface Timed {
  scenes: ReelScene[];
  voice: { at: number; len: number }[];
  duration: number;
}

export const MAX_MIDDLE = 8;
const FIRST_VOICE = 0.12;
const GAP = 0.32;
const TAIL = 0.8;
const CUT_LEAD = 0.06;
const CHARS_PER_SECOND = 14;
const HARM = /নিহত|মৃত্যু|মারা|আহত|লাশ|দগ্ধ|নিখোঁজ|ধর্ষণ|kill|dead|death|die|injur|wound|missing|rape/i;
const TRAGEDY = ['নিহত', 'মৃত্যু', 'মারা', 'হত্যা', 'লাশ', 'ধর্ষণ', 'প্রাণহানি', 'আত্মহত্যা'];
const END: Record<Lang, [string, string, string, string]> = {
  bn: ['বিস্তারিত পড়ুন সন্দেশ এক্সপ্রেসে।', 'বিস্তারিত পড়ুন', 'লিংক কমেন্টে', 'কমেন্টে জানান'],
  en: ['Read the full story on Sondesh Express.', 'Read the full story', 'Link in the comments', 'Tell us in the comments'],
};

const field = (s: CapsuleStory, name: string, lang: Lang) => (s.daily_buzz as any)[`${name}_${lang}`];
export const hasEnglish = (s: CapsuleStory) =>
  !!field(s, 'title', 'en') && (field(s, 'bullets', 'en') || []).filter(Boolean).length >= 2;

/** Scenes to start from at once: the hook, the story's lead and key points, an ending. */
export function draftScenes(s: CapsuleStory, lang: Lang): EditScene[] {
  const f = (name: string) => field(s, name, lang);
  const hook = f('hook') || f('title') || '';
  const said = [f('lead') || f('summary'), ...(f('bullets') || []).slice(0, 3)].filter(Boolean) as string[];
  const [say, title, plate, tell] = END[lang];
  const sad = TRAGEDY.some((w) => [field(s, 'title', 'bn'), field(s, 'hook', 'bn'), field(s, 'lead', 'bn')].join(' ').includes(w));
  const question = f('question') || (lang === 'en' ? 'What do you think? Tell us in the comments.' : '');
  const end: EditScene = question && !sad
    ? { kind: 'end', say: question.toLowerCase().includes(tell.toLowerCase()) ? question : `${question.trim()} ${tell}${lang === 'bn' ? '।' : '.'}`, title: question.split(/(?<=\?)\s/)[0], plate: tell }
    : { kind: 'end', say, title, plate };
  return [{ kind: 'hook', say: hook }, ...said.map((t) => ({ kind: 'photo' as const, say: t })), end];
}

/** What a scene still needs before it can be published, or null. */
export function sceneProblem(s: EditScene): string | null {
  const words = s.say.trim().split(/\s+/).filter(Boolean).length;
  if (!words) return 'Write what the voice says.';
  if (words > 60 || s.say.length > 400) return 'Too long for one scene.';
  const need: Partial<Record<SceneKind, (keyof EditScene)[]>> = {
    number: ['number', 'label'], statement: ['text', 'who'], list: ['title'], place: ['place'], advice: ['title', 'text'], end: ['title', 'plate'],
  };
  const names: Record<string, string> = { number: 'the number', label: 'what it counts', text: 'the text', who: 'who said it', title: 'the title', place: 'the place', plate: 'the button text' };
  const missing = (need[s.kind] || []).find((k) => !String(s[k] || '').trim());
  if (missing) return `Fill in ${names[missing]}.`;
  if (s.kind === 'list' && !(s.items || []).some((i) => i.trim())) return 'Add at least one list item.';
  return null;
}

const latin = (t: string) => t.replace(/[০-৯]/g, (d) => String('০১২৩৪৫৬৭৮৯'.indexOf(d)));
const figures = (t: string) => (latin(t).match(/\d[\d,]*(?:\.\d+)?/g) || []).map((n) => n.replace(/,/g, ''));
const SMALL: Record<string, string> = {
  1: 'এক|one', 2: 'দুই|দুটি|two', 3: 'তিন|three', 4: 'চার|four', 5: 'পাঁচ|five', 6: 'ছয়|six', 7: 'সাত|seven', 8: 'আট|eight', 9: 'নয়|nine', 10: 'দশ|ten',
};

/** Figures in a scene that the story does not have: usually a slip, so the editor is told. */
export function unknownFigures(s: EditScene, story: CapsuleStory): string[] {
  const text = JSON.stringify(story.daily_buzz);
  const known = new Set(figures(text));
  const shown = [s.say, s.number, s.label, s.text, s.title, ...(s.items || [])].filter(Boolean).join(' ');
  return [...new Set(figures(shown))].filter((n) => !known.has(n) && !(SMALL[n] && new RegExp(SMALL[n], 'i').test(text)));
}

// ---------------------------------------------------------------- timing
const spokenSize = (text: string) =>
  Array.from(text).reduce((n, c) => n + (/\p{Nd}/u.test(c) ? 4 : /[\p{L}\p{M}\p{N}]/u.test(c) ? 1 : 0.5), 0);

function wordTimes(text: string, length: number): [number, string][] {
  const words = text.split(/\s+/).filter(Boolean);
  const sizes = words.map((w) => spokenSize(w) || 0.5);
  const all = sizes.reduce((a, b) => a + b, 0) || 1;
  let said = 0;
  return words.map((w, i) => {
    const at = (said / all) * length;
    said += sizes[i];
    return [at, w];
  });
}

/** Two to four words at a time, breaking where the sentence does. */
export function captions(words: [number, string][], exact: boolean): SceneCaption[] {
  const parts: [number, string][][] = [];
  let now: [number, string][] = [];
  for (const w of words) {
    now.push(w);
    if (/[।!?,;]$|[^.\s]{3,}\.$/.test(w[1]) && now.length > 1) {
      parts.push(now);
      now = [];
    }
  }
  if (now.length) parts.push(now);
  // Halves round to the even number, as Python does.
  const round = (x: number) => (x % 1 === 0.5 ? 2 * Math.round(x / 2) : Math.round(x));
  return parts.flatMap((part) => {
    const groups = Math.ceil(part.length / 4);
    return Array.from({ length: groups }, (_, g) =>
      part.slice(round((part.length * g) / groups), round((part.length * (g + 1)) / groups)));
  }).map((g) => ({ at: g[0][0], words: g, exact }));
}

const norm = (t: string) => latin(t).replace(/[‘’“”'"।,;:!?()\-–—]/g, ' ').toLowerCase().trim().split(/\s+/).join(' ');

function saidAt(item: string, words: [number, string][]): number | null {
  for (const w of item.split(/\s+/)) {
    const key = norm(w);
    if (key.length <= 2) continue;
    const hit = words.find(([, spoken]) => norm(spoken).startsWith(key.slice(0, Math.max(3, key.length - 2))));
    if (hit) return hit[0];
  }
  return null;
}

/** No photo beside a named speaker or a count of victims: it could blame the wrong person. */
export const isPlainCard = (s: EditScene) => s.kind === 'statement' || (s.kind === 'number' && HARM.test(`${s.label} ${s.say}`));

export function timeScenes(scenes: EditScene[], photos: number, voiced: boolean, lengths?: number[]): Timed {
  let clock = FIRST_VOICE;
  let turn = 0;
  const voice: Timed['voice'] = [];
  const out: ReelScene[] = scenes.map((scene, n) => {
    const say = scene.say.trim();
    const len = lengths?.[n] ?? (voiced ? Math.max(0.8, say.length / CHARS_PER_SECOND) : Math.max(2.4, say.length / 14));
    const words = wordTimes(say, len).map(([t, w]) => [clock + t, w] as [number, string]);
    const { say: _say, photo, ...card } = scene;
    let image = -1;
    if (!isPlainCard(scene) && photos) {
      if (!['hook', 'end', 'advice'].includes(scene.kind)) turn += 1;
      image = photo != null ? Math.min(photo, photos - 1) : turn % photos;
    }
    const s: ReelScene = {
      ...card, start: n === 0 ? 0 : clock - CUT_LEAD, end: 0, image,
      captions: scene.kind === 'photo' ? captions(words, false) : [],
      ...(scene.kind === 'hook' ? { hook: say } : {}),
    };
    if (scene.kind === 'list') {
      const items = (scene.items || []).filter((i) => i.trim());
      let last = clock - 0.25;
      s.items = items;
      s.times = items.map((item, i) => {
        const even = clock + 0.3 + ((len - 0.8) * i) / items.length;
        last = Math.max(last + 0.25, saidAt(item, words) ?? even);
        return Math.min(last, clock + len);
      });
    }
    voice.push({ at: clock, len });
    clock += len + GAP;
    return s;
  });
  const duration = clock - GAP + TAIL;
  out.forEach((s, i) => { s.end = out[i + 1]?.start ?? duration; });
  return { scenes: out, voice, duration };
}
