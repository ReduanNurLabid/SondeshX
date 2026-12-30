"""Scene Reels: scripts stay inside the story, words and cuts follow the voice."""
import copy
import os
import tempfile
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
        end = reel_script.end_scene({**STORY, "daily_buzz": buzz})
        self.assertEqual((end["say"], end["title"]), ("আপনি কী ভাবছেন? কমেন্টে জানান।", "আপনি কী ভাবছেন?"))
        asked = {**buzz, "question_bn": "আপনি কী ভাবছেন? কমেন্টে জানান।"}          # never said twice
        self.assertEqual(reel_script.end_scene({**STORY, "daily_buzz": asked})["say"], asked["question_bn"])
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

    def test_without_a_gemini_voice_there_is_only_music(self):
        with mock.patch.object(post_reel, "_gemini_speech", return_value=False):
            lines, voice = scene_reel.voice_lines(["এক দুই", "তিন"], "x", "bn")
        self.assertEqual((voice, [l["path"] for l in lines]), ("none", [None, None]))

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


class OtherEvents(unittest.TestCase):
    """The tax Reel of 29 Dec 2026 opened on cricket players: the first source was another story."""
    def confirm(self, same_event, pages=None, sources=3, ai=True):
        story = {"story_id": "tax", "image_url": "https://cricket.jpg", "daily_buzz": {
                     "title_bn": "রিটার্ন জমার সময় বাড়ল", "title_en": "NBR extends deadline for income tax return submission", "bullets_bn": ["এক", "দুই"]},
                 "sources": [{"name": "Sports", "title": "Smith leads Australia fightback with series on the line", "url": "https://s"},
                             {"name": "FE", "title": "NBR extends deadline for income tax return submission again", "url": "https://fe"},
                             {"name": "Channel i", "title": "রিটার্নের নতুন সময়সীমা", "url": "https://ci"}][:sources]}
        db = FakeDB()
        replies = [{"scenes": GOOD}, {"wrong_scenes": [], "same_event": same_event}] if ai else RuntimeError("quota")
        with mock.patch("pipeline.processing.llm.generate_json", side_effect=replies) as asked, mock.patch("builtins.print"), \
                mock.patch.object(reel_photos, "main_photo", side_effect=(pages or {}).get):
            script = reel_photos.confirm(db, story)
            self.assertIs(reel_photos.confirm(db, story), script)          # asked once
        self.assertLessEqual(asked.call_count, 2)
        return story, script

    def test_first_source_of_another_event_loses_its_photo_and_its_credit(self):
        story, script = self.confirm([2, 3], {"https://ci": "https://ci.jpg"})
        self.assertEqual((story["image_url"], [s["name"] for s in story["sources"]]), ("https://ci.jpg", ["Channel i", "FE"]))
        self.assertEqual(script["same_event"], [0, 1])

    def test_right_first_source_keeps_its_photo(self):
        story, _ = self.confirm([1, 2])
        self.assertEqual((story["image_url"], len(story["sources"])), ("https://cricket.jpg", 2))

    def test_nothing_matches_means_no_photo(self):
        story, _ = self.confirm([])
        self.assertEqual((story["image_url"], story["sources"]), (None, []))

    def test_without_ai_only_close_headlines_count(self):
        story, _ = self.confirm([], {"https://fe": "https://fe.jpg"}, ai=False)
        self.assertEqual((story["image_url"], [s["name"] for s in story["sources"]]), ("https://fe.jpg", ["FE"]))
        self.assertEqual(self.confirm([], sources=1, ai=False)[0]["image_url"], "https://cricket.jpg")


class Faces(unittest.TestCase):
    """The same day's Reel showed a minister's face while the voice said that a politician had died."""
    def shown(self, answer, title="নেতা মারা গেছেন", faces=((0, 0, 200, 200),), team=None):
        img = np.random.default_rng(1).integers(0, 255, (675, 1200, 3)).astype(np.uint8)
        story = {"image_url": "https://main", "daily_buzz": {"title_bn": title}, "sources": [{"name": "A", "title": "শোক", "url": "https://a"}]}
        with mock.patch("pipeline.social.reel_opening.best_photo", return_value=img), mock.patch("builtins.print"), \
                mock.patch.object(reel_photos, "photo_words", return_value=""), \
                mock.patch("pipeline.social.shot_finder.find_faces", return_value=list(faces)), \
                mock.patch("pipeline.processing.llm.generate_json", side_effect=[answer]) as self.ai:
            return len(reel_photos.collect(story, [0], team))

    def test_only_the_person_who_died(self):
        yes = {"people": 1, "headline_about": "death", "fits": True}
        self.assertEqual(self.shown(yes), 1)
        for change in ({"people": 2}, {"headline_about": "reaction"}, {"fits": False}, {"fits": "true"}):
            self.assertEqual(self.shown({**yes, **change}), 0)
        for answer in (RuntimeError("quota"), None, []):
            self.assertEqual(self.shown(answer), 0)

    def test_other_photos_and_the_teams_own_are_not_asked_about(self):
        self.assertEqual(self.shown(None, title="সেতু বন্ধ"), 1)
        self.assertEqual(self.shown(None, faces=()), 1)
        self.assertEqual(self.shown(None, faces=((0, 0, 20, 20),)), 1)     # a crowd far away
        own = cv2.imencode(".jpg", np.zeros((400, 700, 3), np.uint8))[1].tobytes()
        self.assertEqual(self.shown(None, team=[own]), 1)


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


class Automatic(unittest.TestCase):
    def reel(self, design="scenes", fails=False, voiced=True, story=None):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, {"REEL_DESIGN": design}), \
                mock.patch("pipeline.processing.llm.generate_json", side_effect=[{"scenes": GOOD}, {"wrong_scenes": [], "same_event": [1]}]), \
                mock.patch.object(scene_reel, "render", side_effect=RuntimeError("no frames") if fails is True else fails or None,
                                  return_value=(36.0, {"design": "scenes"})) as scenes, \
                mock.patch.object(post_reel.reel_opening, "prepare",
                                  return_value={"photo": None, "plan": None, "record": {"opening": "classic"}}), \
                mock.patch.object(post_reel, "build_voiceover", return_value=("a", [], 26.0)) as earlier, \
                mock.patch.object(post_reel, "render_video"), mock.patch.object(post_reel, "mux"), mock.patch("builtins.print"):
            story = {**copy.deepcopy(STORY), "image_url": "https://main", **(story or {})}
            return post_reel.render_automatic(FakeDB(), story, "url", work, "out", voiced), scenes, earlier

    def test_slots_use_the_scene_design_with_their_voice_setting(self):
        for voiced in (True, False):
            result, scenes, earlier = self.reel(voiced=voiced)
            self.assertEqual(result, (36.0, {"design": "scenes"}))
            self.assertEqual(scenes.call_args.kwargs["use_voice"], voiced)
            earlier.assert_not_called()

    def test_the_earlier_design_is_the_backup_and_the_off_switch(self):
        self.assertEqual(self.reel(fails=True)[0], (26.0, {"opening": "classic"}))
        result, scenes, _ = self.reel(design="classic")
        self.assertEqual(result[0], 26.0)
        scenes.assert_not_called()

    def test_no_reel_rather_than_a_doubtful_photo(self):
        with self.assertRaises(reel_photos.NoPhoto):
            self.reel(fails=reel_photos.NoPhoto("x"))
        with self.assertRaises(reel_photos.NoPhoto):          # the earlier design does not check faces
            self.reel(fails=True, story={"daily_buzz": {"title_bn": "নেতা মারা গেছেন"}})


class Caption(unittest.TestCase):
    def test_only_the_headline_and_a_music_credit_if_needed(self):
        title = STORY["daily_buzz"]["title_bn"]
        for credit, expected in ((None, title), ("Music: X (CC BY)", f"{title}\n\nMusic: X (CC BY)")):
            with mock.patch.object(post_reel, "music_track", return_value=("f", credit, 0)):
                self.assertEqual(post_reel.build_caption(STORY), expected)
                self.assertEqual(post_reel.instagram_caption(STORY), expected)

    def test_the_newspapers_are_named_in_the_comment(self):
        with mock.patch.object(post_reel, "source_names", return_value=["প্রথম আলো"]), \
                mock.patch.dict("os.environ", {"FB_PAGE_TOKEN": "t"}), mock.patch.object(post_reel.requests, "post") as post:
            post_reel.comment_link("v", {**STORY, "story_id": "a"})
        self.assertIn("সূত্র: প্রথম আলো", post.call_args.kwargs["data"]["message"])


class Voice(unittest.TestCase):
    TEXTS = ["ক" * 130, "খ" * 130]          # about 20 seconds

    def speak(self, answers, usable=None):
        """answers: seconds of sound, or an error, for each request in turn."""
        asked, left = [], list(answers)

        def request(key, model, texts, english, voice):
            asked.append((model, key))
            answer = left.pop(0)
            if isinstance(answer, str):
                raise RuntimeError(answer)
            return b"\0\0" * int(answer * post_reel.TTS_RATE)
        with tempfile.TemporaryDirectory() as work, mock.patch.object(post_reel, "_speech_request", request), \
                mock.patch("pipeline.processing.llm.gemini_api_keys", return_value=["k1", "k2"]), mock.patch("builtins.print"):
            return post_reel._gemini_speech(self.TEXTS, os.path.join(work, "v.wav"), usable=usable), asked

    def test_a_runaway_recording_is_read_again(self):
        ok, asked = self.speak([166.0, 21.0])
        self.assertTrue(ok)
        self.assertEqual(asked, [(post_reel.TTS_MODELS[0], "k1")] * 2)

    def test_no_quota_moves_to_the_next_key_then_the_next_model(self):
        model, asked = self.speak(["429 quota", "403 denied", 21.0])
        first, second = post_reel.TTS_MODELS[:2]
        self.assertEqual(model, second)          # recorded with the Reel, to see how far the free limit goes
        self.assertEqual(asked, [(first, "k1"), (first, "k2"), (second, "k1")])

    def test_a_recording_that_cannot_be_cut_is_read_again(self):
        verdicts = iter([False, True])
        self.assertEqual(len(self.speak([21.0, 21.0], lambda path: next(verdicts))[1]), 2)

    def test_voices_take_turns(self):
        db = FakeDB()
        post = lambda sid, at, **k: db.collection("social_posts").document(sid).set({"posted_at": at, **k})
        with mock.patch.dict(os.environ, {"REEL_TTS_VOICE": ""}):
            self.assertEqual(post_reel.next_voice(db), "Sulafat")        # every Reel so far had Orus
            post("a", "2026-12-30T10", tts_voice="Sulafat")
            self.assertEqual(post_reel.next_voice(db), "Orus")
            post("b", "2026-12-30T11")                                    # music only, or somebody's own video
            self.assertEqual(post_reel.next_voice(db), "Orus")
            post("c", "2026-12-30T12", tts_voice="Orus")
            self.assertEqual(post_reel.next_voice(db), "Sulafat")
        with mock.patch.dict(os.environ, {"REEL_TTS_VOICE": "Charon"}):
            self.assertEqual(post_reel.next_voice(db), "Charon")

    def test_every_reading_is_brought_to_an_easy_pace(self):
        texts, tempos = ["ক" * 100, "খ" * 100], []
        for seconds, tempo in ((5.5, 15.5 / (200 / 11)), (7.0, None), (3.0, 0.82), (8.0, 13.5 / 12.5), (12.0, 1.15)):
            tempos.clear()
            with mock.patch.object(post_reel, "_gemini_speech", side_effect=lambda t, p, e, usable, v: usable(p) and "m"), \
                    mock.patch.object(post_reel, "_boundaries", return_value=[5.0]), mock.patch.object(post_reel, "_silences", return_value=[]), \
                    mock.patch.object(post_reel, "media_duration", return_value=seconds), mock.patch("builtins.print"), \
                    mock.patch.object(post_reel, "_voice_piece", side_effect=lambda *a: tempos.append(a[4])):
                scene_reel._gemini_lines(texts, "x", False)
            self.assertEqual([round(t, 3) for t in tempos], [1.0, 1.0] + ([round(tempo, 3)] * 2 if tempo else []))

    def test_gives_up_when_nothing_works(self):
        ok, asked = self.speak(["429 quota"] * 6)
        self.assertFalse(ok)
        self.assertEqual(len(asked), 2 * len(post_reel.TTS_MODELS))


class Studio(unittest.TestCase):
    """Reels made in the editorial Studio are rendered exactly as the editor left them."""
    SCENES = [{"kind": "hook", "say": "হাসপাতালে আগুন"},
              {"kind": "number", "say": "আগুনে পুড়েছে ১২টি শয্যা", "number": "১২", "label": "শয্যা", "dots": 12, "photo": 1},
              {"kind": "list", "say": "ধোঁয়া আর আতঙ্ক", "title": "কী হয়েছে", "items": ["ধোঁয়া", " ", "আতঙ্ক"]},
              {"kind": "end", "say": "বিস্তারিত পড়ুন", "title": "বিস্তারিত", "plate": "লিংক কমেন্টে"}]

    def test_editor_scenes_are_kept(self):
        got = reel_script.from_studio(self.SCENES)
        self.assertEqual([s["kind"] for s in got], ["hook", "number", "list", "end"])
        self.assertEqual((got[1]["dots"], got[1]["photo"], got[2]["items"]), (12, 1, ["ধোঁয়া", "আতঙ্ক"]))

    def test_dots_never_stand_for_victims(self):
        scenes = [dict(s) for s in self.SCENES]
        scenes[1].update(say="আগুনে ১২ জন নিহত", label="নিহত")
        self.assertNotIn("dots", reel_script.from_studio(scenes)[1])

    def test_unusable_scenes_are_refused_with_a_reason(self):
        no_words = [self.SCENES[0], {"kind": "photo", "say": " "}, self.SCENES[3]]
        no_number = [self.SCENES[0], {**self.SCENES[1], "number": ""}, self.SCENES[3]]
        for bad in (None, [], self.SCENES[:3], self.SCENES[1:], no_words, no_number, [self.SCENES[0], {"kind": "x", "say": "a"}, self.SCENES[3]]):
            with self.assertRaises(ValueError):
                reel_script.from_studio(bad)

    def test_editor_photo_and_no_photo_beside_a_speaker(self):
        line = {"path": None, "length": 2.0, "words": [(0.0, "কথা")], "exact": False}
        scenes = [self.SCENES[0], {"kind": "photo", "say": "কথা", "photo": 0}, {"kind": "photo", "say": "কথা", "photo": 9},
                  {"kind": "statement", "say": "কথা", "text": "কথা", "who": "মন্ত্রী", "photo": 1}, self.SCENES[3]]
        got, _, _ = scene_reel.timeline(scenes, [line] * 5, 3)
        self.assertEqual([s["image"] for s in got[1:4]], [0, 2, -1])
        self.assertNotIn("photo", got[1])

    def test_chosen_photos_in_order_with_credit(self):
        import base64
        ok, jpg = cv2.imencode(".jpg", np.full((900, 1200, 3), 90, np.uint8))
        upload = "data:image/jpeg;base64," + base64.b64encode(jpg.tobytes()).decode()
        with mock.patch.object(reel_photos.reel_opening, "best_photo", return_value=np.full((800, 1200, 3), 40, np.uint8)):
            got = reel_photos.from_studio(STORY, [{"url": "https://a/b.jpg", "credit": "ইত্তেফাক", "focus": 0.2}, {"upload": 0, "focus": None}], [upload], "রহিম")
            self.assertEqual([p["credit"] for p in got], ["ছবি: ইত্তেফাক", "ছবি: রহিম"])
            self.assertEqual(got[0]["focus"], 0.2)
            with self.assertRaises(ValueError):
                reel_photos.from_studio(STORY, [{"url": "http://a/b.jpg"}], [], "")

    def test_request_becomes_a_reel_in_its_language(self):
        from pipeline.social import telegram_clips as tgc
        db = FakeDB()
        db.collection("daily_buzz").document("st1").set({"daily_buzz": {"title_bn": "খবর"}, "title_bn": "খবর"})
        db.collection("studio_requests").document("r1").set({"status": "queued", "story_id": "st1", "design": "scenes", "lang": "en",
                                                             "scenes": self.SCENES, "mode": "slot"})
        with mock.patch.object(tgc, "start_render"), mock.patch.object(tgc, "send"), mock.patch.object(tgc, "story_title", return_value="খবর"), \
                mock.patch.object(tgc.reel_slot, "cancel"):
            self.assertEqual(tgc.handle_studio_requests(db, "5"), 1)
        clip = db.collection("telegram_clips").document("sr1").get().to_dict()
        self.assertEqual((clip["media_type"], clip["lang"], clip["auto_approve"]), ("studio_scenes", "en", "slot"))

    def test_scenes_on_request_are_returned_or_the_failure_is(self):
        from pipeline.social import telegram_clips as tgc
        db = FakeDB()
        db.collection("daily_buzz").document("st1").set({"title_bn": "খবর"})
        for rid, sid in (("a", "st1"), ("b", "gone")):
            db.collection("studio_requests").document(rid).set({"status": "scenes_wanted", "story_id": sid, "lang": "bn"})
        with mock.patch.object(reel_script, "write", return_value={"scenes": self.SCENES, "same_event": [], "written": True}), \
                mock.patch.object(reel_photos, "addresses", return_value=[{"url": "https://a/b.jpg", "credit": "ইত্তেফাক"}]):
            self.assertEqual(tgc.write_studio_scenes(db), 2)
        a, b = (db.collection("studio_requests").document(r).get().to_dict() for r in "ab")
        self.assertEqual((a["status"], len(a["scenes"]), b["status"]), ("scenes_ready", 4, "scenes_failed"))
        self.assertIn("not found", b["error"])


if __name__ == "__main__":
    unittest.main()
