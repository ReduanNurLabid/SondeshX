"""
Second look at the news desk's groups.

The desk sorts up to 160 numbered headlines in one call, and small models often
return the number of an unrelated article or story. This module re-reads only the
resulting groups, in one short call, and keeps the reports that describe the same
event. Labels carry the event number ("3-2"), so an answer that slips to another
event is recognised and ignored.
"""
from collections import namedtuple
from typing import Dict, List, Optional

from pipeline.models import RawArticle
from pipeline.processing.deduplicator import similar_headlines
from pipeline.processing.llm import generate_json

# members: the reports of one event. published: the story already covering it, if any.
# checked: False when the call gave no usable answer and only headline wording was compared.
CheckedEvent = namedtuple("CheckedEvent", "members published checked")


def _build_prompt(groups: Dict[int, tuple]) -> str:
    blocks = []
    for n, (members, stories) in groups.items():
        lines = [f"EVENT {n}"]
        for i, art in enumerate(members, 1):
            summary = (art.summary_raw or "").strip()
            extra = f" | {summary[:140]}" if summary and summary != art.title else ""
            lines.append(f"[{n}-{i}] {art.title}{extra}")
        for i, story in enumerate(stories, 1):
            buzz = story.get("daily_buzz") or {}
            lines.append(f"[{n}-P{i}] PUBLISHED: {(buzz.get('title_en') or '')[:120]} / {(buzz.get('title_bn') or '')[:120]}")
        blocks.append("\n".join(lines))

    return f"""You check the work of a news desk. Each EVENT below lists reports, in Bengali and English, that were sorted together automatically. Many were sorted wrongly.

{(chr(10) * 2).join(blocks)}

For every EVENT, split its items into groups. Items share a group only when they describe the same single occurrence: same place, same people, same action, same time.
- Bengali and English reports of one occurrence belong together, even if worded differently or with minor new details.
- The same topic, party, country or kind of incident is not enough: clashes in two different districts, or two different arrests, are separate groups.
- A long-running affair is many occurrences: a statement, an inspection, a protest and an analysis about one politician or one conflict are separate groups.
- Items marked PUBLISHED are stories already on our site. Sort them by the same rule; many of them match nothing.
- An item that matches no other is a group of its own. Put every label in exactly one group.

Return JSON only, with every EVENT:
{{"events": [{{"event": 3, "groups": [["3-1", "3-4", "3-P1"], ["3-2"], ["3-3"]]}}]}}"""


def _read_groups(n: int, raw_groups, members: List[RawArticle], stories: List[dict]) -> List[tuple]:
    """The reply for one event as (members, published story) pairs. Unknown and repeated labels are dropped."""
    by_label = {f"{n}-{i}": art for i, art in enumerate(members, 1)}
    by_story = {f"{n}-P{i}": story for i, story in enumerate(stories, 1)}
    groups = []
    for raw in raw_groups if isinstance(raw_groups, list) else []:
        labels = [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []
        found = [by_label.pop(x) for x in labels if x in by_label]
        if found:
            groups.append(([a for a in members if a in found], next((by_story[x] for x in labels if x in by_story), None)))
    return groups


def agreeing_headlines(members: List[RawArticle]) -> List[RawArticle]:
    """The largest set of reports whose headlines match one of them; the first report when none do."""
    return max(([a for a in members if a is seed or similar_headlines(seed.title, a.title)] for seed in members),
               key=len)


def check_events(events: List[tuple]) -> List[CheckedEvent]:
    """
    Takes (members, candidate published stories) per event, members in order of trust,
    and returns one CheckedEvent per event, in order. Uses at most one Gemini call.
    """
    groups = {n: (members, stories) for n, (members, stories) in enumerate(events, 1)
              if len(members) > 1 or stories}
    replies: Dict[int, object] = {}
    if groups:
        try:
            reply = generate_json(_build_prompt(groups), temperature=0.0)
            for entry in (reply.get("events") if isinstance(reply, dict) else None) or []:
                if isinstance(entry, dict) and isinstance(entry.get("event"), int):
                    replies[entry["event"]] = entry.get("groups")
        except Exception as err:
            print(f"⚠️ Event check unavailable, comparing headlines instead: {err}")

    results = []
    for n, (members, stories) in enumerate(events, 1):
        if n not in groups:
            results.append(CheckedEvent(members, None, True))
            continue
        found = _read_groups(n, replies.get(n), members, stories)
        if found:
            # The biggest group is what the desk was describing; on a tie, the most trusted report decides.
            kept, published = max(found, key=lambda g: (len(g[0]), -members.index(g[0][0])))
            results.append(CheckedEvent(kept, published, True))
        else:
            results.append(CheckedEvent(agreeing_headlines(members), None, False))
    return results
