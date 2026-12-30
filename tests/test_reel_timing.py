import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import requests

from pipeline.social import post_reel, reel_photos, reel_slot
from pipeline.social import telegram_clips as tgc
from tests.fakes import FakeDB, fake_change

CHAT = "42"


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


class Base(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.sent, self.jobs, self.uploads = [], [], []
        self.photos = {"http://photo/a", "http://photo/b"}     # photos that load
        env = {"TELEGRAM_CHAT_ID": CHAT, "TELEGRAM_BOT_TOKEN": "t", "IG_POSTING": "off"}

        def upload(path, caption):
            self.uploads.append(caption)
            return f"v{len(self.uploads)}"
        for p in (mock.patch.dict(os.environ, env),
                  mock.patch.object(reel_slot, "_change", fake_change),
                  mock.patch.object(tgc, "tg", side_effect=self.tg),
                  mock.patch.object(tgc, "dispatch", side_effect=self.jobs.append),
                  mock.patch.object(post_reel, "get_firestore_client", return_value=self.db),
                  mock.patch.object(post_reel, "reel_image", side_effect=lambda s: s.get("image")),
                  mock.patch.object(post_reel, "photo_usable", side_effect=lambda u: u in self.photos),
                  mock.patch.object(post_reel, "build_voiceover", return_value=("a", [], 26.0)),
                  mock.patch.object(post_reel, "render_video", side_effect=lambda *a, **k: self.while_rendering()),
                  mock.patch.object(post_reel, "mux"),
                  mock.patch("pipeline.social.scene_reel.render", side_effect=self.draw_scenes),
                  mock.patch.object(post_reel.os.path, "getsize", return_value=2048),
                  mock.patch.object(post_reel, "upload_reel", side_effect=upload),
                  mock.patch.object(post_reel, "comment_link", return_value=None),
                  mock.patch("pipeline.processing.llm.generate_json", side_effect=RuntimeError("no AI in tests")),
                  mock.patch("builtins.print")):
            p.start()
            self.addCleanup(p.stop)
        self.while_rendering = lambda: "video"

    def draw_scenes(self, db, story, *args, use_voice=True, **kwargs):
        self.while_rendering()
        story["_voice_used"] = use_voice
        return 36.0, {"design": "scenes"}

    def tg(self, method, **params):
        if method == "sendMessage":
            self.sent.append(params)
        return {"ok": True}

    def story(self, sid="a", importance=8.0, image="http://photo/a", category="governance_law", title=None):
        self.db.collection("daily_buzz").document(sid).set({
            "story_id": sid, "published_at": ago(30), "importance_score": importance, "social_appeal": 8,
            "primary_category": category, "region": "national", "fact_check": {"status": "passed"},
            "image": image, "daily_buzz": {"title_bn": title or f"খবর {sid}", "bullets_bn": ["এক", "দুই"]}})

    def slot(self, *extra):
        """A Reel slot, as the workflow runs it."""
        self.run_main("--min-gap-minutes", "45", *extra)

    def run_main(self, *args):
        with mock.patch.object(sys, "argv", ["post_reel", *args]):
            post_reel.main()

    def run_job(self):
        """The Reel job the Telegram job just started, as the workflow runs it."""
        job = self.jobs[-1]
        self.assertEqual((job["auto"], job["dry_run"]), ("true", "false"))
        self.run_main("--story-id", job["story_id"], "--held", *(["--no-voice"] if job["voice"] == "false" else []))

    def rec(self, **changes):
        ref = self.db.collection("admin_config").document("reel_slot")
        if changes:
            ref.set(changes, merge=True)
        return ref.get().to_dict() or {}

    def make_due(self):
        self.rec(due_at=ago(1))

    def tap(self, data):
        tgc.handle_callback(self.db, {"id": "1", "data": data, "message": {"message_id": 5, "chat": {"id": 42}}}, CHAT)

    def send_photo(self, caption=""):
        tgc.handle_message(self.db, {"message_id": 9, "chat": {"id": 42}, "caption": caption,
                                     "photo": [{"file_id": "f"}]}, CHAT)

    def reel_posted(self, minutes_ago, sid="old", **extra):
        self.db.collection("social_posts").document(sid).set(
            {"story_id": sid, "platform": "facebook_reel", "posted_at": ago(minutes_ago), "category": "x",
             "headline": "পুরনো", **extra})


class EditorTable(Base):
    def test_nothing_sent_posts_when_due(self):
        self.story()
        self.slot("--no-voice")
        self.assertEqual(self.uploads, [])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(tgc.start_due_reel(self.db))          # not due yet
        self.make_due()
        self.assertTrue(tgc.start_due_reel(self.db))
        self.assertEqual(self.jobs[-1]["voice"], "false")
        self.run_job()
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(self.rec()["status"], "posted")
        self.assertIn("a", self.db.data["social_posts"])

    def test_promises_to_send_waits_once_more_then_posts(self):
        self.story()
        self.slot()
        self.make_due()
        self.tap("w:a")
        self.assertFalse(tgc.start_due_reel(self.db))
        due = self.rec()["due_at"]
        self.assertGreater(due, ago(-19))
        self.tap("w:a")
        self.assertEqual(self.rec()["due_at"], due)            # only one extension
        self.make_due()
        self.assertTrue(tgc.start_due_reel(self.db))

    def test_photos_replace_the_automatic_reel(self):
        self.story()
        self.slot()
        self.tap("w:a")
        self.send_photo()
        self.assertEqual(self.rec()["status"], "cancelled")
        self.assertIn("telegram_clip", self.jobs[-1])
        self.assertFalse(tgc.start_due_reel(self.db))

    def test_preview_button_replaces_the_automatic_reel(self):
        self.story()
        self.slot()
        self.tap("m:a")
        self.assertEqual(self.rec()["status"], "cancelled")

    def test_rejected_story_is_never_picked_again(self):
        self.story()
        self.slot()
        self.tap("n:a")
        self.assertEqual(self.rec()["status"], "cancelled")
        self.story("b", importance=7, image="http://photo/b")
        self.slot()
        self.assertEqual(self.rec()["story_id"], "b")
        self.assertNotIn("a", [s["story_id"] for s in tgc.reel_candidates(self.db)])

    def test_message_has_the_time_and_all_buttons(self):
        self.story()
        self.slot()
        msg = self.sent[0]
        self.assertIn(tgc._clock_bn(self.rec()["due_at"]), msg["text"])
        taps = [b[0]["callback_data"] for b in msg["reply_markup"]["inline_keyboard"]]
        self.assertEqual(taps, ["w:a", "m:a", "n:a"])


class Safety(Base):
    def hold_and_start(self):
        self.story()
        self.slot()
        self.make_due()
        self.assertTrue(tgc.start_due_reel(self.db))

    def test_photos_during_rendering_stop_the_upload(self):
        self.hold_and_start()

        def editor_sends():
            self.send_photo("sondesh.web.app/story/" + "a" * 8 + "-0000-0000-0000-000000000000")
            return "video"
        sid = "a" * 8 + "-0000-0000-0000-000000000000"
        self.story(sid)
        self.rec(story_id=sid)
        self.jobs[-1]["story_id"] = sid
        self.while_rendering = editor_sends
        job = self.jobs[-1]
        self.run_main("--story-id", job["story_id"], "--held")
        self.assertEqual(self.uploads, [])

    def test_rejected_during_rendering(self):
        self.hold_and_start()
        self.while_rendering = lambda: self.tap("n:a") or "video"
        self.run_job()
        self.assertEqual(self.uploads, [])

    def test_two_jobs_post_once(self):
        self.hold_and_start()
        self.run_job()
        self.run_job()
        self.assertEqual(len(self.uploads), 1)

    def test_dropped_job_is_started_again(self):
        self.hold_and_start()
        self.assertFalse(tgc.start_due_reel(self.db))
        self.rec(claimed_at=ago(21))
        self.assertTrue(tgc.start_due_reel(self.db))
        self.assertEqual(len(self.jobs), 2)

    def test_failed_start_is_retried_then_given_up(self):
        self.story()
        self.slot()
        self.make_due()
        with mock.patch.object(tgc, "dispatch", side_effect=RuntimeError("GitHub down")):
            with self.assertRaises(RuntimeError):
                tgc.start_due_reel(self.db)
        self.assertEqual(self.rec()["status"], "waiting")
        self.rec(due_at=ago(61))
        self.assertFalse(tgc.start_due_reel(self.db))
        self.assertEqual(self.rec()["status"], "failed")
        self.assertIn("⚠️", self.sent[-1]["text"])

    def test_already_posted_by_the_editor(self):
        self.hold_and_start()
        self.db.collection("social_posts").document("tg_9").set({"story_id": "a", "posted_at": ago(1)})
        self.run_job()
        self.assertEqual(self.uploads, [])

    def test_photo_gone(self):
        self.hold_and_start()
        self.photos.clear()
        self.run_job()
        self.assertEqual((self.uploads, self.rec()["status"]), ([], "failed"))

    def test_facebook_failure_is_recorded(self):
        self.hold_and_start()
        err = requests.HTTPError(response=mock.Mock(status_code=500, text="x", json=lambda: {}))
        with mock.patch.object(post_reel, "upload_reel", side_effect=err), self.assertRaises(SystemExit):
            self.run_job()
        self.assertEqual(self.rec()["status"], "failed")

    def test_telegram_down_when_asking(self):
        self.story()
        with mock.patch.object(tgc, "tg", side_effect=tgc.TelegramUnavailable("down")):
            self.slot()
        self.make_due()
        self.assertTrue(tgc.start_due_reel(self.db))


    def test_telegram_down_when_asking_about_a_story_without_a_photo(self):
        self.story("a", importance=9, image=None)
        self.story("b", importance=7, image="http://photo/b")
        with mock.patch.object(tgc, "tg", side_effect=tgc.TelegramUnavailable("down")):
            self.slot()
        self.assertEqual(self.rec()["story_id"], "b")

    def test_photos_arriving_just_as_it_is_due_win(self):
        self.story()
        self.slot()
        self.tap("w:a")
        self.make_due()
        photo = {"update_id": 7, "message": {"message_id": 9, "chat": {"id": 42}, "photo": [{"file_id": "f"}]}}
        inbox = [[photo]]

        def tg(method, **params):
            return (inbox.pop() if inbox else []) if method == "getUpdates" else {"ok": True}
        with mock.patch.object(tgc, "tg", side_effect=tg), mock.patch.object(tgc, "AWAKE_SECONDS", 0), \
                mock.patch.object(tgc, "get_firestore_client", return_value=self.db), \
                mock.patch.object(tgc, "maybe_send_digest"):
            tgc.poll()
        self.assertEqual(self.rec()["status"], "cancelled")
        self.assertEqual([list(j)[0] for j in self.jobs], ["telegram_clip"])


class Slots(Base):
    def test_late_evening_story_posts_without_another_slot(self):
        self.story()
        self.slot()                     # the 22:00 slot; the Telegram job does the rest
        self.make_due()
        tgc.start_due_reel(self.db)
        self.run_job()
        self.assertEqual(len(self.uploads), 1)

    def test_hourly_slots_are_not_blocked_by_the_last_reel(self):
        self.reel_posted(32)            # 19:30, and it is now 20:02
        self.story()
        self.slot()
        self.assertEqual(self.rec()["status"], "waiting")

    def test_too_close_to_the_last_reel(self):
        self.reel_posted(10)
        self.story()
        self.slot()
        self.assertEqual(self.rec(), {})

    def test_editor_reel_pushes_the_automatic_one_back(self):
        self.story()
        self.slot()
        self.make_due()
        self.reel_posted(5)
        self.assertFalse(tgc.start_due_reel(self.db))
        self.reel_posted(46)
        self.assertTrue(tgc.start_due_reel(self.db))

    def test_no_photo_story_is_asked_about_but_the_next_one_takes_the_slot(self):
        self.story("a", importance=9, image=None)
        self.story("b", importance=7, image="http://photo/b")
        self.slot()
        self.assertEqual(self.rec()["story_id"], "b")
        self.assertEqual(len(self.sent), 2)

    def test_only_the_same_place_or_topic_waits_not_the_whole_section(self):
        self.reel_posted(120, hashtags=["#রাজনীতি", "#Governance", "#লালমনিরহাট"])
        self.story("a", title="লালমনিরহাটে আবার গুলি")
        self.story("b", importance=7, title="যশোরে সন্দেহভাজন আটক")
        for sid in "ab":
            self.db.data["daily_buzz"][sid]["tags"] = ["#Governance"]
        self.slot()
        self.assertEqual(self.rec()["story_id"], "b")

    def test_weak_and_routine_stories_leave_the_slot_empty(self):
        self.story("a", title="আয়কর রিটার্ন জমার সময় ৩১ জানুয়ারি পর্যন্ত বাড়াল এনবিআর")
        self.story("b", title="ডলারের দাম সামান্য বেড়েছে")
        self.story("c")
        self.db.data["daily_buzz"]["c"]["social_appeal"] = 7
        self.slot()
        self.assertEqual((self.rec(), self.sent, self.uploads), ({}, [], []))

    def test_everyday_news_is_not_a_routine_notice(self):
        for title in ("কালনা সেতু এলাকায় সংঘর্ষে নিহতের সংখ্যা বেড়ে ৭", "জ্বালানি তেলের দাম লিটারে ১০ টাকা বাড়ল",
                      "পেঁয়াজের দাম দ্বিগুণ", "শুল্ক ফাঁকির ৫০ কেজি সোনা জব্দ", "এইচএসসির ফল প্রকাশ"):
            self.assertFalse(post_reel.is_routine_notice({"daily_buzz": {"title_bn": title}}), title)

    def test_no_certain_photo_when_it_is_time_to_post(self):
        self.story()
        self.slot()
        self.make_due()
        self.assertTrue(tgc.start_due_reel(self.db))
        with mock.patch("pipeline.social.scene_reel.render", side_effect=reel_photos.NoPhoto("none")):
            self.run_job()
        self.assertEqual((self.uploads, self.rec()["status"]), ([], "failed"))
        self.assertIn("নিশ্চিত কোনো ছবি নেই", self.sent[-1]["text"])

    def test_no_photo_story_never_posts_alone_and_is_asked_once(self):
        self.story(image=None)
        self.slot()
        self.slot()
        self.assertEqual((self.rec(), self.uploads, len(self.sent)), ({}, [], 1))

    def test_next_slot_posts_a_story_the_telegram_job_missed(self):
        self.story()
        self.slot("--no-voice")
        self.rec(due_at=ago(38))
        self.slot()
        self.assertEqual(len(self.uploads), 1)
        self.assertIs(self.db.data["social_posts"]["a"]["voiced"], False)

    def test_editors_approved_clip_goes_first(self):
        self.story()
        self.db.collection("telegram_clips").document("c1").set({"clip_id": "c1", "status": "approved_slot"})
        with mock.patch.object(post_reel, "telegram_post") as post:
            self.slot()
        post.assert_called_once_with(self.db, "c1")

    def test_without_telegram_it_posts_at_once(self):
        self.story()
        with mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": ""}):
            self.slot()
        self.assertEqual(len(self.uploads), 1)

    def test_dry_run_asks_and_posts_nothing(self):
        self.story()
        self.slot("--dry-run")
        self.assertEqual((self.sent, self.uploads, self.rec()), ([], [], {}))


class RealTransaction(unittest.TestCase):
    """reel_slot._change through Firestore's own transaction wrapper."""

    def run_change(self, status):
        db = mock.MagicMock()
        tx = mock.MagicMock(_max_attempts=1, _read_only=False, _id=b"1", in_progress=False)
        db.transaction.return_value = tx
        ref = db.collection.return_value.document.return_value
        ref.get.return_value.to_dict.return_value = {"story_id": "a", "status": status}
        return reel_slot.start_posting(db, "a"), tx, ref

    def test_writes_inside_the_transaction(self):
        ok, tx, ref = self.run_change("claimed")
        self.assertTrue(ok)
        ref.get.assert_called_once_with(transaction=tx)
        tx.set.assert_called_once_with(ref, {"story_id": "a", "status": "posting"})

    def test_cancelled_is_left_alone(self):
        ok, tx, _ = self.run_change("cancelled")
        self.assertFalse(ok)
        tx.set.assert_not_called()


if __name__ == "__main__":
    unittest.main()
