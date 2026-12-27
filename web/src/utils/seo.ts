import { CapsuleStory, Language } from '../types';

// Public address of the site. Change here (and in index.html / scripts/generate-seo.mjs)
// when a custom domain is connected.
export const SITE_URL = 'https://sondesh.web.app';

const SITE_NAME_BN = 'সন্দেশ এক্সপ্রেস';
const SITE_NAME_EN = 'Sondesh Express';
const HOME_TITLE_BN = 'সন্দেশ এক্সপ্রেস — এক মিনিটে বাংলাদেশ ও বিশ্বের খবর';
const HOME_TITLE_EN = 'Sondesh Express — Bangladesh and world news in a minute';
const HOME_DESC_BN =
  'বাংলাদেশ ও বিশ্বের দিনের গুরুত্বপূর্ণ খবর, এক মিনিটের সারাংশে। দেশের শীর্ষ সংবাদমাধ্যমের প্রতিবেদন থেকে এআইয়ের লেখা, মূল প্রতিবেদনের সঙ্গে মিলিয়ে যাচাই করা, প্রতি ঘণ্টায় হালনাগাদ।';
const HOME_DESC_EN =
  "The day's news from Bangladesh and the world in one-minute summaries, written by AI from leading outlets, checked against the original reports and updated every hour.";

/** Clean, shareable address of one story. */
export function storyPath(storyId: string): string {
  return `/story/${encodeURIComponent(storyId)}/`;
}

export function storyUrl(storyId: string): string {
  return `${SITE_URL}${storyPath(storyId)}`;
}

/** Story id from a /story/<id>/ address, or null. */
export function storyIdFromPath(pathname: string): string | null {
  const m = pathname.match(/^\/story\/([^/]+)\/?$/);
  return m ? decodeURIComponent(m[1]) : null;
}

/** Our pages elsewhere. The same list is in index.html (sameAs), about/, privacy/ and generate-seo.mjs. */
export const SOCIAL = [
  { id: 'facebook', en: 'Facebook', bn: 'ফেসবুক', url: 'https://www.facebook.com/profile.php?id=61595710502691' },
  { id: 'instagram', en: 'Instagram', bn: 'ইনস্টাগ্রাম', url: 'https://www.instagram.com/sondeshxpress/' },
  { id: 'youtube', en: 'YouTube', bn: 'ইউটিউব', url: 'https://www.youtube.com/@SondeshExpress' },
  { id: 'tiktok', en: 'TikTok', bn: 'টিকটক', url: 'https://www.tiktok.com/@sondeshexpress' },
] as const;

/** Sections with their own address, /section/<slug>/. generate-seo.mjs writes the same pages. */
export const SECTIONS: Record<string, { slug: string; bn: string; en: string }> = {
  governance_law: { slug: 'politics', bn: 'শাসনব্যবস্থা ও রাজনীতি', en: 'Governance & politics' },
  economy_business: { slug: 'economy', bn: 'অর্থনীতি ও বাণিজ্য', en: 'Economy & business' },
  world_diplomacy: { slug: 'world', bn: 'আন্তর্জাতিক ও কূটনীতি', en: 'World & diplomacy' },
  tech_innovation: { slug: 'technology', bn: 'প্রযুক্তি ও এআই', en: 'Technology & AI' },
  climate_environment: { slug: 'environment', bn: 'পরিবেশ ও জলবায়ু', en: 'Environment & climate' },
  society_education: { slug: 'society', bn: 'সমাজ ও শিক্ষা', en: 'Society & education' },
  sports_fitness: { slug: 'sports', bn: 'খেলাধুলা', en: 'Sports' },
  pop_culture: { slug: 'entertainment', bn: 'বিনোদন', en: 'Entertainment' },
};

export const sectionPath = (section: string): string =>
  SECTIONS[section] ? `/section/${SECTIONS[section].slug}/` : '/';

/** Section key from a /section/<slug>/ address; 'all' for anything else. */
export function sectionFromPath(pathname: string): string {
  const slug = pathname.match(/^\/section\/([^/]+)\/?$/)?.[1];
  return Object.keys(SECTIONS).find((k) => SECTIONS[k].slug === slug) || 'all';
}

function setMeta(attr: 'name' | 'property', key: string, value: string) {
  let el = document.head.querySelector<HTMLMetaElement>(`meta[${attr}="${key}"]`);
  if (!el) {
    el = document.createElement('meta');
    el.setAttribute(attr, key);
    document.head.appendChild(el);
  }
  el.setAttribute('content', value);
}

function setCanonical(href: string) {
  let el = document.head.querySelector<HTMLLinkElement>('link[rel="canonical"]');
  if (!el) {
    el = document.createElement('link');
    el.rel = 'canonical';
    document.head.appendChild(el);
  }
  el.href = href;
}

function trimTo(text: string, max: number): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  return clean.length <= max ? clean : clean.slice(0, max - 1).trimEnd() + '…';
}

/**
 * Keeps the document title, description, canonical and share tags in step with
 * what the reader sees: the open story, or the front page.
 */
export function applyPageMeta(story: CapsuleStory | null, language: Language, section = 'all') {
  if (typeof document === 'undefined') return;
  const isBn = language === 'bn';
  document.documentElement.lang = isBn ? 'bn' : 'en';

  if (!story) {
    const s = SECTIONS[section];
    const title = !s ? (isBn ? HOME_TITLE_BN : HOME_TITLE_EN) : isBn ? `${s.bn}: সর্বশেষ খবর | ${SITE_NAME_BN}` : `${s.en}: latest news | ${SITE_NAME_EN}`;
    const desc = !s
      ? isBn ? HOME_DESC_BN : HOME_DESC_EN
      : isBn ? `${s.bn} বিভাগের সর্বশেষ খবর এক মিনিটের সারাংশে, মূল প্রতিবেদনের লিংকসহ। প্রতি ঘণ্টায় হালনাগাদ।` : `The latest ${s.en.toLowerCase()} news in one-minute summaries with links to the original reports, updated every hour.`;
    const url = `${SITE_URL}${sectionPath(section)}`;
    document.title = title;
    setMeta('name', 'description', desc);
    setCanonical(url);
    setMeta('property', 'og:type', 'website');
    setMeta('property', 'og:url', url);
    setMeta('property', 'og:title', title);
    setMeta('property', 'og:description', desc);
    setMeta('property', 'og:image', `${SITE_URL}/og-image.png`);
    setMeta('name', 'twitter:title', title);
    setMeta('name', 'twitter:description', desc);
    setMeta('name', 'twitter:image', `${SITE_URL}/og-image.png`);
    return;
  }

  const buzz = story.daily_buzz;
  const headline = (isBn ? buzz.title_bn || buzz.title_en : buzz.title_en || buzz.title_bn) || '';
  const lead =
    (isBn ? buzz.lead_bn || buzz.summary_bn || buzz.lead_en : buzz.lead_en || buzz.summary_en || buzz.lead_bn) || '';
  const title = `${trimTo(headline, 90)} | ${isBn ? SITE_NAME_BN : SITE_NAME_EN}`;
  const desc = trimTo(lead, 160);
  const url = storyUrl(story.story_id);
  const image = story.image_url || `${SITE_URL}/og-image.png`;

  document.title = title;
  setMeta('name', 'description', desc);
  setCanonical(url);
  setMeta('property', 'og:type', 'article');
  setMeta('property', 'og:url', url);
  setMeta('property', 'og:title', headline);
  setMeta('property', 'og:description', desc);
  setMeta('property', 'og:image', image);
  setMeta('name', 'twitter:title', headline);
  setMeta('name', 'twitter:description', desc);
  setMeta('name', 'twitter:image', image);
}
