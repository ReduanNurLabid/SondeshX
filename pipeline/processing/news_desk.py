"""
AI news desk.

One Gemini call reads every fresh headline and does the work the keyword rules
could not: it groups reports of the same real-world event across outlets and
languages, judges how much each event matters to a mainstream reader in
Bangladesh, and recognises events the site has already published.

The final rank combines that judgement with two measurable signals: how many
independent outlets carry the event, and whether it appears in Google News
Bangladesh top stories.
"""
from typing import Dict, List, Optional
from urllib.parse import urlparse

import feedparser
import requests

from pipeline.config import (
    DEFAULT_HEADERS,
    DESK_MAX_ARTICLES,
    DESK_MIN_IMPORTANCE,
    INTEREST_CATEGORIES,
    RESERVED_TOPICS,
    TRENDING_SIGNAL_FEEDS,
)
from pipeline.models import RawArticle
from pipeline.processing.deduplicator import (
    ClusteredEvent,
    calculate_bcs_relevance,
    categorize_article,
    extract_canonical_entities,
    similar_headlines,
)
from pipeline.processing.event_check import check_events
from pipeline.processing.llm import generate_json
from pipeline.config import source_trust
from pipeline.processing.scoring import compute_time_decayed_score

# Editorial score (1-10) = the desk's importance judgement plus measurable signals.
BD_OUTLET_BONUS_PER_EXTRA = 0.25  # each additional Bangladeshi outlet carrying the event
BD_OUTLET_BONUS_CAP = 3           # ...counted up to three extra outlets (max +0.75)
TRENDING_BONUS = 0.5              # in Google News Bangladesh top stories
PUBLISHED_CONTEXT = 120           # published stories (about a day) shown to the desk for duplicate checks
FOREIGN_TOPIC_MIN_APPEAL = 6      # foreign tech, sport or entertainment needs this much interest here
MAX_SIGNAL_BONUS = 1.0            # signals can lift the desk's judgement by at most one point


def outlet_key(article: RawArticle) -> str:
    """Publisher identity by domain, so two sections of one paper count once."""
    host = urlparse(article.url).netloc.lower()
    for prefix in ("www.", "en.", "bangla.", "feeds."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    return host or article.source


def fetch_trending_titles(per_feed: int = 20) -> List[str]:
    """Headlines currently leading Google News Bangladesh. Empty list on failure."""
    titles: List[str] = []
    for url in TRENDING_SIGNAL_FEEDS:
        try:
            resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=8)
            if resp.status_code != 200:
                continue
            for entry in feedparser.parse(resp.content).entries[:per_feed]:
                title = (getattr(entry, "title", "") or "").strip()
                if title:
                    titles.append(title)
        except Exception as err:
            print(f"⚠️ Trending signal fetch failed ({url[:40]}...): {err}")
    return titles


def _build_prompt(articles: List[RawArticle], trending: List[str], published: List[dict]) -> str:
    article_lines = []
    for i, art in enumerate(articles, 1):
        summary = (art.summary_raw or "").strip()
        extra = f" | {summary[:140]}" if summary and summary != art.title else ""
        tier = source_trust(art.source)
        mark = " · unverified outlet" if tier == 3 else ""
        article_lines.append(f"[{i}] ({art.source}{mark}) {art.title}{extra}")

    trending_lines = [f"- {t}" for t in trending] or ["(none available)"]

    published_lines = []
    for i, story in enumerate(published, 1):
        buzz = story.get("daily_buzz") or {}
        score = story.get("desk_importance")
        tag = f" [score {score:g}]" if isinstance(score, (int, float)) else ""
        published_lines.append(f"P{i}{tag}: {(buzz.get('title_en') or '')[:90]} / {(buzz.get('title_bn') or '')[:90]}")
    if not published_lines:
        published_lines = ["(none)"]

    categories = ", ".join(INTEREST_CATEGORIES.keys())

    return f"""You are the news desk editor of a mainstream Bangladeshi news service. Readers come to learn quickly what matters in Bangladesh and the world right now.

ARTICLES (fresh reports from many outlets, in Bengali and English):
{chr(10).join(article_lines)}

TRENDING (headlines leading Google News Bangladesh right now):
{chr(10).join(trending_lines)}

PUBLISHED (stories already on our site in the last day):
{chr(10).join(published_lines)}

TASKS
1. Group ARTICLES into events. Two articles belong to the same event only when they report the same specific occurrence (same actors, same action, same time). The same topic is not the same event. Match across Bengali and English.
2. Leave out articles that are not news a mainstream reader needs: sports fixtures, routine league match reports, celebrity gossip and lifestyle items, product deals, reviews, rumours, buying guides, game tips, horoscopes, opinion columns, minor local incidents with no wider significance, and individual crimes or disputes that matter only to the people involved.
   Reports marked "unverified outlet" are less reliable: do not raise an event's importance because of them, and treat sensational claims that only they report with scepticism.
3. Score each event's importance from 1 to 10 for a general reader in Bangladesh. Use the whole scale; do not cluster everything around 6-8.
   10: a national turning point that will lead every outlet for days (election result, change of government, major disaster with many deaths).
   9: a decision or event that changes daily life for most Bangladeshis now (fuel or electricity price change, nationwide shutdown, budget, major court verdict on national politics).
   8: the day's leading national story: big policy decisions, major economic data, serious unrest, deadly incidents with national impact.
   7: important national news affecting many people: a sector-wide decision, a significant court ruling, a major outbreak update, a large protest.
   6: notable national news, or a world event of the first rank.
   5: ordinary national news worth knowing: a ministry announcement, a project update, a sizeable local incident; significant world, business or tech news.
   4: routine statements, ceremonies, meetings, minor local crime, most foreign news.
   3 or less: trivia, repetition, minor foreign items.
   Limits:
   - At most two events in this batch may score 8 or more, and only if they truly lead the national news today.
   - An event outside Bangladesh scores at most 6 unless it directly affects Bangladesh or Bangladeshis (migrant workers, trade, fuel and food prices, the region's security).
   - Sport: Bangladesh national team results in international matches score 6 (cricket especially, which most readers follow); records, series or tournament results, and hosting or selection decisions involving Bangladesh, score 7. Other sport scores 5 or 6 when millions of Bangladeshis follow it: finals, World Cup and Champions League knockouts, a title won, Argentina or Brazil in a tournament, a transfer, record, injury or retirement of a world star. Routine league matches score at most 4.
   - Technology, AI, gaming and science: many readers are young. Score 5 or 6 for news they would talk about: a new AI model or tool people can use, a major move, ban or lawsuit by a big company (OpenAI, Google, NVIDIA, Apple, Meta, SpaceX), new graphics cards, phones or consoles, the release, delay or price of a hugely popular game, an esports title, a space launch or landing, a real scientific discovery. 7 if it changes what people in Bangladesh can use or pay. Small company news, funding rounds, opinion and developer notes score at most 4.
   - Entertainment: score 5 or 6 for real news about artists, films, series or music that Bangladeshis widely know: a death, a court case, a major award, a record, a big release or concert, a ban. Relationships, outfits, social media posts and interviews score at most 3.
   - Statements, speeches, allegations, warnings or reactions by politicians and officials score at most 5, unless they announce an official decision or policy, or reveal significant new facts.
   - Being new, or appearing in TRENDING, does not by itself make an event more important. Judge the consequence for people, not the noise.
   - Score consistently with the PUBLISHED stories: their current scores are shown in brackets.
4. region: "national" if the event happens in Bangladesh or directly involves Bangladesh, otherwise "international".
5. category: one of {categories}. Use tech_innovation for technology, AI, gaming, science and space; pop_culture for film, television, music and other entertainment.
6. trending: true if the event matches a TRENDING headline.
7. published: the number (4 for P4, without the P) of a PUBLISHED story covering the same event, otherwise null. Mark it even if the wording differs or minor details were added; treat the event as new only for a major development (a death toll rising substantially, a new official decision, an arrest or verdict).
8. appeal: 1 to 10, how likely an ordinary Bangladeshi scrolling Facebook is to stop, watch a short video about this and share it.
   High: prices of food, fuel, electricity or gas; jobs and wages; exams, admissions and results; holidays; transport, roads and flights; weather and disasters; public safety; health risks such as dengue; major national politics; cricket and football stars; phones, AI tools and popular games; well-known films and artists.
   Low: ceremonial meetings, routine statements, technical policy, minor foreign news.
   5 or less, however useful: routine notices such as an extended deadline for tax returns, applications or registration, the day's dollar, gold or share price, a small price change, an official's instruction to keep prices stable.
   For technology, AI, gaming, science, space, sport and entertainment, judge appeal among Bangladeshis aged 16 to 30, wherever it happened. 7 to 9: new Nvidia graphics cards, a new ChatGPT or Gemini model, a new iPhone or PlayStation, GTA news, a Moon landing, Messi or Shah Rukh Khan. 5 or less: companies, games, people or products most of them have never heard of, and small updates.
   Judge appeal separately from importance: an important but dry story can have low appeal.

Go through all the articles, on every topic, not only the leading stories, and keep separate occurrences as separate events. Score each one honestly and include those below 5: never raise a score to make an event fit. Reviews, lists, "best of" articles, anniversaries, photo collections, how-tos, app or gadget tips, interviews, columns, odd stories and notices from small companies are not news: 3 or less, whatever the topic.

Return JSON only:
{{"events": [{{"articles": [1, 7], "importance": 8, "region": "national", "category": "governance_law", "trending": true, "published": null, "appeal": 7}}]}}

Each article number may appear in at most one event."""


def _known_story(members: List[RawArticle], published: List[dict], lead_only: bool = False) -> Optional[dict]:
    """Hard duplicate check the desk cannot miss: an article already cited by a published
    story (front pages without timestamps are scraped again every hour), or a headline
    nearly identical to a published headline or source headline.

    lead_only looks at the story's first source alone, the report it was written from.
    Later sources may have been added by mistake, so they are evidence, not proof."""
    urls = {a.url for a in members}
    titles = [a.title for a in members]
    for story in published:
        sources = [s for s in story.get("sources") or [] if isinstance(s, dict)]
        if lead_only:
            sources = sources[:1]
        if urls & {s.get("url") for s in sources}:
            return story
        buzz = story.get("daily_buzz") or {}
        known = [buzz.get("title_en"), buzz.get("title_bn")] + [s.get("title") for s in sources]
        for t in titles:
            for k in known:
                if similar_headlines(t or "", k or ""):
                    return story
    return None


def _candidate_stories(raw_match, members: List[RawArticle], published: List[dict]) -> List[dict]:
    """Published stories that may already cover the event: the desk's pick, then each member's own match."""
    found = []
    number = next(iter(_as_int_list(raw_match)), 0)     # 38 or "P38"
    if 1 <= number <= len(published):
        found.append(published[number - 1])
    for story in (_known_story([a], published) for a in members):
        if story is not None and not any(story is f for f in found):
            found.append(story)
    return found


def _as_int_list(value) -> List[int]:
    """Article numbers as ints, tolerating replies like ["[3]", "7"] or a bare number."""
    if not isinstance(value, list):
        value = [value]
    numbers = []
    for item in value:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            numbers.append(item)
        elif isinstance(item, (str, float)):
            digits = "".join(ch for ch in str(item).split(".")[0] if ch.isdigit())
            if digits:
                numbers.append(int(digits))
    return numbers


def _order_articles(articles: List[RawArticle]) -> List[RawArticle]:
    """Lead with the most trusted outlet, then the report with the fullest text.
    The lead article supplies the body the story is written from and is cited first."""
    def key(art: RawArticle):
        summary = art.summary_raw or ""
        richness = len(summary) if summary != art.title else 0
        return (source_trust(art.source), -richness)
    return sorted(articles, key=key)


def build_desk_events(
    candidates: List[RawArticle],
    published: List[dict],
) -> Optional[List[ClusteredEvent]]:
    """
    Returns ranked events, most important first, or None when the desk call
    fails so the caller can fall back to keyword clustering.
    Each event carries `desk` (the editor's judgement), `published_match`, and
    `match_confirmed`: whether that match is sure enough to add sources to the story.
    """
    articles = candidates[:DESK_MAX_ARTICLES]
    published = published[:PUBLISHED_CONTEXT]
    trending = fetch_trending_titles()

    try:
        reply = generate_json(_build_prompt(articles, trending, published), temperature=0.1)
    except Exception as err:
        print(f"⚠️ AI news desk unavailable: {err}")
        return None

    raw_events = reply.get("events") if isinstance(reply, dict) else None
    if not isinstance(raw_events, list) or not raw_events:
        print("⚠️ AI news desk returned no usable events.")
        return None

    picked = []  # (raw event, importance, members, candidate published stories)
    used: set = set()
    dropped = {"no valid article numbers": 0, "below importance threshold": 0,
               "only low-trust sources": 0, "single tier-2 source, minor": 0,
               "foreign, little interest here": 0}

    for raw in raw_events:
        if not isinstance(raw, dict):
            continue
        ids = []
        for n in _as_int_list(raw.get("articles") or raw.get("article_ids") or raw.get("ids")):
            if 1 <= n <= len(articles) and n not in used and n not in ids:
                ids.append(n)
        if not ids:
            dropped["no valid article numbers"] += 1
            continue
        used.update(ids)

        try:
            importance = max(1.0, min(10.0, float(raw.get("importance", 1))))
        except (TypeError, ValueError):
            importance = 1.0
        if importance < DESK_MIN_IMPORTANCE:
            dropped["below importance threshold"] += 1
            continue

        members = _order_articles([articles[n - 1] for n in ids])
        picked.append((raw, importance, members, _candidate_stories(raw.get("published"), members, published)))

    # The desk's numbers are often wrong, so nothing below uses a group before this check.
    checked_events = check_events([(members, stories) for _, _, members, stories in picked])

    events: List[ClusteredEvent] = []
    removed = 0
    for (raw, importance, grouped, stories), checked in zip(picked, checked_events):
        members = checked.members
        removed += len(grouped) - len(members)

        # Trust rules: a story needs at least one acceptable outlet behind it, and a
        # story carried by a single tier-2 outlet only must be important enough.
        best_tier = source_trust(members[0].source)
        if best_tier >= 3:
            dropped["only low-trust sources"] += 1
            continue
        trusted_outlets = {outlet_key(a) for a in members if source_trust(a.source) <= 2}
        if best_tier == 2 and len(trusted_outlets) == 1 and importance < 6:
            dropped["single tier-2 source, minor"] += 1
            continue
        try:
            appeal = max(1.0, min(10.0, float(raw.get("appeal", importance))))
        except (TypeError, ValueError):
            appeal = importance
        if (raw.get("category") in RESERVED_TOPICS and raw.get("region") == "international"
                and appeal < FOREIGN_TOPIC_MIN_APPEAL):
            dropped["foreign, little interest here"] += 1
            continue
        event = ClusteredEvent(members[0])
        event.articles = members

        combined = " ".join(f"{a.title} {a.summary_raw or ''}" for a in members)
        categories = categorize_article(combined, members[0].source, members[0].category_hint or "")
        desk_category = raw.get("category")
        if desk_category in INTEREST_CATEGORIES:
            categories = [desk_category] + [c for c in categories if c != desk_category]
        event.matched_categories = categories
        event.canonical_entities = extract_canonical_entities(combined)
        event.seed_entities = event.canonical_entities
        event.bcs_score = calculate_bcs_relevance(combined)
        event.region = "international" if raw.get("region") == "international" else "national"

        outlets = len({outlet_key(a) for a in members})
        # Only Bangladeshi outlets count as corroboration: several foreign feeds
        # repeating a foreign story says nothing about its weight for readers here.
        bd_outlets = len({outlet_key(a) for a in members
                          if (a.region or "national") == "national" and source_trust(a.source) <= 2})
        trending_hit = raw.get("trending") is True
        score = (
            importance
            + BD_OUTLET_BONUS_PER_EXTRA * min(max(bd_outlets - 1, 0), BD_OUTLET_BONUS_CAP)
            + (TRENDING_BONUS if trending_hit else 0.0)
        )
        # importance_score is the editorial score the site ranks and places by.
        event.importance_score = round(min(10.0, importance + MAX_SIGNAL_BONUS, score), 2)
        event.rank_score = compute_time_decayed_score(event.importance_score, members[0].published_at)
        event.desk = {"importance": importance, "bd_outlets": bd_outlets, "outlets": outlets,
                      "trending": trending_hit, "appeal": appeal}

        certain = _known_story(members, published, lead_only=True)
        if checked.checked:
            event.published_match = checked.published or certain
            event.match_confirmed = event.published_match is not None
        else:
            # Unchecked: still hold back a likely repeat, but only a sure match may gain sources.
            event.published_match = certain or (stories[0] if stories else None)
            event.match_confirmed = certain is not None
        events.append(event)

    print(f"   Desk returned {len(raw_events)} events; kept {len(events)}, dropped {dropped}.")
    if removed:
        print(f"   Event check removed {removed} reports of other events.")
    if not events:
        print(f"⚠️ AI news desk kept no events. First raw event: {str(raw_events[0])[:300]}")
        return None

    events.sort(key=lambda e: e.rank_score, reverse=True)
    return events
