import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import cv2
import numpy as np

from pipeline.models import DailyBuzzItem
from pipeline.processing.fact_check import _apply_issues
from pipeline.social import post_reel, reel_opening as ro, shot_finder as sf
from tests import test_reel_timing as timing
from tests.fakes import FakeDB


def story(title="উখিয়ায় আশ্রয়শিবিরে আগুন", beats=("আগুনে ছাই", "আশ্রয়শিবির", "১২০ বসতি"), **buzz):
    return {"story_id": "s1", "daily_buzz": {"title_bn": title, "hook_bn": title, "bullets_bn": [],
                                             "beats_bn": list(beats) if beats else None, **buzz}}


def scene(w=1600, h=1150, seed=1):
    """A busy picture with no face in it."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (h // 40, w // 40, 3), dtype=np.uint8)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


class Sizes(unittest.TestCase):
    def shots(self, h):
        return sf.find_shots(scene(int(h * 1.6), h))

    def test_large_photo_gets_full_screen_close_ups(self):
        r = self.shots(1150)
        self.assertEqual((r["size"], r["frame_height"]), ("large", 1920))
        self.assertTrue(r["shots"])

    def test_medium_photo_gets_wider_close_ups(self):
        r = self.shots(800)
        self.assertEqual((r["size"], r["frame_height"]), ("medium", 1280))
        self.assertTrue(r["shots"])

    def test_small_photo_gets_none(self):
        self.assertEqual(self.shots(400)["shots"], [])

    def test_boxes_stay_inside_the_photo(self):
        for h in (650, 800, 1150, 2000):
            for wide in (0.7, 1.0, 1.6, 2.5):
                img = scene(int(h * wide), h)
                r = sf.find_shots(img)
                for b in r["shots"]:
                    self.assertGreaterEqual(min(b["x"], b["y"]), 0)
                    self.assertLessEqual(b["x"] + b["w"], img.shape[1] + 0.01)
                    self.assertLessEqual(b["y"] + b["h"], r["usable_height"] + 1)
                self.assertTrue(0 <= r["focus"] <= 1)


class LogoBar(unittest.TestCase):
    def test_bar_is_cut_off(self):
        img = scene(1200, 800)
        img[720:] = (90, 30, 10)
        self.assertTrue(700 <= sf.usable_rows(img) <= 722, sf.usable_rows(img))

    def test_plain_background_is_not_a_bar(self):
        img = np.full((800, 1200, 3), 255, np.uint8)
        img[200:500, 400:800] = scene(400, 300)
        self.assertEqual(sf.usable_rows(img), 728)


class Bystanders(unittest.TestCase):
    def test_never_cuts_to_a_second_face(self):
        faces = [(300.0, 200.0, 200.0, 260.0), (1100.0, 220.0, 190.0, 250.0)]
        with mock.patch.object(sf, "find_faces", return_value=faces):
            r = sf.find_shots(scene(1600, 1150))
        self.assertEqual(len(r["shots"]), 2)
        for b in r["shots"]:
            self.assertTrue(b["x"] <= 300 and b["x"] + b["w"] >= 500, b)      # the main person, whole
            self.assertLess(b["x"] + b["w"], 1195)                           # not the middle of the other
        self.assertGreater(r["shots"][1]["h"], r["shots"][0]["h"])

    def test_wide_view_is_told_about_the_face(self):
        with mock.patch.object(sf, "find_faces", return_value=[(300.0, 200.0, 200.0, 260.0)]):
            wide = ro.plan(story("মজুরির নতুন প্রস্তাব"), [scene(1600, 1150)])["wide"]
        self.assertTrue(wide["face"])                 # the engine pulls back instead of sweeping
        self.assertAlmostEqual(wide["focus"], 0.25)   # centred on the main person


class Sensitive(unittest.TestCase):
    def test_deaths_arrests_and_accusations(self):
        for t in ("সড়কে ৩ জন নিহত", "সাবেক মন্ত্রী গ্রেপ্তার", "দুর্নীতির অভিযোগে মামলা", "নদী থেকে মরদেহ উদ্ধার"):
            self.assertTrue(ro.is_sensitive(story(t)), t)

    def test_ordinary_news_is_not(self):
        for t in ("প্রায় ৩৫ শতাংশ দাম বাড়ল", "রায়পুরে নতুন সেতু", "সোনার দাম কমল"):
            self.assertFalse(ro.is_sensitive(story(t)), t)

    def test_found_in_the_key_points_too(self):
        self.assertTrue(ro.is_sensitive(story("বাসে আগুন", bullets_bn=["ঘটনায় একজন নিহত হয়েছেন"])))

    def test_injured_people_are_not_shown_close_but_flames_are(self):
        s = story("আশ্রয়শিবিরে আগুন, আহত ১২")
        self.assertTrue(ro.plan(s, [scene()])["shots"])
        with mock.patch.object(sf, "find_faces", return_value=[(300.0, 200.0, 200.0, 260.0)]):
            p = ro.plan(s, [scene()])
        self.assertEqual((p["shots"], p["wide"]["focus"]), ([], 0.5))

    def test_no_automatic_close_ups_and_no_face_focus(self):
        p = ro.plan(story("মন্ত্রী গ্রেপ্তার"), [scene()])
        self.assertEqual((p["shots"], p["wide"]["focus"]), ([], 0.5))
        self.assertEqual(ro.hit_times(p), [])

    def test_editor_photos_may_be_close_ups_but_deaths_stay_quiet(self):
        p = ro.plan(story("সড়কে ৩ জন নিহত"), [scene()], editor_photos=True)
        self.assertTrue(p["shots"])
        self.assertEqual(ro.hit_times(p), [])


class Plan(unittest.TestCase):
    def test_boxes_are_shares_of_the_photo(self):
        p = ro.plan(story(), [scene()])
        for b in p["shots"]:
            self.assertLessEqual(b["x"] + b["w"], 1.0001)
            self.assertLessEqual(b["y"] + b["h"], 1.0001)

    def test_several_photos_each_get_a_shot(self):
        three = ro.plan(story(), [scene(seed=n) for n in range(3)], editor_photos=True)
        self.assertEqual([s["image"] for s in three["shots"]] + [three["wide"]["image"]], [0, 1, 2])
        two = ro.plan(story(), [scene(seed=n) for n in range(2)], editor_photos=True)
        self.assertEqual([s["image"] for s in two["shots"]] + [two["wide"]["image"]], [0, 1, 0])

    def test_short_hook_squeezes_the_cuts(self):
        p = ro.fit_to_hook(ro.plan(story(), [scene()]), 2.4)
        self.assertLess(p["fullAt"], 1.5)
        self.assertGreaterEqual(2.4 - p["fullAt"], 0.99)
        self.assertEqual(ro.fit_to_hook(p, 4.0)["cuts"], [0.0, 0.75, 1.5])

    def test_hits_land_on_picture_cuts(self):
        p = ro.fit_to_hook(ro.plan(story(), [scene()]), 4.0)
        self.assertEqual(ro.hit_times(p), p["cuts"][1:1 + len(p["shots"])])


class Beats(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(ro.usable_beats(["আগুনে ছাই।", " আশ্রয়শিবির ", "১২০ বসতি"]), ["আগুনে ছাই", "আশ্রয়শিবির", "১২০ বসতি"])
        for bad in (None, [], ["এক", "দুই"], ["এক", "", "তিন"], ["এক দুই তিন চার", "ক", "খ"], ["এক", None, "তিন"], "abc"):
            self.assertIsNone(ro.usable_beats(bad), bad)

    def test_missing_beats_show_the_full_hook(self):
        self.assertEqual(ro.plan(story(beats=None), [scene()])["beats"], [])

    def test_studio_edited_hook_drops_them(self):
        same = post_reel.apply_studio_edits(story(), {"edits": {"hook": story()["daily_buzz"]["hook_bn"]}})
        new = post_reel.apply_studio_edits(story(), {"edits": {"hook": "নতুন হুক"}})
        self.assertTrue(same["daily_buzz"]["beats_bn"])
        self.assertIsNone(new["daily_buzz"]["beats_bn"])

    def test_fact_check_removes_unsupported_beats_only(self):
        for field, hook_left in (("beats_bn", True), ("hook_bn", False)):
            b = DailyBuzzItem(title_bn="ক", title_en="a", summary_bn="ক", summary_en="a", interest_categories=[],
                              hook_bn="হুক", beats_bn=["ক", "খ", "গ"])
            r = _apply_issues(mock.Mock(daily_buzz=b), [{"field": field, "claim": "x"}], "now")
            self.assertEqual((r["status"], bool(b.hook_bn), b.beats_bn), ("passed", hook_left, None))


class LargerPhoto(unittest.TestCase):
    def test_addresses(self):
        self.assertIn("https://x.net/sites/f/files/a.jpg", ro.photo_copies("https://x.net/sites/f/files/styles/og/public/a.jpg"))
        self.assertTrue(any("w=2400" in u for u in ro.photo_copies("https://media.prothomalo.com/a.jpg?w=1200")))
        self.assertEqual(ro.photo_copies("https://y.com/a.jpg"), ["https://y.com/a.jpg"])

    def test_larger_wins_and_a_failed_copy_falls_back(self):
        url = "https://x.net/files/styles/og/public/a.jpg"
        big, small = (cv2.imencode(".jpg", scene(w, w // 2))[1].tobytes() for w in (1600, 600))
        with mock.patch.object(ro, "_download", side_effect=lambda u: small if "styles" in u else big):
            self.assertEqual(ro.best_photo(url).shape[1], 1600)
        for broken in (None, b"<html>not a photo"):
            with mock.patch.object(ro, "_download", side_effect=lambda u: small if "styles" in u else broken):
                self.assertEqual(ro.best_photo(url).shape[1], 600)


class Prepare(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        for p in (mock.patch("builtins.print"), mock.patch.object(ro, "best_photo", return_value=scene())):
            p.start()
            self.addCleanup(p.stop)

    def prepare(self, setting, sid="s1", voiced=True):
        with mock.patch.dict(os.environ, {"REEL_OPENING": setting}):
            return ro.prepare(self.db, {**story(), "story_id": sid}, voiced, photo_url="http://p")

    def test_off_unless_switched_on(self):
        for setting in ("", "classic", "typo"):
            self.assertEqual(self.prepare(setting), {"plan": None, "photo": None, "record": {}})
        ro.best_photo.assert_not_called()

    def test_quick_always_uses_it(self):
        self.assertEqual(self.prepare("quick")["record"]["opening"], "quick")

    def test_a_failure_never_stops_the_reel(self):
        with mock.patch.object(ro, "plan", side_effect=RuntimeError("boom")):
            self.assertIsNone(self.prepare("quick")["plan"])

    def test_test_mode_splits_evenly_within_voiced_and_music_only(self):
        t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        got = {True: [], False: []}
        for n in range(40):
            voiced = n % 2 == 0                      # the slots take turns, as in the real day
            r = self.prepare("test", f"story{n * 7}", voiced)
            self.assertEqual(r["plan"] is not None, r["record"]["opening"] == "quick")
            self.assertTrue(r["photo"])              # both openings use the same photo
            got[voiced].append(r["record"]["opening"])
            self.db.collection("social_posts").document(str(n)).set(
                {"platform": "facebook_reel", "voiced": voiced, "posted_at": (t0 + timedelta(hours=n)).isoformat(), **r["record"]})
        for order in got.values():
            self.assertEqual(order.count("quick"), 10)
            self.assertGreater(len({tuple(order[i:i + 2]) for i in range(0, 20, 2)}), 1)     # not a fixed order


class Soundtrack(unittest.TestCase):
    def hits(self, opening):
        with mock.patch.object(post_reel, "_ff"), mock.patch.object(post_reel, "_mix") as mix, \
                mock.patch("builtins.print"), tempfile.TemporaryDirectory() as d:
            post_reel.build_voiceover(story(), d, use_voice=False, opening=opening)
        return [at for path, at in mix.call_args[0][1] if path.endswith("hit.wav")]

    def test_hits_only_with_the_new_opening(self):
        self.assertEqual(self.hits(None), [])
        opening = ro.plan(story(), [scene()])
        self.assertEqual(self.hits(opening), opening["cuts"][1:1 + len(opening["shots"])])


class Posting(timing.Base):
    """The whole job, with Facebook, Telegram and the renderer faked."""

    def post(self, setting):
        self.story("a")
        with mock.patch.dict(os.environ, {"REEL_OPENING": setting, "REEL_DESIGN": "classic"}), mock.patch.object(ro, "best_photo", return_value=scene()):
            self.run_main("--story-id", "a")
        self.assertEqual(len(self.uploads), 1)
        return self.db.collection("social_posts").document("a").get().to_dict(), post_reel.render_video.call_args.kwargs

    def test_switched_off_posts_exactly_as_before(self):
        record, sent = self.post("classic")
        self.assertNotIn("opening", record)
        self.assertEqual((sent["photo"], sent["opening"]), (None, None))

    def test_records_which_opening_it_had(self):
        record, sent = self.post("quick")
        self.assertEqual(record["opening"], "quick")
        self.assertTrue(sent["opening"] and sent["photo"].startswith("data:image/jpeg"))
        self.assertIs(sent["opening"], post_reel.build_voiceover.call_args.kwargs["opening"])   # sound and picture agree

    def test_test_mode_records_the_pair(self):
        record, sent = self.post("test")
        self.assertEqual(record["opening_pair"], 1)
        self.assertEqual(record["opening"] == "quick", sent["opening"] is not None)


if __name__ == "__main__":
    unittest.main()
