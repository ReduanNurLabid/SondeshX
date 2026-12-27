"""Every member of an event must report the same event before it is used anywhere."""
import contextlib
import io
import unittest
from unittest import mock

from pipeline import run_pipeline
from pipeline.models import RawArticle
from pipeline.processing import event_check, news_desk
from pipeline.processing.deduplicator import cluster_and_tag_articles
from pipeline.processing.fact_check import build_source_text

FARIDPUR = "Tension grips Faridpur's Bhanga after AL violence, BNP stages protest march"
FARIDPUR_BN = "বিজিবির গাড়িতে আগুন, পদ্মা সেতু হয়ে ২১ জেলায় যান চলাচল বন্ধ"
FLORIDA = "Four killed, including three children, in stabbing in Florida apartment"
CUBA_WHY = "Why are tensions high between the US and Cuba right now?"
CUBA = "Cuban President says will not surrender in face of U.S. aggression: reports"
CUBA_DW = "Cuba's president vows 'no surrender' as US tensions rise"
CUBA_BN = "যুক্তরাষ্ট্রের আগ্রাসনের মুখে আত্মসমর্পণ করবে না কিউবা: প্রেসিডেন্ট দিয়াজ-কানেল"
HATHAZARI = "AL activists vandalise police pickup amid flash procession in Hathazari"
NIGERIA = "Crowd crush kills 21 people waiting for food and Christmas gifts in Nigeria"
FLU = "Russia reports sharp rise in flu cases across several regions"
GAZA = "Israeli strikes kill several people in Gaza City overnight"
TEACHERS = "Retired teachers wait years for their pension and welfare money"


def art(title, source="The Business Standard", region="national", summary=None):
    slug = f"{source}-{title}".replace(" ", "-")
    return RawArticle(id=slug, source=source, url=f"https://{source.replace(' ', '').lower()}.example/{slug}",
                      title=title, summary_raw=summary, language="en", region=region)


def story(sid, title_en, sources, title_bn=""):
    return {"story_id": sid, "daily_buzz": {"title_en": title_en, "title_bn": title_bn},
            "sources": [{"name": a.source, "url": a.url, "title": a.title} for a in sources]}


def by_title(*groups):
    """A checker that answers for event 1 with these headline groups, using the labels in the prompt."""
    def reply(prompt, **_):
        label = {t: line[1:line.index("]")] for t in sum(groups, [])
                 for line in prompt.splitlines() if line.startswith("[") and f"] {t}" in line}
        return {"events": [{"event": 1, "groups": [[label[t] for t in g] for g in groups]}]}
    return reply


class Desk(unittest.TestCase):
    def run_desk(self, articles, events, check, published=()):
        """`check` is the second call's reply, a function giving it, or an exception it raises."""
        self.checker = mock.Mock(side_effect=check if isinstance(check, Exception) or callable(check) else [check])
        with mock.patch.object(news_desk, "generate_json", return_value={"events": events}), \
             mock.patch.object(event_check, "generate_json", self.checker), \
             mock.patch.object(news_desk, "fetch_trending_titles", return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()):
            return news_desk.build_desk_events(list(articles), list(published)) or []

    def titles(self, event):
        return [a.title for a in event.articles]

    def test_reports_of_other_events_are_removed_across_languages(self):
        arts = [art(FARIDPUR), art(FLORIDA, "The Hindu International", "international"),
                art(FARIDPUR_BN, "প্রথম আলো"), art(CUBA_WHY, "BBC World News", "international")]
        [event] = self.run_desk(arts, [{"articles": [1, 2, 3, 4], "importance": 8}],
                                by_title([FARIDPUR, FARIDPUR_BN], [FLORIDA], [CUBA_WHY]))
        self.assertEqual({FARIDPUR, FARIDPUR_BN}, set(self.titles(event)))
        self.assertEqual(2, event.desk["outlets"])
        self.assertEqual(2, event.desk["bd_outlets"])
        source_text = build_source_text(event.articles)
        self.assertNotIn("Florida", source_text)
        self.assertNotIn("Cuba", source_text)

    def test_the_lead_is_replaced_when_it_is_the_odd_one_out(self):
        arts = [art(HATHAZARI), art(CUBA, "The Hindu International", "international"),
                art(CUBA_DW, "Deutsche Welle World", "international")]
        [event] = self.run_desk(arts, [{"articles": [1, 2, 3], "importance": 6}],
                                by_title([HATHAZARI], [CUBA, CUBA_DW]))
        self.assertEqual({CUBA, CUBA_DW}, set(self.titles(event)))
        self.assertEqual(event.articles[0].id, event.cluster_id)
        self.assertEqual(event.articles[0].title, event.primary_title)

    def test_only_one_extra_call_and_none_when_there_is_nothing_to_check(self):
        arts = [art(NIGERIA), art(FLU, "BBC World News"), art(GAZA), art(TEACHERS, "প্রথম আলো")]
        self.run_desk(arts, [{"articles": [1, 2], "importance": 6}, {"articles": [3, 4], "importance": 6}],
                      {"events": []})
        self.assertEqual(1, self.checker.call_count)
        self.run_desk(arts, [{"articles": [1], "importance": 6}, {"articles": [3], "importance": 6}], {"events": []})
        self.assertEqual(0, self.checker.call_count)

    def test_failed_check_keeps_only_headlines_that_agree(self):
        arts = [art(NIGERIA), art(FLU, "BBC World News"),
                art("Crowd crush kills 21 people waiting for food and gifts in Nigeria", "Dhaka Tribune")]
        for reply in (RuntimeError("quota"), {"events": []}, ["junk"], {"events": [{"event": 1, "groups": "x"}]},
                      {"events": [{"event": 1, "groups": [["7-1", 3], None]}]}):
            with self.subTest(reply=reply):
                [event] = self.run_desk(arts, [{"articles": [1, 2, 3], "importance": 6}], reply)
                self.assertEqual({arts[0].title, arts[2].title}, set(self.titles(event)))

    def test_failed_check_leaves_one_report_when_no_headlines_agree(self):
        [event] = self.run_desk([art(GAZA), art(TEACHERS, "প্রথম আলো")],
                                [{"articles": [1, 2], "importance": 6}], RuntimeError("quota"))
        self.assertEqual(1, len(event.articles))

    def test_labels_of_another_event_or_used_twice_are_ignored(self):
        arts = [art(NIGERIA), art(FLU, "BBC World News"), art(GAZA), art(TEACHERS, "প্রথম আলো")]
        events = self.run_desk(
            arts, [{"articles": [1, 2], "importance": 6}, {"articles": [3, 4], "importance": 6}],
            {"events": [{"event": 1, "groups": [["1-1", "2-1"], ["1-1", "1-2"]]},
                        {"event": 2, "groups": [["2-1"], ["2-2"]]}]})
        self.assertEqual([1, 1], [len(e.articles) for e in events])

    # Published matches

    def test_wrong_published_number_is_rejected(self):
        paddy = story("paddy", "Farmers can sell unlimited paddy at government rates", [art("Paddy", "Jago News 24")])
        [event] = self.run_desk([art("Light rain is likely in Rangpur and Rajshahi divisions")],
                                [{"articles": [1], "importance": 6, "published": 1}],
                                {"events": [{"event": 1, "groups": [["1-1"], ["1-P1"]]}]}, [paddy])
        self.assertIsNone(event.published_match)

    def test_a_wrong_source_on_a_story_does_not_attract_more(self):
        hathazari = art(HATHAZARI)
        cuba = story("cuba", "Cuba will not surrender in face of US aggression",
                     [art(CUBA, "The Hindu International"), hathazari])
        [event] = self.run_desk([hathazari], [{"articles": [1], "importance": 6}],
                                {"events": [{"event": 1, "groups": [["1-1"], ["1-P1"]]}]}, [cuba])
        self.assertIsNone(event.published_match)

    def test_the_report_a_story_was_written_from_is_always_known(self):
        lead = art(HATHAZARI)
        known = story("h", "Clashes in Hathazari", [lead])
        [event] = self.run_desk([lead], [{"articles": [1], "importance": 6}],
                                {"events": [{"event": 1, "groups": [["1-1"], ["1-P1"]]}]}, [known])
        self.assertIs(known["daily_buzz"], event.published_match["daily_buzz"])
        self.assertTrue(event.match_confirmed)

    def test_confirmed_match_across_languages(self):
        cuba = story("cuba", "Cuba will not surrender in face of US aggression", [art(CUBA, "The Hindu International")])
        for number in (1, "P1"):
            with self.subTest(number=number):
                [event] = self.run_desk([art(CUBA_BN, "প্রথম আলো")],
                                        [{"articles": [1], "importance": 6, "published": number}],
                                        {"events": [{"event": 1, "groups": [["1-1", "1-P1"]]}]}, [cuba])
                self.assertEqual("cuba", event.published_match["story_id"])
                self.assertTrue(event.match_confirmed)

    def test_failed_check_still_blocks_a_repeat_but_does_not_confirm_it(self):
        cuba = story("cuba", "Cuba will not surrender in face of US aggression", [art(CUBA, "The Hindu International")])
        [event] = self.run_desk([art(CUBA_BN, "প্রথম আলো")], [{"articles": [1], "importance": 6, "published": 1}],
                                RuntimeError("quota"), [cuba])
        self.assertEqual("cuba", event.published_match["story_id"])
        self.assertFalse(event.match_confirmed)


class KeywordFallback(unittest.TestCase):
    def test_shared_topic_words_do_not_make_one_event(self):
        same = "Bangladesh Bank raises repo rate to 10 percent to curb inflation"
        arts = [art(same), art(same + " again", "The Daily Star"),
                art("Bangladesh Bank repo rate explained: what borrowers should know", "Dhaka Tribune")]
        for cluster in cluster_and_tag_articles(arts):
            if len(cluster.articles) > 1:
                self.assertEqual({arts[0].title, arts[1].title}, {a.title for a in cluster.articles})
                return
        self.fail("matching reports were not grouped")


class Enrichment(unittest.TestCase):
    """run_hourly_buzz end to end with every outside service replaced."""

    def enriched(self, confirmed):
        event = news_desk.ClusteredEvent(art(FARIDPUR))
        event.matched_categories = ["governance_law"]
        event.desk = {"importance": 8, "bd_outlets": 1, "outlets": 1, "trending": False, "appeal": 5}
        event.published_match = story("s1", "Clashes in Faridpur", [art(FARIDPUR_BN, "প্রথম আলো")])
        event.match_confirmed = confirmed
        rp = run_pipeline
        with mock.patch.object(rp, "fetch_rss_candidates", return_value=[art(FARIDPUR)] * 9), \
             mock.patch.object(rp, "record_fetch_health", return_value=[]), \
             mock.patch.object(rp, "get_recent_published_stories", return_value=[]), \
             mock.patch.object(news_desk, "fetch_trending_titles", return_value=[]), \
             mock.patch.object(rp, "build_desk_events", return_value=[event]), \
             mock.patch.object(rp, "push_hourly_buzz_to_firestore", return_value=0), \
             mock.patch.object(rp, "synthesize_story_with_ai") as write, \
             mock.patch.object(rp, "open", mock.mock_open(), create=True), \
             mock.patch.object(rp, "enrich_story_in_firestore") as enrich, \
             contextlib.redirect_stdout(io.StringIO()):
            rp.run_hourly_buzz(limit=6)
        write.assert_not_called()
        return enrich.called

    def test_sources_are_added_only_to_a_confirmed_match(self):
        self.assertTrue(self.enriched(True))
        self.assertFalse(self.enriched(False))


if __name__ == "__main__":
    unittest.main()
