"""Breaking news alerts, and alerts for Reels that take off."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from pipeline import breaking
from pipeline.models import RawArticle
from pipeline.social import post_reel, reel_script, winners
from pipeline.social import telegram_clips as tgc
from tests import test_team
from tests.test_reel_timing import CHAT, ago

NOW = datetime(2026, 12, 27, 14, 0, tzinfo=timezone.utc)       # 8 in the evening in Bangladesh
KILLED = "যশোরে গোলাগুলিতে পুলিশের এসআই নিহত"
YES = {"group": 1, "one_event": True, "happened": True, "published": None, "score": 8, "region": "national",
       "category": "governance_law", "appeal": 9}


def report(title, outlet, minutes=20, source="প্রথম আলো", now=NOW, readable=True):
    at = now - timedelta(minutes=minutes)
    art = RawArticle(id=f"id-{outlet}", source=source, url=f"https://{outlet}/{minutes}", title=title, summary_raw=title,
                     published_at=at.isoformat(), language="bn") if readable else None
    return breaking._report(title, outlet, outlet, at, art)


OTHER = [report(f"অন্য খবর {w} নিয়ে আলোচনা সভা", f"o{i}", readable=False) for i, w in enumerate(("কৃষি", "শিক্ষা", "ক্রীড়া", "বাণিজ্য", "আবহাওয়া"))]


class Breaking(test_team.Team):
    def setUp(self):
        super().setUp()
        self.reports = [report(KILLED, "a"), report(KILLED + ", আহত পাঁচ", "b"), report("যশোরে পুলিশের এসআই নিহত গোলাগুলিতে", "c"), *OTHER]
        self.answer, self.written, self.asked = dict(YES), [], []
        for p in (mock.patch.object(breaking, "headlines", side_effect=lambda now: self.reports),
                  mock.patch.object(breaking, "news_run_active", side_effect=lambda: self.busy),
                  mock.patch.object(breaking, "verdicts", side_effect=self.judge),
                  mock.patch.object(breaking, "write_story", side_effect=self.write_story),
                  mock.patch("pipeline.storage.firebase_service.get_recent_published_stories", side_effect=lambda **k: self.published)):
            p.start()
            self.addCleanup(p.stop)
        self.busy, self.published = False, []

    def judge(self, groups, published):
        self.asked.append(groups)
        return {n: self.answer for n in range(len(groups))}

    def write_story(self, arts, answer, group, story_id=None, save=True):
        sid = story_id or f"n{len(self.written)}"
        self.written.append(sid)
        self.story(sid)
        return {"story_id": sid, "daily_buzz": {"title_bn": KILLED}, "breaking": {"outlets": breaking.outlets(group), "first_report": group[0]["at"].isoformat()}}

    def state(self):
        return self.db.collection("admin_config").document("breaking").get().to_dict()

    def check(self, minutes=0):
        return breaking.check(self.db, NOW + timedelta(minutes=minutes))

    def test_three_newspapers_make_an_alert_once(self):
        self.join("post")
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["m:n0", "w:n0", "n:n0"])
        self.assertIn("৩টি সংবাদমাধ্যম", self.said(CHAT)[-1]["text"])
        self.assertEqual(self.buttons(self.said(test_team.RIMI)[-1]), ["m:n0", "w:n0", "n:n0"])
        self.assertEqual((self.check(3), self.check(12)), (0, 0))
        self.assertEqual((len(self.written), self.jobs), (1, []))     # nothing is made or posted by itself

    def test_a_helper_gets_only_the_photo_button(self):
        self.join("photo")
        self.check()
        self.assertEqual(self.buttons(self.said(test_team.RIMI)[-1]), ["w:n0"])

    def test_two_newspapers_or_the_same_one_twice_are_not_enough(self):
        self.reports = [report(KILLED, "a"), report(KILLED, "b", 30), report(KILLED + " আজ", "b"), *OTHER]
        self.assertEqual((self.check(), self.asked), (0, []))

    def test_old_reports_do_not_count(self):
        self.reports[0] = report(KILLED, "a", 100)
        self.assertEqual((self.check(), self.asked), (0, []))

    def test_no_report_we_can_open_from_a_trusted_newspaper(self):
        self.reports = [report(KILLED, "a", readable=False), report(KILLED, "b", source="Bangla Tribune"), report(KILLED, "c", readable=False), *OTHER]
        self.assertEqual((self.check(), self.asked), (0, []))

    def test_turned_down_is_asked_again_only_when_many_more_carry_it(self):
        self.answer["score"] = 7
        self.assertEqual((self.check(), self.check(10), len(self.asked)), (0, 0, 1))
        self.reports += [report(KILLED, x) for x in "def"]
        self.answer["score"] = 8
        self.assertEqual((self.check(20), len(self.asked)), (1, 2))

    def test_rules_for_what_is_breaking(self):
        group = self.reports[:3]
        night = NOW + timedelta(hours=6)                            # 2 at night
        for change, now, want in (({}, NOW, True), ({"happened": False}, NOW, False), ({"one_event": False}, NOW, False),
                                  ({"published": "P2"}, NOW, False), ({"score": 7}, NOW, False), ({"score": None}, NOW, False),
                                  ({"region": "international"}, NOW, False), ({}, night, False), ({"score": 9}, night, True)):
            self.assertEqual(breaking.is_breaking({**YES, **change}, group, now), want, change)

    def test_four_a_day_but_never_a_story_of_the_year(self):
        self.db.collection("admin_config").document("breaking").set({"alerts": {
            f"x{i}": {"at": (NOW - timedelta(hours=1)).isoformat(), "titles": ["ভিন্ন"], "answer": YES} for i in range(4)}})
        self.assertEqual(self.check(), 0)
        self.reports = [report("ঢাকায় শক্তিশালী ভূমিকম্প বহু ভবন ধসে পড়েছে", x) for x in "abc"] + OTHER
        self.answer["score"] = 9
        self.assertEqual(self.check(10), 1)

    def test_waits_while_the_hourly_news_runs_and_skips_what_it_published(self):
        self.busy = True
        self.assertEqual((self.check(), self.asked), (0, []))
        self.busy, self.published = False, [{"story_id": "p", "daily_buzz": {"title_bn": KILLED}, "sources": []}]
        self.assertEqual((self.check(10), self.asked), (0, []))

    def test_a_story_that_cannot_be_written_sends_nothing(self):
        with mock.patch.object(breaking, "write_story", return_value=None):
            self.assertEqual(self.check(), 0)
        self.assertEqual(self.said(CHAT), [])

    def test_changed_facts_make_the_waiting_preview_again(self):
        self.check()
        self.clip("c1", CHAT, "preview_sent", "n0")
        self.reports.append(report("যশোরে গোলাগুলিতে পুলিশের এসআই ও কনস্টেবল নিহত", "d", -5))
        with mock.patch.object(breaking, "_changed", return_value="নিহত দুজন"):
            self.check(10)
        self.assertEqual((self.written, self.status()), (["n0", "n0"], "cancelled"))
        new = [d.to_dict() for d in self.db.collection("telegram_clips").stream() if d.id != "c1"]
        self.assertEqual([(c["status"], "preview_file_id" in c) for c in new], [("rendering", False)])
        self.assertEqual(self.jobs[-1]["telegram_clip"], new[0]["clip_id"])
        self.assertIn("নিহত দুজন", self.said(CHAT)[-1]["text"])

    def test_same_facts_leave_the_preview_alone(self):
        self.check()
        self.clip("c1", CHAT, "preview_sent", "n0")
        self.reports.append(report("যশোরে গোলাগুলিতে পুলিশের এসআই নিহত, শোক", "d", -5))
        with mock.patch.object(breaking, "_changed", return_value=None):
            self.check(10)
        self.assertEqual((self.written, self.status()), (["n0"], "preview_sent"))

    def test_the_automatic_reel_lets_a_breaking_one_go_first(self):
        from pipeline.social import reel_slot
        self.story("held")
        reel_slot.hold(self.db, {"story_id": "held", "daily_buzz": {"title_bn": "খবর"}}, True)
        self.make_due()
        self.db.collection("admin_config").document("breaking").set({"alerts": {"n0": {"at": ago(10), "titles": [], "answer": YES}}})
        self.clip("c1", CHAT, "preview_sent", "n0")
        self.db.collection("telegram_clips").document("c1").set({"created_at": ago(5)}, merge=True)
        self.assertFalse(tgc.start_due_reel(self.db))
        self.db.collection("telegram_clips").document("c1").set({"created_at": ago(50)}, merge=True)
        self.assertTrue(tgc.start_due_reel(self.db))

    def test_the_reel_says_how_many_newspapers_and_that_it_may_change(self):
        story = {"story_id": "a", "daily_buzz": {"title_bn": KILLED, "hook_bn": KILLED, "bullets_bn": ["এক", "দুই", "তিন"]}}
        says = lambda s: [x["say"] for x in reel_script.write(self.db, s)["scenes"]]
        self.assertNotIn("সংবাদমাধ্যম", " ".join(says(story)))
        self.assertIn("৪টি সংবাদমাধ্যম", says({**story, "breaking": {"outlets": 4}})[-2])

    def test_newsroom_names(self):
        for url, want in (("https://bangla.bdnews24.com/x", "bdnews24"), ("https://www.prothomalo.com", "prothomalo"),
                          ("https://www.facebook.com/x", None), ("https://notprothomalo.com", None), (None, None)):
            self.assertEqual(breaking.newsroom(url), want)


class Winners(test_team.Team):
    def setUp(self):
        super().setUp()
        for i in range(6):
            self.reel(f"old{i}", 60 * 24 * (3 + i), 300 + i)

    def reel(self, sid, minutes_ago, plays, headline="যশোরে গোলাগুলিতে পুলিশের এসআই নিহত"):
        self.reel_posted(minutes_ago, sid, headline=headline, video_id="v" + sid, story_published_at=ago(minutes_ago + 60), insights={"plays": plays})

    def test_a_reel_that_takes_off_is_told_once(self):
        self.reel("hit", 300, 5200)
        self.reel("fair", 200, 1500)
        self.assertEqual((winners.run(self.db), winners.run(self.db)), (1, 0))
        said = [m["text"] for m in self.said(CHAT)]
        self.assertEqual(len(said), 2)
        self.assertIn("৫,২০০ ভিউ", said[0])
        self.assertIn("ফলো করুন", said[1])

    def test_far_above_usual_counts_not_just_the_number(self):
        for i in range(6):
            self.reel(f"old{i}", 60 * 24 * (3 + i), 1000)
        self.reel("hit", 300, 4000)
        self.assertEqual(winners.run(self.db), 0)

    def test_newer_stories_on_the_event_are_offered_and_preferred(self):
        self.reel("hit", 300, 5200)
        self.story("next", importance=6.5, title="যশোরে গোলাগুলিতে পুলিশের এসআই নিহতের ঘটনায় গ্রেপ্তার ৩")
        self.story("big", importance=9.0, title="বাজেট ঘোষণা", category="economy_business")
        with mock.patch("pipeline.processing.llm.generate_json", return_value={"same": [1]}):
            winners.run(self.db)
        self.assertEqual(self.buttons(self.said(CHAT)[0]), ["m:next"])
        self.assertEqual(winners.follow_ups(self.db), {"next"})
        with mock.patch("pipeline.social.reel_photos.collect", return_value=[{"src": "x"}]):      # its photo may be shown
            self.assertEqual(post_reel.pick_story(self.db)["story_id"], "next")
        self.reel("next", 100, 10)
        self.reel_posted(50, "again", story_id="next")
        self.assertEqual(winners.follow_ups(self.db), set())           # two went out today

    def test_off_and_nobody_to_tell(self):
        self.reel("hit", 300, 5200)
        with mock.patch.dict(os.environ, {"WINNER_ALERTS": "off"}):
            self.assertEqual(winners.run(self.db), 0)
        with mock.patch.dict(os.environ, {"TELEGRAM_CHAT_ID": ""}):
            self.assertEqual(winners.run(self.db), 0)
        self.assertEqual(winners.run(self.db), 1)


class FactCheckAnswers(unittest.TestCase):
    def check(self, reply, stories=1):
        from pipeline.processing import fact_check
        buzz = mock.Mock(hook_bn="x")
        with mock.patch.object(fact_check, "generate_json", return_value=reply), mock.patch("builtins.print"), \
                mock.patch.object(fact_check, "_story_fields", return_value={"title_bn": "x"}), \
                mock.patch.object(fact_check, "build_source_text", return_value="x"):
            return [r["status"] for r in fact_check.fact_check_stories([(mock.Mock(daily_buzz=buzz), [])] * stories)]

    def test_shapes_the_model_really_uses(self):
        bad = [{"field": "title_bn", "claim": "ভুল", "why": "x"}]
        for reply, want in (({"results": [{"story": 1, "unsupported": []}]}, "passed"), ({"unsupported": []}, "passed"),
                            ([{"story": "STORY 1", "unsupported": []}], "passed"), ({"unsupported": bad}, "failed"),
                            ({"results": []}, "unchecked"), ({"results": None}, "unchecked"), ({}, "unchecked"), ("ok", "unchecked")):
            self.assertEqual(self.check(reply), [want], reply)

    def test_an_unnumbered_answer_never_passes_one_of_several(self):
        self.assertEqual(self.check([{"unsupported": []}], 2), ["unchecked", "unchecked"])
