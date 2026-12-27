"""The topic mix: the word filter, the reserved hourly place, and the section lists."""
import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from pipeline.collectors.rss_fetcher import is_excluded
from pipeline.config import FEEDS, INTEREST_CATEGORIES, RESERVED_TOPICS, source_trust
from pipeline.processing.llm import parse_reply
from pipeline.run_pipeline import main_news, reserved_topic_order

ROOT = Path(__file__).resolve().parent.parent


def event(topic, rank, published=None):
    return NS(desk={"importance": rank, "appeal": 6}, matched_categories=[topic], published_match=published)


class Filter(unittest.TestCase):
    def test_real_news_passes(self):
        for title in ("Bangladesh-China fighter jet deal reflects commitment to protect sovereignty",
                      "কাঁচামাল আমদানিতে শুল্ক-কর ছাড় দিচ্ছে সরকার", "সড়ক দুর্ঘটনায় একই পরিবারের ছয়জন নিহত",
                      "Court frames charges against actress", "GTA 6 trailer breaks record"):
            self.assertFalse(is_excluded(title), title)

    def test_summary_words_do_not_count(self):
        self.assertFalse(is_excluded("৫০ হাজার আসনের স্টেডিয়াম বানাতে চায় বাফুফে", "রেসিপি horoscope"))

    def test_noise_is_dropped(self):
        for title in ("Best deals on RTX 5070 laptops", "আজকের রাশিফল", "Today's Wordle answer", "টিভিতে আজকের খেলা"):
            self.assertTrue(is_excluded(title), title)


class ReservedPlace(unittest.TestCase):
    def test_least_covered_topic_first_then_best_story(self):
        a, b, c = event("tech_innovation", 6), event("sports_fitness", 5), event("sports_fitness", 7)
        published = [{"primary_category": "tech_innovation"}] * 3
        self.assertEqual(reserved_topic_order([a, b, c], published), [c, b, a])

    def test_skips_politics_published_and_keyword_events(self):
        keyword_only = NS(matched_categories=["sports_fitness"], rank_score=9)
        self.assertEqual(reserved_topic_order(
            [event("governance_law", 9), event("pop_culture", 6, {"story_id": "x"}), keyword_only], []), [])

    def test_small_feeds_do_not_hide_a_quiet_hour(self):
        self.assertEqual(main_news([NS(source="TechCrunch"), NS(source="প্রথম আলো")]), 1)
        self.assertEqual(main_news(None), 0)


class Reply(unittest.TestCase):
    def test_bare_p_number_is_read(self):
        self.assertEqual(parse_reply('{"events": [{"published": P4, "a": 1}, {"published": P26}]}'),
                         {"events": [{"published": 4, "a": 1}, {"published": 26}]})
        self.assertEqual(parse_reply('{"t": "see: P4, ok"}'), {"t": "see: P4, ok"})
        with self.assertRaises(ValueError):
            parse_reply('{"a": ')


class Lists(unittest.TestCase):
    def test_feeds_are_complete(self):
        self.assertEqual(len({f["name"] for f in FEEDS.values()}), len(FEEDS))
        for f in FEEDS.values():
            self.assertIn(f["category_hint"], INTEREST_CATEGORIES)
        self.assertEqual(source_trust("NVIDIA"), 2)
        self.assertEqual(source_trust("TechCrunch"), 1)
        self.assertLessEqual(set(RESERVED_TOPICS), set(INTEREST_CATEGORIES))

    def test_every_topic_has_a_section_page(self):
        for path in ("web/src/utils/seo.ts", "web/scripts/generate-seo.mjs", "web/src/components/TopStoriesFeed.tsx",
                     "pipeline/processing/prompts.py", "pipeline/social/hashtags.py"):
            text = (ROOT / path).read_text(encoding="utf-8")
            for topic in INTEREST_CATEGORIES:
                self.assertTrue(re.search(rf"\b{topic}\b", text), f"{topic} missing in {path}")


class Music(unittest.TestCase):
    def test_tracks_exist_need_no_credit_and_match_the_studio(self):
        from pipeline.social import post_reel
        studio = (ROOT / "web/src/components/studio/ReelPreview.tsx").read_text(encoding="utf-8")
        for mood, tracks in post_reel.MUSIC_MOODS.items():
            for name, credit, _ in tracks:
                self.assertIsNone(credit, name)
                self.assertTrue((Path(post_reel.MUSIC_DIR) / name).exists(), name)
                shown = name.replace("../", "/") if name.startswith("../") else f"/music/{name}"
                self.assertIn(f"'{shown}'", studio)
                self.assertTrue((ROOT / "web/public" / shown.lstrip("/")).exists(), shown)


if __name__ == "__main__":
    unittest.main()
