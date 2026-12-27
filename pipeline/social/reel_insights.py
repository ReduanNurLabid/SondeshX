"""
Reads performance numbers for recent Reels from Facebook and stores them on each
social_posts document, so the dashboard can show which Reels worked.

    python -m pipeline.social.reel_insights              the last week's posts
    python -m pipeline.social.reel_insights --hours 48   only newer ones, then the winner alerts

Needs FB_PAGE_TOKEN with read_insights (and pages_read_engagement).
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

import requests
from firebase_admin import firestore

from pipeline.storage.firebase_service import get_firestore_client

GRAPH = "https://graph.facebook.com/v23.0"
DAYS_TRACKED = 7
METRICS = {
    "blue_reels_play_count": "plays",
    "fb_reels_total_plays": "total_plays",
    "post_video_likes_by_reaction_type": "reactions",
    "post_video_avg_time_watched": "avg_watch_ms",
    "post_video_social_actions": "interactions",
}


def fetch_insights(video_id: str, token: str) -> dict:
    out, errors = {}, []
    for metric, name in METRICS.items():
        r = requests.get(f"{GRAPH}/{video_id}/video_insights",
                         params={"metric": metric, "access_token": token}, timeout=30)
        if not r.ok:
            errors.append(f"{metric}: {r.json().get('error', {}).get('message', r.status_code)}")
            continue
        for row in r.json().get("data", []):
            values = row.get("values") or []
            if values:
                value = values[-1].get("value")
                out[name] = sum(value.values()) if isinstance(value, dict) else value
    # Comment count on the Reel (includes our own link comment).
    r = requests.get(f"{GRAPH}/{video_id}/comments", timeout=30,
                     params={"summary": "true", "limit": 0, "access_token": token})
    if r.ok:
        out["comments"] = (r.json().get("summary") or {}).get("total_count")
    if errors:
        out["errors"] = errors[:4]
    return out


def video_exists(video_id: str, token: str) -> bool:
    """False when the Reel was deleted or archived (Facebook no longer returns it)."""
    r = requests.get(f"{GRAPH}/{video_id}", params={"fields": "id", "access_token": token}, timeout=30)
    return r.ok


PHOTO_METRICS = {
    "post_total_media_view_unique": "reach",
    "post_media_view": "views",
    "post_clicks": "clicks",
    "post_reactions_by_type_total": "reactions",
}


def fetch_photo_insights(post_id: str, token: str) -> dict:
    out, errors = {}, []
    for metric, name in PHOTO_METRICS.items():
        r = requests.get(f"{GRAPH}/{post_id}/insights", params={"metric": metric, "access_token": token}, timeout=30)
        if not r.ok:
            errors.append(f"{metric}: {r.json().get('error', {}).get('message', r.status_code)}")
            continue
        for row in r.json().get("data", []):
            values = row.get("values") or []
            if values:
                value = values[-1].get("value")
                out[name] = sum(value.values()) if isinstance(value, dict) else value
    r = requests.get(f"{GRAPH}/{post_id}/comments", timeout=30,
                     params={"summary": "true", "limit": 0, "access_token": token})
    if r.ok:
        out["comments"] = (r.json().get("summary") or {}).get("total_count")
    if errors:
        out["errors"] = errors[:4]
    return out


def main():
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    token = os.environ["FB_PAGE_TOKEN"]
    db = get_firestore_client()
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=float, default=24 * DAYS_TRACKED)
    hours = parser.parse_args().hours
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    docs = db.collection("social_posts").where(filter=firestore.FieldFilter("posted_at", ">=", since)).stream()
    updated = 0
    for doc in docs:
        post = doc.to_dict()
        old = post.get("insights") or {}
        if old.get("status") == "removed":
            continue  # deleted or archived on the Page: nothing more to read
        if post.get("platform") == "facebook_photo" and post.get("post_id"):
            stats = fetch_photo_insights(post["post_id"], token)
        elif post.get("video_id"):
            stats = fetch_insights(post["video_id"], token)
        else:
            continue
        stats["checked_at"] = datetime.now(timezone.utc).isoformat()
        got_numbers = any(k in stats for k in ("plays", "total_plays", "reach", "views"))
        if not got_numbers and post.get("video_id") and not video_exists(post["video_id"], token):
            # Removed from the Page: keep the last numbers, mark it, stop checking it.
            doc.reference.set({"insights": {**old, "status": "removed", "checked_at": stats["checked_at"]}}, merge=True)
            print(f"{post.get('headline', '')[:50]} -> removed from the Page; last numbers kept")
            continue
        if not got_numbers and old:
            # Facebook gave no numbers this time: never wipe the ones we already have.
            stats = {**old, "errors": stats.get("errors"), "checked_at": stats["checked_at"]}
        doc.reference.set({"insights": stats}, merge=True)
        updated += 1
        summary = {k: stats.get(k) for k in ("plays", "total_plays", "reach", "clicks", "avg_watch_ms", "reactions", "comments") if k in stats}
        print(f"{post.get('headline', '')[:50]} -> {summary}")
        if stats.get("errors"):
            print(f"   missing: {stats['errors']}")
    print(f"Updated insights for {updated} Reels.")
    from pipeline.social import winners
    print(f"Winner alerts sent: {winners.run(db)}")


if __name__ == "__main__":
    main()
