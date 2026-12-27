import React, { useEffect, useMemo, useRef, useState } from 'react';
import { addDoc, collection, doc, onSnapshot } from 'firebase/firestore';
import { ChevronDown, ChevronUp, Clock, ImagePlus, Loader2, Play, Plus, Send, Sparkles, Square, Trash2, X } from 'lucide-react';
import { db } from '../../services/firebase';
import { CapsuleStory } from '../../types';
import { drawSceneReelFrame, ScenePhoto, SceneReel } from '../../services/reelSceneEngine';
import {
  draftScenes, EditScene, hasEnglish, isPlainCard, Lang, MAX_MIDDLE, SceneKind, sceneProblem, timeScenes, unknownFigures,
} from '../../services/reelSceneScript';
import { loadSafeCanvasImage } from '../../services/imageLoader';
import { cleanImage, MUSIC_START, musicFor, reelCandidates } from './ReelPreview';
import { DOC_BUDGET, draftCaption, field, label, LINK_LINES, MAX_PHOTOS, MOODS, shrinkAll, StudioRequests } from './StudioPublish';

/**
 * The scene Reel in the Studio: preview, edit every scene, choose photos and language, publish.
 * The preview is drawn by the same engine as the posted Reel (reelSceneEngine.ts). Scenes start
 * from the story's key points; "Write scenes with AI" asks the pipeline (studio_requests, status
 * scenes_wanted) for a fuller script and the photos other newspapers have of the event.
 * Publishing sends the scenes and photos exactly as they are here.
 */

const KINDS: [SceneKind, string][] = [
  ['photo', 'Photo with captions'], ['number', 'Big number'], ['statement', 'Statement'], ['list', 'List'], ['place', 'Place'], ['advice', 'Advice'],
];
const NAMES: Record<string, string> = { ...Object.fromEntries(KINDS), hook: 'Hook', end: 'Ending' };
const OUTLETS_EN: Record<string, string> = {
  'প্রথম আলো': 'Prothom Alo', 'প্রথম আলো রাজনীতি': 'Prothom Alo', ইত্তেফাক: 'The Daily Ittefaq', 'BBC News বাংলা': 'BBC News Bangla', 'DW বাংলা': 'DW Bangla',
};

interface Photo {
  src: string; // address, or the picture itself for an uploaded one
  own: boolean;
  credit: string;
  focus: number | null; // null: found automatically when the Reel is made
  image: HTMLImageElement | null;
  state: 'loading' | 'ok' | 'failed';
}

type Item = EditScene & { id: number };
let nextId = 1;
const withIds = (scenes: EditScene[]): Item[] => scenes.map((s) => ({ ...s, id: nextId++ }));

interface Props {
  stories: CapsuleStory[];
  initialStoryId?: string | null;
}

export const SceneStudio: React.FC<Props> = ({ stories, initialStoryId }) => {
  const candidates = useMemo(() => reelCandidates(stories, initialStoryId), [stories, initialStoryId]);
  const [storyId, setStoryId] = useState(initialStoryId || '');
  useEffect(() => { if (initialStoryId) setStoryId(initialStoryId); }, [initialStoryId]);
  const story = candidates.find((s) => s.story_id === storyId) || candidates[0];
  const [lang, setLang] = useState<Lang>('bn');
  const [scenes, setScenes] = useState<Item[]>([]);
  const [touched, setTouched] = useState(false);
  const [photos, setPhotos] = useState<Photo[]>([]);
  const [credit, setCredit] = useState('');
  const [voice, setVoice] = useState(true);
  const [music, setMusic] = useState('auto');
  const [customCaption, setCustomCaption] = useState<string | null>(null);
  const [platforms, setPlatforms] = useState({ facebook: true, instagram: true });
  const [ai, setAi] = useState<{ id: string; since: number } | null>(null);
  const [note, setNote] = useState('');
  const [sent, setSent] = useState(''); // what happened to the last publish, beside its buttons
  const [sentReel, setSentReel] = useState('');
  const [busy, setBusy] = useState(false);
  const [ready, setReady] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [now, setNow] = useState(1.6);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const logoRef = useRef<HTMLImageElement | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const stopRef = useRef<() => void>(() => undefined);
  const audioRef = useRef<{ ctx: AudioContext; track: string; buffer: AudioBuffer | null } | null>(null);
  const touchedRef = useRef(false);
  touchedRef.current = touched;

  const outlet = (name: string) => (lang === 'en' ? OUTLETS_EN[name] || name : name);
  const creditLine = (p: Photo) => {
    const name = p.own ? credit.trim() : outlet(p.credit);
    return name ? `${lang === 'en' ? 'Photo' : 'ছবি'}: ${name}` : '';
  };

  useEffect(() => {
    const logo = new Image();
    logo.onload = () => { logoRef.current = logo; setReady((r) => r); };
    logo.src = '/icon-512.png';
    Promise.all(['700 40px "Anek Bangla"', '800 40px "Anek Bangla"', '600 20px "Hind Siliguri"', '700 20px "Hind Siliguri"']
      .map((f) => document.fonts.load(f, 'বাংলা খবর News 21'))).catch(() => undefined).then(() => setReady(true));
    return () => { stopRef.current(); audioRef.current?.ctx.close().catch(() => undefined); };
  }, []);

  const addPhotos = (list: { src: string; own: boolean; credit: string }[], replace = false) => {
    const fresh: Photo[] = list.map((p) => ({ ...p, focus: null, image: null, state: 'loading' }));
    setPhotos((old) => {
      const kept = replace ? old.filter((p) => p.own) : old;
      return [...kept, ...fresh.filter((p) => !kept.some((k) => k.src === p.src))].slice(0, MAX_PHOTOS);
    });
    fresh.forEach((p) => {
      loadSafeCanvasImage(p.src).then((r) => r.image).catch(() => null).then((image) =>
        setPhotos((old) => old.map((o) => (o.src === p.src ? { ...o, image, state: image ? 'ok' : 'failed' } : o))));
    });
  };

  // A new story, or the other language, starts afresh from the story's own text.
  useEffect(() => {
    if (!story) return;
    const usable = lang === 'en' && !hasEnglish(story) ? 'bn' : lang;
    if (usable !== lang) { setLang(usable); return; }
    stopRef.current();
    setScenes(withIds(draftScenes(story, lang)));
    setTouched(false);
    setCustomCaption(null);
    setAi(null);
    setNote('');
    setSent('');
    setNow(1.6);
  }, [story?.story_id, lang]);
  useEffect(() => {
    if (!story) return;
    setPhotos([]);
    setCredit('');
    setMusic('auto');
    const url = story.image_url && !story.image_url.includes('unsplash.com') ? cleanImage(story.image_url) : '';
    if (url) addPhotos([{ src: url, own: false, credit: story.sources?.[0]?.name || '' }]);
  }, [story?.story_id]);

  // The AI's scenes arrive in the request we made for them.
  useEffect(() => {
    if (!ai) return;
    return onSnapshot(doc(db, 'studio_requests', ai.id), (snap) => {
      const r: any = snap.data();
      if (r?.status === 'scenes_failed') {
        setAi(null);
        setNote(`The AI could not write the scenes: ${r.error || 'unknown reason'}. Your scenes are unchanged.`);
      } else if (r?.status === 'scenes_ready') {
        setAi(null);
        if (touchedRef.current && !window.confirm('The AI\'s scenes are ready. Replace the scenes you edited?')) return;
        setScenes(withIds(r.scenes || []));
        setTouched(false);
        addPhotos((r.reel_photos || []).map((p: any) => ({ src: p.url, own: false, credit: p.credit || '' })), true);
        setNote(r.written ? 'New scenes from the AI. Check them before publishing.'
          : 'The AI had no usable script for this story, so these are its key points.');
      }
    }, (err) => { setAi(null); setNote(`Could not follow the request: ${err.message}`); });
  }, [ai?.id]);

  const usablePhotos = photos.filter((p) => p.state === 'ok' && p.image);
  const timed = useMemo(() => timeScenes(scenes, usablePhotos.length, voice), [scenes, usablePhotos.length, voice]);
  const reel: SceneReel = {
    language: lang, scenes: timed.scenes, duration: timed.duration, logo: logoRef.current,
    photos: usablePhotos.map((p): ScenePhoto => ({ image: p.image!, credit: creditLine(p), usable: p.own ? 1 : 0.91, focus: p.focus ?? 0.5 })),
  };
  const reelRef = useRef(reel);
  reelRef.current = reel;

  const draw = (t: number) => {
    const c = canvasRef.current?.getContext('2d');
    if (c && reelRef.current.scenes.length) drawSceneReelFrame(c, reelRef.current, t);
  };
  useEffect(() => { if (!playing) draw(Math.min(now, timed.duration - 0.05)); });

  const show = (i: number) => {
    stopRef.current();
    const s = timed.scenes[i];
    if (s) setNow(Math.min(s.end - 0.05, s.start + Math.max(0.9, (s.end - s.start) * 0.7)));
  };

  const play = async () => {
    if (!story) return;
    const track = musicFor({ ...story, _music_mood: music === 'auto' ? undefined : music } as any);
    const ctx = audioRef.current?.ctx || new AudioContext();
    if (audioRef.current?.track !== track) {
      const buffer = await fetch(track).then((r) => r.arrayBuffer()).then((d) => ctx.decodeAudioData(d)).catch(() => null);
      audioRef.current = { ctx, track, buffer };
    }
    await ctx.resume();
    const t0 = ctx.currentTime + 0.1;
    const end = reelRef.current.duration;
    let bed: AudioBufferSourceNode | null = null;
    if (audioRef.current?.buffer) {
      bed = ctx.createBufferSource();
      const gain = ctx.createGain();
      bed.buffer = audioRef.current.buffer;
      bed.loop = true;
      bed.connect(gain).connect(ctx.destination);
      gain.gain.setValueAtTime(0.5, t0);
      if (voice) for (const v of timed.voice) {
        gain.gain.setTargetAtTime(0.14, t0 + v.at, 0.03);
        gain.gain.setTargetAtTime(0.5, t0 + v.at + v.len, 0.15);
      }
      gain.gain.setTargetAtTime(0.0001, t0 + end - 1, 0.3);
      bed.start(t0, MUSIC_START[track] ?? 0);
    }
    let raf = 0;
    const stop = () => {
      cancelAnimationFrame(raf);
      try { bed?.stop(); } catch { /* already stopped */ }
      stopRef.current = () => undefined;
      setPlaying(false);
    };
    const tick = () => {
      const t = Math.max(0, ctx.currentTime - t0);
      if (t >= end) return stop();
      draw(t);
      setNow(t);
      raf = requestAnimationFrame(tick);
    };
    stopRef.current();
    stopRef.current = stop;
    setPlaying(true);
    raf = requestAnimationFrame(tick);
  };

  const change = (next: Item[]) => { stopRef.current(); setScenes(next); setTouched(true); };
  const patch = (id: number, p: Partial<EditScene>) => change(scenes.map((s) => (s.id === id ? { ...s, ...p } : s)));
  const move = (i: number, dir: -1 | 1) => {
    const j = i + dir;
    if (j < 1 || j > scenes.length - 2) return;
    const next = [...scenes];
    [next[i], next[j]] = [next[j], next[i]];
    change(next);
  };
  const removePhoto = (src: string) => {
    const at = usablePhotos.findIndex((p) => p.src === src);
    setPhotos(photos.filter((p) => p.src !== src));
    // Scenes that asked for this photo go back to taking turns; later photos move up one.
    if (at >= 0) setScenes(scenes.map((s) => (s.photo == null ? s : { ...s, photo: s.photo === at ? undefined : s.photo > at ? s.photo - 1 : s.photo })));
  };

  const addFiles = async (list: FileList | null) => {
    if (!list?.length) return;
    try {
      setBusy(true);
      const used = photos.filter((p) => p.own).reduce((n, p) => n + p.src.length, 0);
      const files = Array.from(list).filter((f) => f.type.startsWith('image/')).slice(0, MAX_PHOTOS - photos.length);
      const srcs = await shrinkAll(files, DOC_BUDGET - used);
      addPhotos(srcs.map((src) => ({ src, own: true, credit: '' })));
    } catch (err: any) {
      setNote(err?.message || 'Could not read the photos.');
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const askAi = async () => {
    try {
      const ref = await addDoc(collection(db, 'studio_requests'), {
        task: 'scenes', status: 'scenes_wanted', story_id: story.story_id, story_title: story.daily_buzz.title_bn, lang,
        created_at: new Date().toISOString(),
      });
      setNote('');
      setAi({ id: ref.id, since: Date.now() });
    } catch (err: any) {
      setNote(`Could not ask for scenes: ${err?.message || err}`);
    }
  };

  const problems = scenes.map(sceneProblem);
  const loading = photos.some((p) => p.state === 'loading');
  const chosen = (['facebook', 'instagram'] as const).filter((k) => platforms[k]);
  const blocked = problems.some(Boolean) || !chosen.length || loading || busy;

  const publish = async (mode: 'now' | 'slot') => {
    const title = lang === 'en' ? story.daily_buzz.title_en : story.daily_buzz.title_bn;
    const doubts = [...new Set(scenes.flatMap((s) => unknownFigures(s, story)))];
    const same = JSON.stringify([story.story_id, scenes, usablePhotos.map((p) => p.src.slice(-200)), lang]);
    if (!window.confirm([
      sentReel === same ? 'You have already sent this Reel. Send it again?' : '',
      `${mode === 'now' ? 'Post now' : 'Post at the next Reel slot'} to ${chosen.join(' + ')}?`,
      `${lang === 'en' ? 'English' : 'বাংলা'}, about ${Math.round(timed.duration)} seconds, ${usablePhotos.length} photo(s), ${voice ? 'voiced' : 'music only'}. It posts without another preview.`,
      doubts.length ? `Not in the story: ${doubts.join(', ')}. Are these figures right?` : '', title,
    ].filter(Boolean).join('\n\n'))) return;
    try {
      setBusy(true);
      const uploads = usablePhotos.filter((p) => p.own).map((p) => p.src);
      await addDoc(collection(db, 'studio_requests'), {
        design: 'scenes', lang, story_id: story.story_id, story_title: title, mode,
        scenes: scenes.map(({ id: _id, ...s }) => JSON.parse(JSON.stringify({ ...s, ...(s.items ? { items: s.items.filter((i) => i.trim()) } : {}) }))),
        reel_photos: usablePhotos.map((p) => ({
          ...(p.own ? { upload: uploads.indexOf(p.src) } : { url: p.src, credit: outlet(p.credit) }), focus: p.focus,
        })),
        photos: uploads, photo_count: usablePhotos.length, credit: credit.trim(), voice,
        edits: { music }, caption: customCaption?.trim() || '', platforms: chosen, status: 'queued', created_at: new Date().toISOString(),
      });
      setSentReel(same);
      setSent(mode === 'now' ? 'Sent. It is made and posted within about 10 minutes; progress shows below and on Telegram.'
        : 'Sent. It posts at the next Reel slot; progress shows below and on Telegram.');
    } catch (err: any) {
      setSent(`Could not send: ${err?.message || err}`);
    } finally {
      setBusy(false);
    }
  };

  if (!story) return null;
  const current = timed.scenes.findIndex((s) => now >= s.start && now < s.end);
  const speaking = voice && timed.voice.some((v) => now >= v.at && now < v.at + v.len);
  const small = 'font-sans text-xs text-on-surface-variant';
  const iconButton = 'p-1.5 text-primary cursor-pointer disabled:opacity-30 disabled:cursor-default';
  const input = (s: Item, key: 'number' | 'label' | 'text' | 'who' | 'title' | 'place' | 'area' | 'plate', name: string, max = 80) => (
    <label className={`${label} flex-1 min-w-[9rem]`}>{name}
      <input value={(s[key] as string) || ''} maxLength={max} className={field}
        onChange={(e) => patch(s.id, { [key]: e.target.value, ...(key === 'number' ? { dots: undefined } : {}) })} />
    </label>
  );

  return (
    <div className="flex flex-col md:flex-row gap-4 md:gap-6">
      <div className="shrink-0 md:sticky md:top-4 self-start" style={{ width: 270 }}>
        <div className="relative">
          <canvas ref={canvasRef} width={1080} height={1920} style={{ width: 270, height: 480 }} className="bg-primary block" />
          {playing && speaking && (
            <span className="absolute bottom-2 left-2 bg-secondary text-on-secondary font-sans text-[10px] font-bold px-2 py-0.5 rounded">Voice</span>
          )}
        </div>
        <input type="range" min={0} max={timed.duration} step={0.05} value={Math.min(now, timed.duration)} aria-label="Position in the Reel"
          onChange={(e) => { stopRef.current(); setNow(parseFloat(e.target.value)); }} className="w-full mt-2" />
        <div className="flex items-center gap-3">
          <button onClick={() => (playing ? stopRef.current() : play())} disabled={!ready || loading}
            className="flex items-center gap-1.5 bg-primary text-background px-4 py-2 font-sans text-xs font-bold cursor-pointer disabled:opacity-50">
            {playing ? <Square className="w-4 h-4" /> : <Play className="w-4 h-4" />} {playing ? 'Stop' : loading ? 'Loading photos' : 'Play preview'}
          </button>
          <span className="font-mono text-xs text-on-surface-variant">{now.toFixed(1)} / {timed.duration.toFixed(1)} s</span>
        </div>
        <p className={`${small} mt-2`}>
          The voice is recorded when the Reel is made, so the final length can differ by a few seconds.
          {(timed.duration < 30 || timed.duration > 45) && <span className="block text-red-700 mt-1">
            {timed.duration < 30 ? 'Shorter' : 'Longer'} than the 30 to 45 seconds you aim for.</span>}
        </p>
      </div>

      <div className="flex-1 min-w-0 space-y-4">
        <label className={label}>Story
          <select value={story.story_id} onChange={(e) => {
            if (!touched || window.confirm('Leave this story? Your edited scenes will be lost.')) setStoryId(e.target.value);
          }} className={field}>
            {candidates.map((s) => <option key={s.story_id} value={s.story_id}>{s.daily_buzz.title_bn}</option>)}
          </select>
        </label>
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex border border-primary" role="group" aria-label="Language">
            {(['bn', 'en'] as const).map((l) => (
              <button key={l} disabled={l === 'en' && !hasEnglish(story)} aria-pressed={lang === l}
                onClick={() => { if (l !== lang && (!touched || window.confirm('Change the language? Your edited scenes will be lost.'))) setLang(l); }}
                className={`px-4 py-1.5 font-sans text-xs font-bold cursor-pointer disabled:opacity-40 disabled:cursor-default ${lang === l ? 'bg-primary text-background' : 'text-primary'}`}>
                {l === 'bn' ? 'বাংলা' : 'English'}
              </button>
            ))}
          </div>
          <button onClick={askAi} disabled={!!ai}
            className="flex items-center gap-1.5 border border-primary px-4 py-1.5 font-sans text-xs font-bold text-primary cursor-pointer disabled:opacity-60">
            {ai ? <Loader2 className="w-4 h-4 animate-spin" /> : <Sparkles className="w-4 h-4" />} {ai ? 'Writing scenes' : 'Write scenes with AI'}
          </button>
          {ai && <span className={small}>Up to 6 minutes. You can keep editing.</span>}
        </div>
        {note && <p className="font-sans text-xs text-primary" role="status">{note}</p>}

        <section>
          <span className={label}>Photos (up to 4; scenes take turns with them)</span>
          <div className="flex flex-wrap gap-3 mt-1">
            {photos.map((p) => (
              <div key={p.src.slice(-80)} className="w-24">
                <div className="relative w-24 h-24 border border-primary/30 overflow-hidden bg-surface-container-high">
                  {p.image && <img src={p.image.src} alt="" className="w-full h-full object-cover" style={{ objectPosition: `${(p.focus ?? 0.5) * 100}% 50%` }} />}
                  {p.state === 'loading' && <Loader2 className="w-4 h-4 animate-spin absolute inset-0 m-auto text-primary" />}
                  {p.state === 'failed' && <span className="absolute inset-0 p-1 font-sans text-[10px] text-red-700">Could not open; will not be used</span>}
                  <button onClick={() => removePhoto(p.src)} aria-label="Remove photo" className="absolute top-0 right-0 bg-black/70 text-white p-1 cursor-pointer"><X className="w-3.5 h-3.5" /></button>
                </div>
                <span className={`${small} block truncate text-[11px]`}>{usablePhotos.includes(p) ? `${usablePhotos.indexOf(p) + 1}. ` : ''}{p.own ? 'Yours' : outlet(p.credit) || 'Newspaper'}</span>
                {p.state === 'ok' && (
                  <label className={`${small} text-[10px]`}>Focus, left to right
                    <input type="range" min={0} max={1} step={0.02} value={p.focus ?? 0.5} className="w-full"
                      onChange={(e) => setPhotos(photos.map((o) => (o.src === p.src ? { ...o, focus: parseFloat(e.target.value) } : o)))} />
                  </label>
                )}
              </div>
            ))}
            {photos.length < MAX_PHOTOS && (
              <button onClick={() => fileRef.current?.click()} disabled={busy}
                className="w-24 h-24 border border-dashed border-primary/50 flex flex-col items-center justify-center gap-1 text-primary font-sans text-xs cursor-pointer disabled:opacity-50">
                <ImagePlus className="w-5 h-5" /> Add photo
              </button>
            )}
            <input ref={fileRef} type="file" accept="image/*" multiple hidden onChange={(e) => addFiles(e.target.files)} />
          </div>
          {photos.some((p) => p.own) && (
            <input value={credit} onChange={(e) => setCredit(e.target.value)} maxLength={60} placeholder="Who took your photos? Shown on screen" className={`${field} font-sans text-xs mt-2`} />
          )}
        </section>

        <section>
          <span className={label}>Scenes</span>
          <ol className="mt-1 border-t border-primary/20">
            {scenes.map((s, i) => {
              const fixed = s.kind === 'hook' || s.kind === 'end';
              const doubts = unknownFigures(s, story);
              return (
                <li key={s.id} className={`border-b border-primary/20 py-3 pl-3 border-l-4 ${i === current ? 'border-l-secondary' : 'border-l-transparent'}`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <button onClick={() => show(i)} className="font-mono text-xs text-primary underline cursor-pointer" title="Show this scene">
                      {timed.scenes[i]?.start.toFixed(1)} s
                    </button>
                    {fixed ? <span className="font-sans text-xs font-bold text-primary">{NAMES[s.kind]}</span> : (
                      <select value={s.kind} aria-label="Kind of scene" onChange={(e) => patch(s.id, { kind: e.target.value as SceneKind })}
                        className="border border-primary/30 bg-background px-2 py-1 font-sans text-xs font-bold text-primary">
                        {KINDS.map(([k, n]) => <option key={k} value={k}>{n}</option>)}
                      </select>
                    )}
                    {!fixed && s.kind !== 'advice' && usablePhotos.length > 1 && !isPlainCard(s) && !s.dots && (
                      <select value={s.photo ?? ''} aria-label="Photo for this scene" onChange={(e) => patch(s.id, { photo: e.target.value === '' ? undefined : Number(e.target.value) })}
                        className="border border-primary/30 bg-background px-2 py-1 font-sans text-xs text-primary">
                        <option value="">Photo: takes turns</option>
                        {usablePhotos.map((_, n) => <option key={n} value={n}>Photo {n + 1}</option>)}
                      </select>
                    )}
                    {!fixed && (
                      <span className="ml-auto flex">
                        <button className={iconButton} disabled={i <= 1} onClick={() => move(i, -1)} aria-label="Move scene up"><ChevronUp className="w-4 h-4" /></button>
                        <button className={iconButton} disabled={i >= scenes.length - 2} onClick={() => move(i, 1)} aria-label="Move scene down"><ChevronDown className="w-4 h-4" /></button>
                        <button className={iconButton} disabled={scenes.length <= 3} onClick={() => change(scenes.filter((x) => x.id !== s.id))} aria-label="Remove scene"><Trash2 className="w-4 h-4" /></button>
                      </span>
                    )}
                  </div>
                  <label className={`${label} mt-2`}>{s.kind === 'hook' ? 'Shown big and spoken first' : 'The voice says'}
                    <textarea value={s.say} rows={2} maxLength={s.kind === 'hook' ? 90 : 400} onFocus={() => show(i)} onChange={(e) => patch(s.id, { say: e.target.value })} className={field} />
                  </label>
                  <div className="flex flex-wrap gap-3 mt-2 empty:hidden">
                    {s.kind === 'number' && <>{input(s, 'number', 'Number', 12)}{input(s, 'label', 'What it counts', 60)}</>}
                    {s.kind === 'statement' && <>{input(s, 'text', 'Text on screen', 160)}{input(s, 'who', 'Who said it', 60)}</>}
                    {s.kind === 'place' && <>{input(s, 'place', 'Place', 40)}{input(s, 'area', 'District or country (optional)', 40)}</>}
                    {s.kind === 'advice' && <>{input(s, 'title', 'Title', 50)}{input(s, 'text', 'Text', 90)}</>}
                    {s.kind === 'end' && <>{input(s, 'title', 'Text on screen', 90)}{input(s, 'plate', 'Green label', 40)}</>}
                    {s.kind === 'list' && <>
                      {input(s, 'title', 'Title', 50)}
                      <label className={`${label} w-full`}>Items, one per line (up to 4)
                        <textarea rows={3} value={(s.items || []).join('\n')} className={field}
                          onChange={(e) => patch(s.id, { items: e.target.value.split('\n').slice(0, 4) })} />
                      </label>
                    </>}
                  </div>
                  {s.kind === 'statement' && (
                    <label className={`${small} flex items-center gap-2 mt-2`}>
                      <input type="checkbox" checked={!!s.quoted} onChange={(e) => patch(s.id, { quoted: e.target.checked })} /> These are their exact words (adds a quotation mark)
                    </label>
                  )}
                  {isPlainCard(s) && <p className={`${small} mt-1`}>No photo here, so nobody pictured is taken for the {s.kind === 'statement' ? 'speaker' : 'victims or those responsible'}.</p>}
                  {problems[i] && <p className="font-sans text-xs text-red-700 mt-1">{problems[i]}</p>}
                  {!problems[i] && doubts.length > 0 && <p className="font-sans text-xs text-red-700 mt-1">Not in the story: {doubts.join(', ')}. Check before publishing.</p>}
                </li>
              );
            })}
          </ol>
          <button disabled={scenes.length - 2 >= MAX_MIDDLE}
            onClick={() => change([...scenes.slice(0, -1), ...withIds([{ kind: 'photo', say: '' }]), scenes[scenes.length - 1]])}
            className="flex items-center gap-1.5 mt-2 font-sans text-xs font-bold text-primary cursor-pointer disabled:opacity-40"><Plus className="w-4 h-4" /> Add scene</button>
        </section>

        <div className="flex flex-wrap items-end gap-4">
          <label className="flex items-center gap-2 font-sans text-xs text-primary cursor-pointer">
            <input type="checkbox" checked={voice} onChange={(e) => { stopRef.current(); setVoice(e.target.checked); }} /> Voiceover (off: music only)
          </label>
          <label className={label}>Music
            <select value={music} onChange={(e) => { stopRef.current(); setMusic(e.target.value); }} className={`${field} font-sans text-xs`}>
              {MOODS.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
            </select>
          </label>
        </div>

        <section>
          <label className="flex items-center gap-2 font-sans text-xs text-primary cursor-pointer">
            <input type="checkbox" checked={customCaption !== null}
              onChange={(e) => setCustomCaption(e.target.checked ? draftCaption(story, null, lang) : null)} /> Write my own caption (off: automatic)
          </label>
          {customCaption !== null && <>
            <textarea value={customCaption} onChange={(e) => setCustomCaption(e.target.value)} rows={8} aria-label="Caption" className={`${field} font-sans text-xs`} />
            <p className={`${small} mt-1`}>Keep “{LINK_LINES[lang]}” for Facebook; Instagram swaps it. Music and photo credits are added automatically.</p>
          </>}
        </section>

        <div className="flex flex-wrap items-center gap-4 font-sans text-xs text-primary">
          {(['facebook', 'instagram'] as const).map((p) => (
            <label key={p} className="flex items-center gap-1.5 cursor-pointer">
              <input type="checkbox" checked={platforms[p]} onChange={(e) => setPlatforms({ ...platforms, [p]: e.target.checked })} /> {p === 'facebook' ? 'Facebook' : 'Instagram'}
            </label>
          ))}
          <button onClick={() => publish('now')} disabled={blocked}
            className="flex items-center gap-1.5 bg-secondary text-on-secondary px-4 py-2 text-xs font-bold cursor-pointer disabled:opacity-50">
            {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Send className="w-4 h-4" />} Publish now
          </button>
          <button onClick={() => publish('slot')} disabled={blocked}
            className="flex items-center gap-1.5 border border-primary px-4 py-2 text-xs font-bold cursor-pointer disabled:opacity-50"><Clock className="w-4 h-4" /> Next slot</button>
        </div>
        {problems.some(Boolean) && <p className="font-sans text-xs text-red-700">Finish scene {problems.findIndex(Boolean) + 1} before publishing.</p>}
        {sent && <p className="font-sans text-xs font-bold text-primary" role="status">{sent}</p>}
        <StudioRequests />
      </div>
    </div>
  );
};
