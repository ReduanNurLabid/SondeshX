"""The next-Reel button, cancelling at any moment, and news the team asks for."""
import os
import tempfile
from datetime import datetime, timedelta, timezone
from unittest import mock

from pipeline import news_requests, run_pipeline
from pipeline.collectors import photo_url
from pipeline.models import RawArticle
from pipeline.social import post_reel, reel_slot, team
from pipeline.social import telegram_clips as tgc
from tests import test_team
from tests.test_reel_timing import CHAT, ago

RIMI = test_team.RIMI
HEADLINE = "ভাঙ্গায় টোল প্লাজায় এলোপাতাড়ি গুলি ছুড়ল দুর্বৃত্তরা"


def article(title=HEADLINE, url="https://www.prothomalo.com/a1", source="প্রথম আলো"):
    return RawArticle(id="id-" + url[-2:], source=source, url=url, title=title, summary_raw=title, body_text="x",
                      published_at=ago(60), language="bn")


class Desk(test_team.Team):
    def last(self, chat=CHAT):
        return self.said(chat)[-1]

    def hold(self, sid="a"):
        self.story(sid)
        reel_slot.hold(self.db, {"story_id": sid, "daily_buzz": {"title_bn": f"খবর {sid}"}}, True)

    def slot_status(self):
        return reel_slot.get(self.db).get("status")

    # next Reel
    def test_next_shows_the_held_story_and_posts_it_now(self):
        self.hold()
        self.db.collection("social_posts").document("old").set(
            {"platform": "facebook_reel", "posted_at": ago(5), "story_id": "old"})
        self.write(CHAT, "⏳ পরের রিল")
        self.assertEqual(self.buttons(self.last()), ["p:a", "n:a", "w:a"])
        self.assertFalse(tgc.start_due_reel(self.db))
        self.press(CHAT, "p:a")
        self.assertTrue(tgc.start_due_reel(self.db))           # despite the Reel five minutes ago
        self.run_job()
        self.assertEqual((len(self.uploads), self.slot_status()), (1, "posted"))
        self.press(CHAT, "p:a")
        self.assertFalse(tgc.start_due_reel(self.db))

    def test_next_when_nothing_waits_and_for_helpers(self):
        self.write(CHAT, "⏳ পরের রিল")
        self.assertIn("কোনো রিল অপেক্ষায় নেই", self.last()["text"])
        self.join("photo")
        self.hold()
        self.clip("c1", CHAT, "approved_slot", "b")
        self.clip("c2", RIMI, "preview_sent", "c")
        n = len(self.said(RIMI))
        self.db.collection("telegram_clips").document("c2").set({"updated_at": ago(3)}, merge=True)
        self.write(RIMI, "⏳ পরের রিল")
        shown = [self.buttons(m) for m in self.said(RIMI)[n:]]
        self.assertEqual(shown, [[], [], ["x:c2"]])
        self.press(RIMI, "p:a")
        self.assertEqual(self.slot_status(), "waiting")

    def test_next_slot_time(self):
        for hour, want in ((3, 9), (9, 11), (13, 17), (21, 22), (23, 9)):
            now = datetime(2026, 12, 26, hour, 30, tzinfo=timezone.utc) - timedelta(hours=6)
            self.assertEqual((tgc.next_slot_time(now) + timedelta(hours=6)).hour, want)

    # cancelling
    def test_cancel_works_until_upload_and_tells_the_truth_after(self):
        for status in tgc.CAN_CANCEL:
            self.clip(status=status)
            self.press(CHAT, "x:c1")
            self.assertEqual(self.status(), "cancelled")
        for status in ("posting", "posted"):
            self.clip(status=status)
            self.press(CHAT, "x:c1")
            self.assertEqual(self.status(), status)
            self.assertIn("দেরি হয়ে গেছে", self.last()["text"])

    def test_cancel_while_rendering_sends_no_preview(self):
        self.story()
        self.clip(cid="c1", chat=CHAT, status="rendering")
        ref = self.db.collection("telegram_clips").document("c1")
        ref.set({"media_type": "auto"}, merge=True)
        self.while_rendering = lambda: self.press(CHAT, "x:c1") or "video"
        with mock.patch.object(tgc, "deliver_preview") as preview:
            post_reel.telegram_preview(self.db, "c1", "", "out")
            post_reel.telegram_preview(self.db, "c1", "", "out")    # a job that starts after the cancel
        preview.assert_not_called()
        self.assertEqual(self.status(), "cancelled")

    def test_cancelled_clip_is_never_posted_and_posts_only_once(self):
        self.story()
        self.clip(status="approved_now")
        with mock.patch.object(tgc, "download_file"), mock.patch.object(post_reel, "build_caption", return_value="c"):
            self.press(CHAT, "x:c1")
            post_reel.telegram_post(self.db, "c1")
            self.assertEqual(self.uploads, [])
            self.clip(status="approved_now")
            post_reel.telegram_post(self.db, "c1")
            post_reel.telegram_post(self.db, "c1")
        self.assertEqual(len(self.uploads), 1)

    def test_failed_start_gives_the_buttons_back(self):
        self.story()
        self.clip()
        with mock.patch.object(tgc, "dispatch", side_effect=RuntimeError("down")):
            self.press(CHAT, "a:c1:now")
        self.assertEqual(self.status(), "preview_sent")
        self.assertIn("a:c1:now", self.buttons(self.last()))

    def test_no_reel_of_this_story_stops_everything_and_can_be_undone(self):
        self.join("photo")
        self.hold()
        self.clip()
        tgc.set_pending(self.db, RIMI, "a")
        self.press(CHAT, "n:a")
        self.assertEqual((self.slot_status(), self.status()), ("cancelled", "cancelled"))
        self.assertIsNone(tgc.pending_story(self.db, RIMI))
        self.assertIn("a", tgc.rejected_stories(self.db))
        self.assertIn("u:a", self.buttons(self.last()))
        self.press(CHAT, "u:a")
        self.assertNotIn("a", tgc.rejected_stories(self.db))

    def test_double_tap_and_already_posted(self):
        self.story()
        self.press(CHAT, "m:a")
        self.press(CHAT, "m:a")
        self.assertEqual(len(self.jobs), 1)
        self.db.collection("social_posts").document("a").set({"story_id": "a"})
        self.press(CHAT, "m:a")
        self.clip()
        self.press(CHAT, "a:c1:now")
        self.assertEqual((len(self.jobs), self.status()), (1, "preview_sent"))

    # asking for news
    def ask(self, text=HEADLINE, chat=CHAT, message_id=9):
        self.write(chat, "➕ খবর দিন")
        self.write(chat, text, message_id=message_id)
        return news_requests.queued(self.db)

    def test_news_is_taken_once_and_only_after_the_button(self):
        self.write(CHAT, HEADLINE)
        self.assertEqual(news_requests.queued(self.db), [])
        self.assertEqual(len(self.ask()), 1)
        self.assertEqual(len(self.ask(f" {HEADLINE}! ", message_id=10)), 1)
        self.assertEqual(len(self.ask("ছোট", message_id=11)), 1)
        self.assertEqual(len(self.ask("https://www.facebook.com/some/post", message_id=12)), 1)
        self.write(CHAT, "➕ খবর দিন")
        self.write(CHAT, "❓ সাহায্য", message_id=13)              # changed their mind
        self.write(CHAT, "আরেকটি একদম নতুন খবরের শিরোনাম", message_id=14)
        self.assertEqual(len(news_requests.queued(self.db)), 1)

    def test_only_the_sender_and_owner_cancel_news(self):
        self.join("photo")
        rid = self.ask(chat=RIMI)[0]["id"]
        self.assertIn("Rimi", self.last(CHAT)["text"])
        self.join("post", 55)
        self.press(55, f"nx:{rid}")
        self.assertEqual(len(news_requests.queued(self.db)), 1)
        self.press(CHAT, f"nx:{rid}")
        self.assertEqual(news_requests.queued(self.db), [])
        self.assertIn("বাতিল", self.last(RIMI)["text"])

    def find(self, arts, reply=None, published=()):
        ai = {"side_effect": RuntimeError("quota")} if reply is None else {"return_value": reply}
        with mock.patch("pipeline.collectors.rss_fetcher.fetch_rss_candidates", return_value=arts), \
                mock.patch("pipeline.processing.llm.generate_json", **ai):
            return news_requests.find_events(self.db, [], list(published))

    def test_found_by_ai_and_without_it(self):
        self.ask()
        other = article("ঢাকায় টোল প্লাজায় গুলি নিয়ে আলোচনা", "https://www.prothomalo.com/a2")
        for reply in ({"results": [{"request": 1, "articles": [1], "importance": 7, "appeal": 8, "published": None}]}, None):
            (_, event), = self.find([article(), other], reply)
            self.assertEqual([a.url[-2:] for a in event.articles], ["a1"])
        self.assertEqual(event.importance_score, 6.0)

    def test_ai_numbers_written_with_letters(self):
        self.ask()
        reply = {"results": [{"request": "R1", "articles": ["[1]"], "importance": 7, "published": None}]}
        (_, event), = self.find([article("গুলির ঘটনায় ভাঙ্গায় টোল প্লাজায় আতঙ্ক")], reply)
        self.assertEqual(event.importance_score, 7.0)
        reply["results"][0]["published"] = "P1"
        self.assertEqual(self.find([article()], reply, [{"story_id": "a", "daily_buzz": {"title_bn": "x"}}]), [])
        self.assertEqual(news_requests.queued(self.db), [])

    def test_gives_up_after_three_runs_and_says_so(self):
        self.ask()
        texts = []
        for _ in range(4):
            self.assertEqual(self.find([article("সম্পূর্ণ অন্য একটি খবর")]), [])
            n = len(self.sent)
            tgc.deliver_news_results(self.db)
            texts.append(len(self.sent) - n)
        self.assertEqual(texts, [1, 0, 1, 0])
        self.assertIn("তোলা যায়নি", self.last()["text"])

    def test_already_on_the_site_and_weak_sources(self):
        self.story()
        self.ask()
        old = {"story_id": "a", "daily_buzz": {"title_bn": HEADLINE}, "sources": []}
        self.assertEqual(self.find([article()], published=[old]), [])
        tgc.deliver_news_results(self.db)
        self.assertIn("আগে থেকেই", self.last()["text"])
        self.assertEqual(self.buttons(self.last()), ["m:a", "w:a"])
        self.ask(message_id=20)
        self.assertEqual(self.find([article(source="Bangla Tribune")]), [])

    def test_the_whole_team_hears_when_it_is_published(self):
        self.join("photo")
        self.join("post", 55)
        self.story()
        rid = self.ask(chat=RIMI)[0]["id"]
        news_requests.finish(self.db, rid, "published", story_id="a")
        self.assertEqual((tgc.deliver_news_results(self.db), tgc.deliver_news_results(self.db)), (1, 0))
        self.assertEqual(self.buttons(self.last(RIMI)), ["w:a"])
        for chat in (CHAT, 55):
            self.assertIn("Rimi", self.last(chat)["text"])
            self.assertEqual(self.buttons(self.last(chat)), ["m:a", "w:a"])

    def test_links_only_open_outlets_we_follow(self):
        for bad in ("http://127.0.0.1/secret", "https://prothomalo.com.evil.com/news", "https://x@prothomalo.com/news",
                    "https://www.prothomalo.com:8080/news", "file:///etc/passwd", "https://www.prothomalo.com/"):
            self.assertIsNone(news_requests.outlet_for(bad), bad)
        self.assertEqual(news_requests.outlet_for("https://bangla.thedailystar.net/news/x-1")[0], "The Daily Star")

    # the language
    def english(self, sid="a"):
        self.story(sid)
        self.db.collection("daily_buzz").document(sid).set({"daily_buzz": {
            "title_en": "Traffic to 21 districts halted", "lead_en": "Lead.", "bullets_en": ["One.", "Two.", "Three."]},
            "sources": [{"name": "প্রথম আলো"}], "tags": ["Padma Bridge", "সেতু"]}, merge=True)

    def lang_of(self):
        return [d.to_dict().get("lang") for d in self.db.collection("telegram_clips").stream()]

    def test_make_a_reel_asks_the_language(self):
        self.english()
        self.press(CHAT, "m:a")
        self.assertEqual((self.jobs, self.buttons(self.last())), ([], ["m:a:bn", "m:a:en"]))
        self.press(CHAT, "m:a:en")
        self.assertEqual((len(self.jobs), self.lang_of()), (1, ["en"]))

    def test_sent_photos_ask_the_language_and_default_to_bangla(self):
        self.join("photo")
        self.english()
        self.press(RIMI, "w:a")
        self.write(RIMI, photo=True)
        cid = f"{RIMI}-9"
        self.assertEqual((self.jobs, self.status(cid)), ([], "need_lang"))
        self.assertTrue(tgc.clip_in_progress(self.db, "a"))      # no automatic Reel meanwhile
        tgc.start_unanswered(self.db)
        self.assertEqual(self.jobs, [])
        self.press(RIMI, f"l:{cid}:en")                          # a helper may choose
        self.press(RIMI, f"l:{cid}:bn")                          # too late to change
        self.assertEqual((len(self.jobs), self.lang_of()), (1, ["en"]))
        self.db.collection("telegram_clips").document(cid).set({"status": "need_lang", "asked_at": ago(11)}, merge=True)
        tgc.start_unanswered(self.db)
        tgc.start_unanswered(self.db)
        self.assertEqual((len(self.jobs), self.lang_of(), self.status(cid)), (2, ["bn"], "rendering"))

    def test_english_reel_has_no_bangla_and_bangla_is_unchanged(self):
        self.english()
        self.clip()
        ref = self.db.collection("telegram_clips").document("c1")
        for lang, english in (("en", True), ("bn", False)):
            ref.set({"lang": lang}, merge=True)
            _, _, story = post_reel._clip_and_story(self.db, "c1")
            shown = [post_reel.reel_headline(story), *post_reel.reel_points(story), post_reel.build_caption(story),
                     post_reel.instagram_caption(story), post_reel.date_line(story)]
            for text in shown:
                self.assertEqual(not any("\u0980" <= c <= "\u09ff" for c in text), english, text)
        self.assertIn("পুরো খবরের লিংক কমেন্টে", shown[-3])
        self.assertIn("লিংক প্রোফাইলে", shown[-2])

    # what to collect
    def brief(self, reply):
        with mock.patch("pipeline.processing.llm.generate_json", return_value=reply) as ai:
            self.press(CHAT, "w:a")
        return ai

    def test_team_gets_a_list_matching_the_parts_of_the_reel(self):
        self.story()
        reply = {"shots": [{"part": "2", "want": "বন্ধ টোল প্লাজা http://bad.example/x", "where": "ভাঙ্গা", "kind": "video"},
                           {"part": 9, "want": "কিছু"}, {"part": 1, "want": "english only"}, "junk"]}
        self.brief(reply)
        text = self.last()["text"]
        self.assertIn("🎥 ভিডিও বা ছবি: বন্ধ টোল প্লাজা\n📍 কোথায়: ভাঙ্গা", text)
        self.assertNotIn("http://bad", text)
        self.assertEqual(text.count("সরাসরি মেলে"), 2)         # parts 1 and 3 fall back
        self.assertEqual(self.brief(reply).call_count, 0)        # written once per story

    def test_photo_request_carries_the_list_even_without_ai(self):
        self.join("photo")
        self.story()
        story = {**self.db.collection("daily_buzz").document("a").get().to_dict(), "story_id": "a"}
        story["daily_buzz"].update(lead_bn="ক" * 900, bullets_bn=["খ" * 900] * 5)
        self.assertTrue(tgc.ask_for_photos(self.db, story, datetime.now(timezone.utc)))
        for chat in (CHAT, RIMI):
            self.assertIn("যে ছবি বা ভিডিও লাগবে", self.last(chat)["text"])
            self.assertLess(len(self.last(chat)["text"]), 4096)
        n = len(self.said(RIMI))
        self.press(RIMI, "w:a")
        self.assertEqual(len(self.said(RIMI)), n + 1)            # the list is not repeated

    # news with its photo and sources
    FORM = ("**শিরোনাম:** ভাঙ্গায় টোল প্লাজায় গুলি\nকী হয়েছে: গুলি ছোড়া হয়।\n"
            "সূত্র ১: প্রথম আলো https://www.prothomalo.com/bangladesh/abc123\nছবি: রিমি আক্তার")

    def test_prompt_can_be_copied(self):
        self.write(CHAT, "➕ খবর দিন")
        self.assertIn("np:news", self.buttons(self.last()))
        self.press(CHAT, "np:news")
        self.assertIn("<pre>", self.last()["text"])
        self.assertLess(len(self.last()["text"]), 4096)
        self.assertNotIn("Dhaka Post" if news_requests.source_trust("Dhaka Post") >= 3 else "\0", news_requests.prompt())

    def test_form_without_usable_sources_is_refused(self):
        self.assertIn("লিংক নেই", news_requests.problem_with("শিরোনাম: একটি বড় ঘটনা ঘটেছে ঢাকায় আজ"))
        self.assertIn("সূত্র পায়নি", news_requests.problem_with("যাচাই করা যায়নি"))
        self.assertIsNone(news_requests.problem_with(self.FORM))
        self.assertEqual(news_requests.links_in("[a](https://x.com/1) https://y.com/2।"), ["https://x.com/1", "https://y.com/2"])
        self.assertEqual(news_requests.photo_credit(self.FORM), "রিমি আক্তার")
        self.assertEqual(news_requests.photo_credit("ছবি: নেই"), "")

    def test_photo_sent_with_news_becomes_its_reel(self):
        self.join("photo")
        msg = {"message_id": 50, "chat": {"id": int(RIMI)}, "photo": [{"file_id": "F1"}], "caption": self.FORM, "media_group_id": "g"}
        more = {"message_id": 51, "chat": {"id": int(RIMI)}, "photo": [{"file_id": "F2"}], "media_group_id": "g"}
        tgc.handle_updates(self.db, [{"update_id": 1, "message": msg}], CHAT)
        tgc.handle_updates(self.db, [{"update_id": 2, "message": more}], CHAT)       # the album came in two parts
        req = news_requests.queued(self.db)[0]
        self.assertEqual([m["file_id"] for m in req["media"]], ["F1", "F2"])
        self.assertEqual(self.jobs, [])
        self.story("a")
        self.db.collection("daily_buzz").document("a").set({"fact_check": {"status": "passed"}}, merge=True)
        news_requests.finish(self.db, req["id"], "published", story_id="a")
        tgc.deliver_news_results(self.db)
        clip = self.db.collection("telegram_clips").document(f"n{req['id']}").get().to_dict()
        self.assertEqual((clip["file_ids"], clip["credit"], clip["story_id"]), (["F1", "F2"], "রিমি আক্তার", "a"))
        self.assertEqual(len(self.jobs), 1)

    # the hourly run
    def run_news(self, check="passed", while_writing=lambda: None):
        def write(cluster, **_):
            while_writing()
            buzz = mock.Mock(title_en="t", title_bn="t")
            buzz.model_dump.return_value = {"title_en": "t", "title_bn": "t"}
            s = mock.Mock(image_url="u", primary_category="governance_law", daily_buzz=buzz)
            s.model_dump.return_value = {"story_id": cluster.cluster_id, "daily_buzz": {"title_en": "t"}}
            return s
        pushed = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(
                run_pipeline, fetch_rss_candidates=mock.Mock(return_value=[article()]), record_fetch_health=mock.Mock(return_value=[]),
                get_recent_published_stories=mock.Mock(return_value=[]), build_desk_events=mock.Mock(return_value=[]),
                synthesize_story_with_ai=write, scrape_article_details=mock.Mock(return_value={}),
                get_firestore_client=mock.Mock(return_value=self.db),
                fact_check_stories=lambda pairs: [{"status": check, "issues": [], "checked_at": "now"} for _ in pairs],
                push_hourly_buzz_to_firestore=lambda s: pushed.extend(x["story_id"] for x in s) or len(s)), \
                mock.patch.object(run_pipeline.os.path, "dirname", return_value=os.path.join(tmp, "x")), \
                mock.patch("pipeline.processing.news_desk.fetch_trending_titles", return_value=[]), \
                mock.patch("pipeline.collectors.rss_fetcher.fetch_rss_candidates", return_value=[article()]), \
                mock.patch("pipeline.processing.llm.generate_json", side_effect=RuntimeError("quota")):
            run_pipeline.run_hourly_buzz(limit=1)
        return pushed

    def test_hourly_run_publishes_a_requested_story(self):
        rid = self.ask()[0]["id"]
        self.assertEqual(self.run_news(), ["id-a1"])
        self.assertEqual(news_requests.get(self.db, rid)["status"], "published")

    def test_hourly_run_respects_fact_check_and_late_cancel(self):
        rid = self.ask()[0]["id"]
        self.assertEqual(self.run_news(check="failed"), [])
        self.assertEqual(news_requests.get(self.db, rid)["reason"], "fact_check")
        self.assertEqual(self.run_news(while_writing=lambda: news_requests.finish(self.db, rid, "cancelled")), [])

    def test_broken_requests_never_stop_the_news(self):
        self.ask()
        with mock.patch.object(news_requests, "find_events", side_effect=RuntimeError("x")):
            self.assertEqual(self.run_news(), [])

    # text
    def test_english_words_left_in_bangla_are_replaced(self):
        from pipeline.processing import synthesizer
        def fixed(reply, **fields):
            with mock.patch.object(synthesizer, "generate_json", side_effect=[reply]) as ai:
                return synthesizer.fix_stray_english(fields), ai.call_count
        bad, good = "যশোর ২৫০-bed জেনারেল হাসপাতালের মর্গে", "যশোর ২৫০ শয্যার জেনারেল হাসপাতালের মর্গে"
        self.assertEqual(fixed([good], bullets_bn=["এক", bad], lead_en="a 250-bed one"),
                         ({"bullets_bn": ["এক", good], "lead_en": "a 250-bed one"}, 1))
        for reply in (["যশোর ২০০ শয্যার জেনারেল হাসপাতালের মর্গে"], [bad], [], RuntimeError("busy")):   # wrong figure, not fixed, no answer
            self.assertEqual(fixed(reply, lead_bn=bad)[0], {"lead_bn": bad})
        for fine in ("BBC ও iPhone নিয়ে খবর", "prothomalo.com জানিয়েছে", good):
            self.assertEqual(fixed([], lead_bn=fine), ({"lead_bn": fine}, 0))

    # photos
    def test_clean_photo_addresses(self):
        tbs = "https://www.tbsnews.net/sites/default/files/styles/social_ad/public/images/a.jpg"
        with mock.patch.object(photo_url, "_loads", side_effect=[False, True]):
            self.assertIn("/styles/very_big_1/public/", photo_url.site_photo(tbs))
        heavy = {"images/a.jpg": 2_400_000, "very_big_1": 1_500_000, "big_3": 400_000}       # a real PNG photo
        size = lambda u, sizes: next((n for k, n in sizes.items() if f"/{k}/" in u), sizes["images/a.jpg"])
        for sizes, wanted in ((heavy, "/styles/big_3/"), ({**heavy, "big_3": 900_000}, "/files/images/a.jpg")):
            with mock.patch.object(photo_url, "_loads", side_effect=lambda u, limit=0: size(u, sizes) <= limit):
                self.assertIn(wanted, photo_url.site_photo(tbs))        # never the strip while a clean copy exists
        with mock.patch.object(photo_url, "_loads", return_value=False):
            self.assertEqual(photo_url.site_photo(tbs), tbs)
        self.assertEqual(photo_url.original_photo(tbs), "https://www.tbsnews.net/sites/default/files/images/a.jpg")
        self.assertEqual(photo_url.site_photo("https://x.com/a.jpg"), "https://x.com/a.jpg")


for name in [n for n in dir(test_team.Team) if n.startswith("test_")]:
    setattr(Desk, name, None)                  # already run in test_team
del team
