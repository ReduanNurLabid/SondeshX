"""The voice is only ever cut inside a real pause, never at a guessed time."""
import tempfile
import unittest
from unittest import mock

from pipeline.social import post_reel

TEXTS = ["ক" * 50, "খ" * 100, "গ" * 100, "ঘ" * 100]       # spoken 5, 10, 10 and 10 s


def speech(*parts):
    """(length, pauses) from alternating speech and pause seconds, starting with speech."""
    t, pauses = 0.0, []
    for n, seconds in enumerate(parts):
        if n % 2:
            pauses.append((t, t + seconds))
        t += seconds
    return t, pauses


class Cuts(unittest.TestCase):
    def cuts(self, *parts, texts=TEXTS):
        return post_reel._boundaries(texts, *speech(*parts))

    def test_short_pauses_between_parts_are_found(self):
        self.assertEqual(self.cuts(5, 0.4, 10, 0.4, 10, 0.4, 10), [5.2, 15.6, 26.0])

    def test_a_long_pause_inside_a_part_is_not_a_cut(self):
        self.assertEqual(self.cuts(5, 0.4, 4, 1.0, 6, 0.4, 10, 0.4, 10), [5.2, 16.6, 27.0])

    def test_no_guessing_without_enough_pauses(self):
        self.assertIsNone(self.cuts(15, 0.4, 20))
        self.assertIsNone(self.cuts(35))

    def test_no_cut_when_pauses_do_not_fit_the_text(self):
        self.assertIsNone(self.cuts(1, 0.4, 1, 0.4, 1, 0.4, 32))

    def test_silence_at_the_start_and_end_does_not_count(self):
        length, pauses = 37.2, [(0.0, 0.5), (5.5, 5.9), (15.9, 16.3), (26.3, 26.7), (36.7, 37.2)]
        self.assertEqual(post_reel._boundaries(TEXTS, length, pauses), [5.7, 16.1, 26.5])

    def test_one_part_needs_no_cut(self):
        self.assertEqual(self.cuts(5, texts=TEXTS[:1]), [])

    def test_numbers_take_longer_to_say(self):
        self.assertGreater(post_reel._spoken_size("১২০"), post_reel._spoken_size("এক"))


class Soundtrack(unittest.TestCase):
    STORY = {"story_id": "a", "daily_buzz": {"title_bn": TEXTS[0], "bullets_bn": TEXTS[1:]}}

    def build(self, cuts, spoke=True):
        pieces, story = [], {**self.STORY}

        def piece(path, src, start, end):
            pieces.append((path, start, end))
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(post_reel, "_gemini_speech", return_value=spoke), \
                mock.patch.object(post_reel, "_silences", return_value=[]), \
                mock.patch.object(post_reel, "_boundaries", return_value=cuts), \
                mock.patch.object(post_reel, "media_duration", side_effect=lambda p: 36.0 if "raw" in p or "whole" in p else 8.0), \
                mock.patch.object(post_reel, "_voice_piece", side_effect=piece), \
                mock.patch.object(post_reel, "_mix") as mix, mock.patch.object(post_reel, "_ff"), \
                mock.patch("builtins.print"):
            _, segments, total = post_reel.build_voiceover(story, d)
        return story, pieces, mix.call_args.args[0], segments, total

    def test_unclear_pauses_keep_the_voice_whole(self):
        story, pieces, voices, segments, total = self.build(None)
        self.assertEqual([(s, e) for _, s, e in pieces], [(0.0, 36.0)])
        self.assertEqual([at for _, at in voices], [post_reel.VOICE_START])
        self.assertEqual([s["kind"] for s in segments], ["headline", "point", "point", "point", "outro"])
        for a, b in zip(segments, segments[1:]):
            self.assertAlmostEqual(a["end"], b["start"], places=2)
        self.assertAlmostEqual(total, post_reel.VOICE_START + 36.0 + post_reel.OUTRO_LEN, places=2)
        self.assertTrue(story["_voice_used"])

    def test_clear_pauses_cut_the_voice_into_every_part(self):
        _, pieces, voices, segments, _ = self.build([5.0, 15.0, 25.0])
        self.assertEqual([(s, e) for _, s, e in pieces], [(0.0, 5.0), (5.0, 15.0), (15.0, 25.0), (25.0, 36.0)])
        for (_, at), seg in zip(voices, segments):
            self.assertTrue(seg["start"] < at and at + 8.0 <= seg["end"] + 0.01)

    def test_a_reel_without_voice_says_so(self):
        story, _, voices, _, _ = self.build(None, spoke=False)
        self.assertEqual((story["_voice_used"], voices), (False, []))
