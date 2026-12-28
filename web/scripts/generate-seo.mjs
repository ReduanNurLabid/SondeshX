// Runs after `vite build`. Reads the latest published stories from Firestore and writes,
// into dist/:
//   story/<id>/index.html  a page per story with its own title, description, share image,
//                          NewsArticle structured data and the story text in the HTML
//   index.html             the latest headlines and section links, readable without JavaScript
//   section/<slug>/        a page per section
//   sitemap.xml            every story page, for search engines
//   news-sitemap.xml       stories from the last 48 hours, for Google News
//   feed.xml               RSS feed of the latest stories
// If Firestore cannot be reached the build still succeeds with a home-only sitemap.
import { access, mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SITE_URL = 'https://sondesh.web.app';
const SITE_NAME = 'সন্দেশ এক্সপ্রেস';
const PROJECT = 'dorpon-a99a6';
const MAX_STORIES = 600;   // read once a day, so corrected or removed stories of the last week are seen
const HOURLY_STORIES = 200; // read in the other runs; older pages come from the archive file
const FULL_HOUR_UTC = 20;
const FEED_STORIES = 200;  // stories in the front-page feed, which every visitor downloads
const MAX_ARCHIVE = 5000;  // older stories keep their page; they come from the archive file, not from Firestore
const MAX_WIRES = 60;      // hourly wire items in the snapshot
const NEWS_WINDOW_HOURS = 48;

// Same slugs as SECTIONS in src/utils/seo.ts; the last part lists older category names.
const SECTIONS = [
  ['politics', 'শাসনব্যবস্থা ও রাজনীতি', ['governance_law', 'governance', 'law', 'politics']],
  ['economy', 'অর্থনীতি ও বাণিজ্য', ['economy_business', 'macroeconomy_banking', 'economy', 'macroeconomy', 'trade_forex']],
  ['world', 'আন্তর্জাতিক ও কূটনীতি', ['world_diplomacy', 'international_diplomacy', 'diplomacy', 'geopolitics', 'world']],
  ['technology', 'প্রযুক্তি ও এআই', ['tech_innovation', 'tech_infrastructure', 'technology', 'ai']],
  ['environment', 'পরিবেশ ও জলবায়ু', ['climate_environment', 'climate_delta', 'environment', 'climate']],
  ['society', 'সমাজ ও শিক্ষা', ['society_education', 'education', 'society', 'health']],
  ['sports', 'খেলাধুলা', ['sports_fitness', 'sports']],
  ['entertainment', 'বিনোদন', ['pop_culture', 'culture', 'entertainment']],
].map(([slug, name, keys]) => ({ slug, name, keys, url: `${SITE_URL}/section/${slug}/` }));
const sectionOf = (s) => {
  const c = String(s.primary_category || '').toLowerCase().replace(/ /g, '_');
  return SECTIONS.find((x) => x.keys.includes(c)) || null;
};

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const dist = path.join(root, 'dist');

// ---------- Firestore REST (the collection is publicly readable) ----------
function fromValue(v) {
  if (!v || typeof v !== 'object') return null;
  if ('stringValue' in v) return v.stringValue;
  if ('integerValue' in v) return Number(v.integerValue);
  if ('doubleValue' in v) return v.doubleValue;
  if ('booleanValue' in v) return v.booleanValue;
  if ('timestampValue' in v) return v.timestampValue;
  if ('nullValue' in v) return null;
  if ('arrayValue' in v) return (v.arrayValue.values || []).map(fromValue);
  if ('mapValue' in v) return fromFields(v.mapValue.fields || {});
  return null;
}
function fromFields(fields) {
  const out = {};
  for (const [k, v] of Object.entries(fields)) out[k] = fromValue(v);
  return out;
}

const DOCS_BASE = `https://firestore.googleapis.com/v1/projects/${PROJECT}/databases/(default)/documents`;

async function queryLatest(collectionId, max) {
  const body = {
    structuredQuery: {
      from: [{ collectionId }],
      orderBy: [{ field: { fieldPath: 'published_at' }, direction: 'DESCENDING' }],
      limit: max,
    },
  };
  const res = await fetch(`${DOCS_BASE}:runQuery`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`Firestore query on ${collectionId} failed: HTTP ${res.status}`);
  const rows = await res.json();
  return rows.filter((r) => r.document).map((r) => ({ id: r.document.name.split('/').pop(), ...fromFields(r.document.fields || {}) }));
}

async function listAll(collectionId) {
  const res = await fetch(`${DOCS_BASE}/${collectionId}?pageSize=50`);
  if (!res.ok) return [];
  const json = await res.json();
  return (json.documents || []).map((d) => ({ id: d.name.split('/').pop(), ...fromFields(d.fields || {}) }));
}

async function fetchStories(max) {
  return (await queryLatest('daily_buzz', max))
    .filter((s) => s.is_active !== false && s.daily_buzz && (s.daily_buzz.title_bn || s.daily_buzz.title_en));
}

// ---------- archive ----------
// SEO_ARCHIVE names a file kept between runs. Without it, only the latest MAX_STORIES have pages.
// SEO_BOOTSTRAP=1 fills it once from Firestore (MAX_ARCHIVE reads of the 50,000 allowed a day).
const KEEP = ['title_bn', 'title_en', 'lead_bn', 'lead_en', 'summary_bn', 'summary_en', 'bullets_bn', 'bullets_en', 'details_bn', 'details_en'];
const slim = (s) => ({
  id: s.id, published_at: s.published_at, primary_category: s.primary_category, tags: s.tags, image_url: s.image_url,
  sources: (s.sources || []).filter(Boolean).map(({ name, url }) => ({ name, url })),
  daily_buzz: Object.fromEntries(KEEP.filter((k) => s.daily_buzz?.[k]).map((k) => [k, s.daily_buzz[k]])),
});
const time = (s) => new Date(s.published_at).getTime() || 0;

async function withArchive(latest) {
  const file = process.env.SEO_ARCHIVE;
  if (!file) return latest;
  let old = null;
  try {
    old = JSON.parse(await readFile(file, 'utf8'));
  } catch {
    if (process.env.SEO_BOOTSTRAP !== '1') {
      console.warn('[seo] no story archive; only the latest stories have pages this time');
      return latest;
    }
  }
  // Firestore is right about everything as new as its oldest story, removals included.
  const oldest = Math.min(...latest.map(time));
  const ids = new Set(latest.map((s) => s.id));
  const all = latest.concat((old || []).filter((s) => !ids.has(s.id) && time(s) < oldest)).sort((a, b) => time(b) - time(a)).slice(0, MAX_ARCHIVE);
  await mkdir(path.dirname(file), { recursive: true });
  await writeFile(file, JSON.stringify(all.map(slim)));
  return all;
}

// ---------- helpers ----------
const esc = (s) =>
  String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
const trimTo = (s, n) => {
  const t = String(s ?? '').replace(/\s+/g, ' ').trim();
  return t.length <= n ? t : t.slice(0, n - 1).trimEnd() + '…';
};
const storyUrl = (id) => `${SITE_URL}/story/${encodeURIComponent(id)}/`;
const isoDate = (s) => {
  const d = new Date(s);
  return isNaN(d.getTime()) ? null : d.toISOString();
};
const toJsonLd = (obj) => JSON.stringify(obj).replace(/</g, '\\u003c');

function storyFields(s) {
  const b = s.daily_buzz || {};
  const headline = b.title_bn || b.title_en || '';
  const lead = b.lead_bn || b.summary_bn || b.lead_en || b.summary_en || '';
  const bullets = (b.bullets_bn && b.bullets_bn.length ? b.bullets_bn : b.bullets_en) || [];
  const details = b.details_bn || b.details_en || '';
  const published = isoDate(s.published_at) || new Date().toISOString();
  const image = s.image_url || `${SITE_URL}/og-image.png`;
  const sources = (s.sources || []).filter((x) => x && x.url);
  return { headline, lead, bullets, details, published, image, sources, headlineEn: b.title_en || '' };
}

function buildHead(s) {
  const f = storyFields(s);
  const url = storyUrl(s.id);
  const desc = trimTo(f.lead, 160);
  const title = `${trimTo(f.headline, 90)} | ${SITE_NAME}`;
  const article = {
    '@context': 'https://schema.org',
    '@type': 'NewsArticle',
    headline: trimTo(f.headline, 110),
    alternativeHeadline: f.headlineEn || undefined,
    description: desc,
    image: [f.image],
    datePublished: f.published,
    dateModified: f.published,
    inLanguage: 'bn',
    mainEntityOfPage: url,
    url,
    articleSection: sectionOf(s)?.name,
    keywords: (s.tags || []).map((t) => String(t).replace(/^#/, '')).join(', ') || undefined,
    author: { '@type': 'Organization', name: SITE_NAME, url: `${SITE_URL}/` },
    publisher: {
      '@type': 'NewsMediaOrganization',
      '@id': `${SITE_URL}/#organization`,
      name: SITE_NAME,
      logo: { '@type': 'ImageObject', url: `${SITE_URL}/icon-512.png`, width: 512, height: 512 },
    },
    isBasedOn: f.sources.map((src) => src.url),
  };
  const section = sectionOf(s);
  const crumbs = breadcrumbs([[SITE_NAME, `${SITE_URL}/`], ...(section ? [[section.name, section.url]] : []), [trimTo(f.headline, 110), url]]);
  return `<title>${esc(title)}</title>
    <meta name="description" content="${esc(desc)}" />
    <link rel="canonical" href="${esc(url)}" />
    <meta property="og:type" content="article" />
    <meta property="og:url" content="${esc(url)}" />
    <meta property="og:title" content="${esc(trimTo(f.headline, 110))}" />
    <meta property="og:description" content="${esc(desc)}" />
    <meta property="og:image" content="${esc(f.image)}" />
    <meta property="og:image:alt" content="${esc(trimTo(f.headline, 110))}" />
    <meta property="article:published_time" content="${esc(f.published)}" />
    <meta property="article:section" content="${esc(section?.name || '')}" />
    <meta name="twitter:card" content="summary_large_image" />
    <meta name="twitter:title" content="${esc(trimTo(f.headline, 110))}" />
    <meta name="twitter:description" content="${esc(desc)}" />
    <meta name="twitter:image" content="${esc(f.image)}" />
    <script type="application/ld+json">${toJsonLd(article)}</script>
    <script type="application/ld+json">${toJsonLd(crumbs)}</script>`;
}

const breadcrumbs = (items) => ({
  '@context': 'https://schema.org',
  '@type': 'BreadcrumbList',
  itemListElement: items.map(([name, item], i) => ({ '@type': 'ListItem', position: i + 1, name, item })),
});

// ---------- lists: front page and sections ----------
const WRAP = "max-width:760px;margin:0 auto;padding:24px 16px;font-family:'Hind Siliguri',sans-serif;line-height:1.7";
const sectionLinks = () => `<nav><p>${SECTIONS.map((x) => `<a href="/section/${x.slug}/">${x.name}</a>`).join(' · ')}</p></nav>`;
const headlineList = (stories) =>
  `<ul>${stories.map((s) => {
    const f = storyFields(s);
    return `<li><h2 style="font-size:1.1rem;margin:12px 0 2px"><a href="/story/${encodeURIComponent(s.id)}/">${esc(f.headline)}</a></h2><p style="margin:0">${esc(trimTo(f.lead, 200))}</p></li>`;
  }).join('')}</ul>`;
const listPage = (h1, stories) => `<main style="${WRAP}">
      <p><a href="/"><img src="/brand/logo.svg" alt="${SITE_NAME}" width="230" height="80" /></a></p>
      <h1>${esc(h1)}</h1>
      ${sectionLinks()}
      ${headlineList(stories)}
      <p><a href="/about/">আমাদের সম্পর্কে</a> · <a href="/privacy/">গোপনীয়তা নীতি</a></p>
      <p><a href="https://www.facebook.com/profile.php?id=61595710502691" rel="me noopener">ফেসবুক</a> · <a href="https://www.instagram.com/sondeshxpress/" rel="me noopener">ইনস্টাগ্রাম</a> · <a href="https://www.youtube.com/@SondeshExpress" rel="me noopener">ইউটিউব</a> · <a href="https://www.tiktok.com/@sondeshexpress" rel="me noopener">টিকটক</a></p>
    </main>`;

function sectionHead(x) {
  const title = `${x.name}: সর্বশেষ খবর | ${SITE_NAME}`;
  const desc = `${x.name} বিভাগের সর্বশেষ খবর এক মিনিটের সারাংশে, মূল প্রতিবেদনের লিংকসহ। প্রতি ঘণ্টায় হালনাগাদ।`;
  const og = (k, v) => `<meta property="og:${k}" content="${esc(v)}" />`;
  return `<title>${esc(title)}</title>
    <meta name="description" content="${esc(desc)}" />
    <link rel="canonical" href="${x.url}" />
    ${og('type', 'website')}${og('url', x.url)}${og('title', title)}${og('description', desc)}${og('image', `${SITE_URL}/og-image.png`)}
    <meta name="twitter:card" content="summary_large_image" />
    <script type="application/ld+json">${toJsonLd(breadcrumbs([[SITE_NAME, `${SITE_URL}/`], [x.name, x.url]]))}</script>`;
}

// Readable story text inside #root: search engines and link previews see it at once,
// and React replaces it with the full app as soon as the script loads.
// `related` are older stories of the same section, so a page stays the same from one build to the next.
function buildBody(s, related) {
  const f = storyFields(s);
  const bullets = f.bullets.map((b) => `<li>${esc(b)}</li>`).join('');
  const sources = f.sources
    .map((src) => `<li><a href="${esc(src.url)}" rel="noopener nofollow">${esc(src.name || src.url)}</a></li>`)
    .join('');
  const section = sectionOf(s);
  return `<article style="max-width:720px;margin:0 auto;padding:24px 16px;font-family:'Hind Siliguri',sans-serif;line-height:1.7">
      <p><a href="/">${SITE_NAME}</a>${section ? ` › <a href="/section/${section.slug}/">${section.name}</a>` : ''}</p>
      <h1>${esc(f.headline)}</h1>
      <p><time datetime="${esc(f.published)}">${esc(new Date(f.published).toLocaleString('bn-BD', { timeZone: 'Asia/Dhaka' }))}</time></p>
      <p>${esc(f.lead)}</p>
      ${bullets ? `<ul>${bullets}</ul>` : ''}
      ${f.details ? `<p>${esc(f.details)}</p>` : ''}
      ${sources ? `<h2>সূত্র</h2><ul>${sources}</ul>` : ''}
      ${related.length ? `<h2>আরও খবর</h2><ul>${related.map((r) => `<li><a href="/story/${encodeURIComponent(r.id)}/">${esc(storyFields(r).headline)}</a></li>`).join('')}</ul>` : ''}
    </article>`;
}

function sitemap(stories) {
  const urls = [`<url><loc>${SITE_URL}/</loc><changefreq>hourly</changefreq><priority>1.0</priority></url>`]
    .concat(SECTIONS.map((x) => `<url><loc>${x.url}</loc><changefreq>hourly</changefreq></url>`), `<url><loc>${SITE_URL}/about/</loc></url>`)
    .concat(stories.map((s) => `<url><loc>${esc(storyUrl(s.id))}</loc><lastmod>${storyFields(s).published}</lastmod></url>`));
  return `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls.join('\n')}\n</urlset>\n`;
}

function newsSitemap(stories) {
  const cutoff = Date.now() - NEWS_WINDOW_HOURS * 3600 * 1000;
  const recent = stories.filter((s) => new Date(storyFields(s).published).getTime() >= cutoff).slice(0, 1000);
  const items = recent.map((s) => {
    const f = storyFields(s);
    return `<url><loc>${esc(storyUrl(s.id))}</loc><news:news><news:publication><news:name>${SITE_NAME}</news:name><news:language>bn</news:language></news:publication><news:publication_date>${f.published}</news:publication_date><news:title>${esc(trimTo(f.headline, 110))}</news:title></news:news></url>`;
  });
  return `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">\n${items.join('\n')}\n</urlset>\n`;
}

function rss(stories) {
  const items = stories.slice(0, 50).map((s) => {
    const f = storyFields(s);
    return `<item><title>${esc(f.headline)}</title><link>${esc(storyUrl(s.id))}</link><guid isPermaLink="true">${esc(storyUrl(s.id))}</guid><pubDate>${new Date(f.published).toUTCString()}</pubDate><description>${esc(f.lead)}</description></item>`;
  });
  return `<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel><title>${SITE_NAME}</title><link>${SITE_URL}/</link><description>এক মিনিটে বাংলাদেশ ও বিশ্বের খবর</description><language>bn</language>\n${items.join('\n')}\n</channel></rss>\n`;
}

// ---------- main ----------
const template = await readFile(path.join(dist, 'index.html'), 'utf8');
const headRe = /<!-- SEO-HEAD-START[\s\S]*?<!-- SEO-HEAD-END -->/;
if (!headRe.test(template)) throw new Error('dist/index.html is missing the SEO-HEAD markers');

// Without stories the build must fail: deploying it would delete every story page
// and break the links in Facebook posts. A failed build leaves the live site as it is.
let stories = [];
try {
  const file = process.env.SEO_ARCHIVE;
  const kept = file && await access(file).then(() => true, () => false);
  const full = !kept || new Date().getUTCHours() === FULL_HOUR_UTC;
  stories = await fetchStories(file && process.env.SEO_BOOTSTRAP === '1' ? MAX_ARCHIVE : full ? MAX_STORIES : HOURLY_STORIES);
} catch (err) {
  console.error(`[seo] ${err.message}`);
}
if (stories.length === 0 && process.env.SEO_ALLOW_EMPTY !== '1') {
  console.error('[seo] No stories could be read from Firestore; refusing to build an empty site.');
  process.exit(1);
}

// Public site data snapshot: readers load this file instead of querying Firestore,
// so visits cost no database reads (the free plan allows 50,000 reads a day).
const wires = stories.slice(0, MAX_WIRES); // hourly_buzz holds the same stories as daily_buzz
const [affairs, bcs] = await Promise.all([
  listAll('current_affairs_published'),
  listAll('bcs_pro_published'),
]);
await mkdir(path.join(dist, 'data'), { recursive: true });
await writeFile(path.join(dist, 'data', 'site-feed.json'), JSON.stringify({
  generated_at: new Date().toISOString(),
  daily_buzz: stories.slice(0, FEED_STORIES),
  hourly_buzz: wires,
  current_affairs: [...affairs, ...bcs],
}));

const pages = await withArchive(stories);
const inSection = new Map(SECTIONS.map((x) => [x.slug, pages.filter((s) => sectionOf(s) === x)]));
const place = new Map([...inSection.values()].flatMap((list) => list.map((s, i) => [s.id, list.slice(i + 1, i + 5)])));

for (const s of pages) {
  const html = template
    .replace(headRe, () => buildHead(s))
    .replace('<html lang="bn">', '<html lang="bn">')
    .replace('<div id="root"></div>', () => `<div id="root">${buildBody(s, place.get(s.id) || [])}</div>`);
  const dir = path.join(dist, 'story', s.id);
  await mkdir(dir, { recursive: true });
  await writeFile(path.join(dir, 'index.html'), html);
}

for (const x of SECTIONS) {
  const dir = path.join(dist, 'section', x.slug);
  await mkdir(dir, { recursive: true });
  await writeFile(path.join(dir, 'index.html'), template
    .replace(headRe, () => sectionHead(x))
    .replace('<div id="root"></div>', () => `<div id="root">${listPage(`${x.name}: সর্বশেষ খবর`, inSection.get(x.slug).slice(0, 40))}</div>`));
}
// Last: the pages above are made from the empty template.
await writeFile(path.join(dist, 'index.html'), template
  .replace('<div id="root"></div>', () => `<div id="root">${listPage('এক মিনিটে বাংলাদেশ ও বিশ্বের খবর', stories.slice(0, 40))}</div>`));

await writeFile(path.join(dist, 'sitemap.xml'), sitemap(pages));
await writeFile(path.join(dist, 'news-sitemap.xml'), newsSitemap(pages));
await writeFile(path.join(dist, 'feed.xml'), rss(stories));
console.log(`[seo] wrote ${pages.length} story pages, ${SECTIONS.length} section pages, sitemap.xml, news-sitemap.xml, feed.xml, data/site-feed.json (${wires.length} wires, ${affairs.length + bcs.length} dossier docs)`);
