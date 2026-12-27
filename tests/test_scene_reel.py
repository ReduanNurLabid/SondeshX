"""Scene Reels: scripts stay inside the story, words and cuts follow the voice."""
import os
import unittest
from unittest import mock

import cv2
import numpy as np

from pipeline.social import post_reel, reel_photos, reel_script, scene_reel
from tests.fakes import FakeDB

STORY = {"story_id": "s1", "sources": [{"name": "প্রথম আলো", "title": "সেতু বন্ধ", "url": "https://a"},
                                       {"name": "BBC World News", "title": "US and Cuba", "url": "https://b"}],
         "daily_buzz": {"title_bn": "সেতু বন্ধ, ২১ জেলায় দুর্ভোগ", "hook_bn": "২১ জেলার পথ বন্ধ",
                        "lead_bn": "পদ্মা সেতু হয়ে ২১ জেলায় যান চলাচল বন্ধ রয়েছে।",
                        "bullets_bn": ["পুলিশ জানিয়েছে, ভাঙ্গায় তিনটি গাড়ি পোড়ানো হয়েছে।",
                                       "মন্ত্রী করিম বলেছেন, 'রাতের মধ্যেই সড়ক খুলে দেওয়া হবে'।",
                                       "বাস, ট্রাক ও লঞ্চের যাত্রীরা আটকা পড়েছেন।"]}}
GOOD = [
    {"kind": "number", "say": "পদ্মা সেতু হয়ে 21 জেলায় যান চলাচল বন্ধ।", "number": "21", "label": "জেলায় যান চলাচল বন্ধ", "countable": True},
    {"kind": "statement", "say": "মন্ত্রী করিম বলেছেন, রাতের মধ্যেই সড়ক খুলে দেওয়া হবে।", "text": "রাতের মধ্যেই সড়ক খুলে দেওয়া হবে", "who": "মন্ত্রী করিম"},
    {"kind": "list", "say": "আটকা পড়েছেন বাস, ট্রাক ও লঞ্চের যাত্রীরা।", "title": "আটকা যাত্রীরা", "items": ["বাস", "ট্রাক", "লঞ্চ"]},
    {"kind": "photo", "say": "পুলিশ জানিয়েছে, ভাঙ্গায় 3টি গাড়ি পোড়ানো হয়েছে।"}]


class Script(unittest.TestCase):
    def write(self, *replies, story=STORY, db=None):
        with mock.patch("pipeline.processing.llm.generate_json", side_effect=list(replies)) as self.ai, mock.patch("builtins.print"):
            return reel_script.write(db or FakeDB(), story)

    def test_good_script_is_kept_and_written_once(self):
        db = FakeDB()
        out = self.write({"scenes": GOOD}, {"wrong_scenes": [], "same_event": [1]}, db=db)
        self.assertEqual([s["kind"] for s in out["scenes"]], ["hook", "number", "statement", "list", "photo", "end"])
        self.assertEqual((out["scenes"][1]["number"], out["scenes"][1]["dots"]), ("২১", 21))
        self.assertTrue(out["scenes"][2]["quoted"])
        self.assertEqual((out["same_event"], out["written"]), ([0], True))
        self.assertEqual(self.write(db=db), out)
        self.ai.assert_not_called()

    def test_invented_facts_never_reach_the_reel(self):
        source = reel_script.story_text(STORY)
        scene = lambda **k: reel_script._scene(k, source)
        self.assertIsNone(scene(kind="photo", say="অন্তত ৫০ জন আহত হয়েছেন।"))
        self.assertIsNone(scene(kind="number", say="অনেক জেলায় চলাচল বন্ধ।", number="২১", label="জেলা"))
        self.assertIsNone(scene(kind="number", say="২১ জেলায় বন্ধ।", number="৯৯", label="জেলায়"))
        self.assertEqual(scene(kind="statement", say="রহিম বলেছেন সড়ক খুলবে।", text="সড়ক খুলবে", who="রহিম")["kind"], "photo")
        self.assertEqual(scene(kind="place", say="ঘটনা খুলনায়।", place="খুলনায়")["kind"], "photo")
        self.assertNotIn("dots", scene(kind="number", say="৩ জন নিহত, গাড়ি পোড়ানো।", number="৩", label="জন নিহত", countable=True))
        self.assertIsNone(scene(kind="photo", say=None))
        self.assertIsNone(reel_script._scene("junk", source))

    def test_key_points_when_ai_fails_or_the_check_rejects(self):
        for replies in ([RuntimeError("quota")], [{"scenes": GOOD}, RuntimeError("quota")], [{"scenes": GOOD}, {}],
                        [{"scenes": GOOD}, {"wrong_scenes": ["1", 2], "same_event": []}], [["junk"], {"wrong_scenes": []}]):
            out = self.write(*replies)
            self.assertEqual([s["kind"] for s in out["scenes"]], ["hook", "photo", "photo", "photo", "photo", "end"])
            self.assertEqual(out["scenes"][1]["say"], STORY["daily_buzz"]["lead_bn"])
            self.assertFalse(out["written"])

    def test_a_thin_script_gets_more_of_the_story_and_a_long_one_less(self):
        details = "সড়কের দুই পাশে কয়েক কিলোমিটার জুড়ে যানবাহন আটকে আছে। যাত্রীরা হেঁটে গন্তব্যে যাচ্ছেন বলে জানান স্থানীয়রা।"
        story = {**STORY, "daily_buzz": {**STORY["daily_buzz"], "details_bn": details}}
        out = self.write(RuntimeError("x"), story=story)["scenes"]
        self.assertTrue(any("যানবাহন আটকে আছে" in s["say"] for s in out))
        long = [{"kind": "photo", "say": "ক" * 150} for _ in range(6)]
        self.assertLessEqual(reel_script._seconds("হুক", reel_script._shorten("হুক", long)), reel_script.MAX_SECONDS)

    def test_no_question_after_a_tragedy(self):
        buzz = {**STORY["daily_buzz"], "question_bn": "আপনি কী ভাবছেন?"}
        self.assertEqual(reel_script.end_scene({**STORY, "daily_buzz": buzz})["say"], "আপনি কী ভাবছেন?")
        buzz["title_bn"] = "সড়কে তিনজন নিহত"
        self.assertNotIn("?", reel_script.end_scene({**STORY, "daily_buzz": buzz})["say"])


class Timing(unittest.TestCase):
    def test_captions_never_leave_one_word_alone(self):
        for n in range(2, 14):
            groups = scene_reel.captions([[i, f"w{i}"] for i in range(n)], True)
            self.assertTrue(all(2 <= len(g["words"]) <= 4 for g in groups), n)
            self.assertEqual(sum(len(g["words"]) for g in groups), n)

    def test_scenes_follow_the_voice(self):
        scenes = [{"kind": "hook", "say": "a b"}, {"kind": "list", "say": "বাস ও ট্রাক", "title": "t", "items": ["বাস", "ট্রাক"]},
                  {"kind": "photo", "say": "c d"}, {"kind": "end", "say": "e", "title": "e", "plate": "p"}]
        lines = [{"path": f"{n}.wav", "length": 2.0, "exact": True, "words": [[0.0, w] if i == 0 else [0.5 * i, w]
                  for i, w in enumerate(s["say"].split())]} for n, s in enumerate(scenes)]
        out, voices, total = scene_reel.timeline(scenes, lines, 3)
        self.assertEqual([s["start"] for s in out][0], 0.0)
        for s, nxt, (_, at) in zip(out, out[1:], voices[1:]):
            self.assertEqual(s["end"], nxt["start"])
            self.assertAlmostEqual(nxt["start"], at - scene_reel.CUT_LEAD, places=2)
        self.assertEqual([round(t - voices[1][1], 2) for t in out[1]["times"]], [0.0, 1.0])
        self.assertEqual([s["image"] for s in out], [0, 1, 2, 2])
        self.assertEqual({s["image"] for s in scene_reel.timeline(scenes, lines, 0)[0]}, {-1})
        self.assertGreater(total, voices[-1][1] + 2.0)

    def test_no_face_beside_a_speaker_or_a_death_count(self):
        scenes = [{"kind": "hook", "say": "a"}, {"kind": "statement", "say": "b", "text": "b", "who": "c"},
                  {"kind": "number", "say": "1400 people killed", "number": "1400", "label": "people"},
                  {"kind": "number", "say": "21 districts", "number": "21", "label": "districts"}]
        lines = [{"path": None, "length": 2.0, "exact": False, "words": [[0, "a"]]}] * 4
        self.assertEqual([s["image"] for s in scene_reel.timeline(scenes, lines, 2)[0]], [0, -1, -1, 1])

    def test_backup_voice_words_are_split_by_line(self):
        marks = [(0, 1, "a"), (1, 1, "b"), (2, 1, "c")]
        self.assertEqual([len(p) for p in scene_reel._split_marks(["a b", "c"], marks)], [2, 1])
        self.assertIsNone(scene_reel._split_marks(["a b", "c d"], marks))

    def test_estimated_words_skip_pauses(self):
        words = scene_reel._estimated_words("এক দুই তিন চার", 6.0, [(2.0, 4.0)])
        self.assertFalse([t for t, _ in words if 2.0 < t < 4.0])
        self.assertEqual([t for t, _ in words], sorted(t for t, _ in words))


class Photos(unittest.TestCase):
    def picture(self, seed):
        rng = np.random.default_rng(seed)
        img = cv2.resize(rng.integers(0, 255, (45, 80, 3)).astype(np.uint8), (1200, 675))
        for _ in range(220):
            x, y = int(rng.integers(0, 1150)), int(rng.integers(0, 640))
            cv2.rectangle(img, (x, y), (x + int(rng.integers(15, 90)), y + int(rng.integers(15, 90))), [int(c) for c in rng.integers(0, 255, 3)], -1)
        return img

    def test_cropped_copy_with_a_strip_is_the_same_picture(self):
        a = self.picture(1)
        copy = cv2.resize(a[40:640, 60:1140], (900, 500))
        copy[440:] = (40, 160, 230)
        self.assertTrue(reel_photos.same_picture(a, copy))
        self.assertFalse(reel_photos.same_picture(a, self.picture(2)))

    def collect(self, same_event, team=None):
        shown = {"https://main": self.picture(1), "https://a": self.picture(1), "https://b": self.picture(3)}
        story = {**STORY, "image_url": "https://main"}
        with mock.patch.object(reel_photos, "main_photo", side_effect=lambda u: u), \
                mock.patch("pipeline.social.reel_opening.best_photo", side_effect=shown.get):
            return [p["credit"] for p in reel_photos.collect(story, same_event, team, "রিমি")]

    def test_only_newspapers_on_the_same_event_and_team_first(self):
        self.assertEqual(self.collect([0]), ["ছবি: প্রথম আলো"])
        self.assertEqual(self.collect([0, 1]), ["ছবি: প্রথম আলো", "ছবি: BBC World News"])
        own = cv2.imencode(".jpg", self.picture(7))[1].tobytes()
        self.assertEqual(self.collect([0], [own, own]), ["ছবি: রিমি", "ছবি: প্রথম আলো"])


class Preview(unittest.TestCase):
    def test_which_reels_get_the_scene_design(self):
        with mock.patch.dict(os.environ, {"REEL_DESIGN": "scenes"}):
            self.assertTrue(post_reel.scene_design({"media_type": "auto"}))
            self.assertTrue(post_reel.scene_design({"media_type": "photo"}))
            self.assertFalse(post_reel.scene_design({"media_type": "video"}))
            for kind in ("auto", "studio_photo"):             # the Studio previews the earlier design
                self.assertFalse(post_reel.scene_design({"media_type": kind, "request_id": "r1"}))
        with mock.patch.dict(os.environ, {"REEL_DESIGN": "classic"}):
            self.assertFalse(post_reel.scene_design({"media_type": "auto"}))


if __name__ == "__main__":
    unittest.main()
