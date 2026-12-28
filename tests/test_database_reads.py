"""The free database plan allows 50,000 reads a day; these keep the jobs small and never blind."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from pipeline.social import post_reel
from pipeline.storage import firebase_service as fs
from tests.fakes import FakeDB


def ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def feed(hours_old, stories):
    return mock.Mock(json=lambda: {"generated_at": ago(hours_old).replace("+00:00", "Z"), "daily_buzz": stories})


class RecentStories(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        for sid, h in (("new", 1), ("old", 40)):
            self.db.collection("daily_buzz").document(sid).set({"published_at": ago(h)})
        self.site = [{"story_id": "site", "published_at": ago(2)}]
        for target, value in (("get_firestore_client", mock.Mock(side_effect=lambda: self.db)),):
            p = mock.patch.object(fs, target, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(fs.os.path, "exists", return_value=False)      # no file from the last run
        p.start()
        self.addCleanup(p.stop)

    def ids(self, **kw):
        return [s["story_id"] for s in fs.get_recent_published_stories(limit=50, **kw)]

    def test_only_recent_stories_are_read(self):
        self.assertEqual(self.ids(), ["new"])

    def test_the_breaking_watch_uses_the_site_file(self):
        with mock.patch("requests.get", return_value=feed(1, self.site)):
            self.assertEqual(self.ids(from_site=True), ["site"])
        with mock.patch("requests.get", return_value=feed(9, self.site)):    # too old: ask the database
            self.assertEqual(self.ids(from_site=True), ["new"])

    def test_no_database_falls_back_then_stops(self):
        with mock.patch.object(fs, "get_firestore_client", side_effect=Exception("429 Quota exceeded.")):
            with mock.patch("requests.get", return_value=feed(1, self.site)):
                self.assertEqual(self.ids(), ["site"])
            with mock.patch("requests.get", return_value=feed(9, self.site)), self.assertRaises(RuntimeError):
                self.ids()


class PostedStories(unittest.TestCase):
    def test_old_posts_are_not_read(self):
        db = FakeDB()
        db.collection("social_posts").document("p1").set({"story_id": "a", "posted_at": ago(5)})
        db.collection("social_posts").document("p2").set({"story_id": "b", "posted_at": ago(24 * 30)})
        self.assertEqual(post_reel.posted_story_ids(db), {"p1", "a"})


if __name__ == "__main__":
    unittest.main()
