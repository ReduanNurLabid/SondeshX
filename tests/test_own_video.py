"""A finished video posted as it is: caption, approval, and all four platforms."""
import json
import os
from types import SimpleNamespace
from unittest import mock

from pipeline.social import own_video, post_reel, shorts
from pipeline.social import telegram_clips as tgc
from tests import test_team
from tests.test_reel_timing import CHAT

RIMI = test_team.RIMI
CAPTION = "#ব্রেকিং\nসীমান্ত থেকে ফিরে গেলেন\nবিস্তারিত ভিডিওতে #খবর"
KEYS = {"YT_CLIENT_ID": "i", "YT_CLIENT_SECRET": "s", "YT_REFRESH_TOKEN": "r", "BUFFER_API_KEY": "k", "IG_POSTING": "on"}


class OwnVideo(test_team.Team):
    def setUp(self):
        super().setUp()
        self.out = {}                                     # platform -> what it got
        self.real_check = own_video.check_file

        def youtube(video, title, description, language="bn", privacy="public"):
            self.out["youtube"] = (title, description, language, privacy)
            return "yt1"

        def tiktok(video, caption, test=False):
            self.out["tiktok"] = caption
            return {"id": "b1", "link": "https://tiktok/1", "sent": True}

        def instagram(fb_id, caption, path=None):
            self.out["instagram"] = caption
            return "ig1"
        for p in (mock.patch.dict(os.environ, KEYS), mock.patch.object(shorts, "upload_short", side_effect=youtube),
                  mock.patch.object(shorts, "post_tiktok", side_effect=tiktok),
                  mock.patch.object(post_reel, "post_instagram_reel", side_effect=instagram),
                  mock.patch.object(own_video, "check_file", return_value=45.0),
                  mock.patch.object(tgc, "download_file")):
            p.start()
            self.addCleanup(p.stop)

    def video(self, chat=CHAT, caption="", message_id=9, unique="u1", as_file=False, **about):
        v = {"file_id": f"f{message_id}", "file_unique_id": unique, "file_size": 12_000_000, "mime_type": "video/mp4",
             **({} if as_file else {"duration": 45, "width": 1080, "height": 1920}), **about}
        tgc.handle_updates(self.db, [{"update_id": 1, "message": {
            "message_id": message_id, "chat": {"id": chat, "type": "private"}, "caption": caption,
            "document" if as_file else "video": v}}], CHAT)

    def got(self, cid="9"):
        return self.db.collection("telegram_clips").document(cid).get().to_dict()

    def shown(self):
        """(chat, how it was sent, buttons) of every video sent back for approval."""
        return [(str(p["chat_id"]), m, self.buttons(p)) for m, p in self.calls if m in ("sendVideo", "sendDocument")]

    def approve_buttons(self, cid="9"):
        return [f"a:{cid}:now", f"a:{cid}:slot", f"x:{cid}"]

    def test_with_a_caption_it_goes_to_all_four_unchanged_after_the_yes(self):
        self.video(caption=CAPTION)
        self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["o:9", "x:9"])         # no website story needed
        self.press(CHAT, "o:9")
        self.assertEqual(self.shown(), [(CHAT, "sendVideo", self.approve_buttons())])
        self.assertEqual((self.jobs, self.uploads), ([], []))                       # nothing before the yes
        self.press(CHAT, "a:9:now")
        self.assertEqual(self.jobs, [{"telegram_post": "9", "dry_run": "false"}])   # never a render job
        post_reel.telegram_post(self.db, "9")
        self.assertEqual(self.uploads, [CAPTION])
        self.assertEqual((self.out["instagram"], self.out["tiktok"]), (CAPTION, CAPTION))
        title, text, language, privacy = self.out["youtube"]
        self.assertEqual((title, language, privacy), ("সীমান্ত থেকে ফিরে গেলেন", "bn", "public"))
        self.assertEqual(text, f"{CAPTION}\n\nhttps://sondesh.web.app")
        post = self.db.collection("social_posts").document("tg_9").get().to_dict()
        self.assertEqual((post["story_id"], post["video_id"], post["instagram_media_id"], post["youtube_video_id"], post["tiktok_url"]),
                         (None, "v1", "ig1", "yt1", "https://tiktok/1"))
        self.assertEqual(post["duration_s"], 45.0)
        self.assertEqual(self.got()["status"], "posted")
        post_reel.telegram_post(self.db, "9")                                       # a second job posts nothing
        self.assertEqual(len(self.uploads), 1)

    def test_asks_for_a_missing_caption_and_takes_the_next_message(self):
        self.video()
        self.press(CHAT, "o:9")
        self.assertEqual((self.got()["status"], self.shown()), ("need_caption", []))
        self.write(CHAT, "/next")                                                   # a command is not a caption
        self.assertEqual(self.got()["status"], "need_caption")
        self.write(CHAT, "x" * 2001)
        self.assertEqual(self.got()["status"], "need_caption")
        self.write(CHAT, "ছোট")
        self.assertEqual((self.got()["caption"], self.got()["status"]), ("ছোট", "preview_sent"))
        self.write(CHAT, "এটি আর ক্যাপশন নয়, সাধারণ একটি লেখা")
        self.assertEqual(self.got()["caption"], "ছোট")

    def test_cancelling_ends_the_wait_and_nothing_is_posted(self):
        self.video()
        self.press(CHAT, "o:9")
        self.press(CHAT, "x:9")
        self.write(CHAT, "এটি ক্যাপশন হিসেবে ধরা যাবে না")
        self.assertEqual((self.got()["status"], self.shown()), ("cancelled", []))
        self.press(CHAT, "a:9:now")
        self.assertEqual(self.jobs, [])

    def test_news_and_caption_do_not_mix(self):
        self.video()
        self.press(CHAT, "o:9")
        self.write(CHAT, "➕ খবর দিন")
        self.assertIsNone(own_video.waiting_clip(self.db, CHAT))
        self.assertTrue(tgc.waits_for_news(self.db, CHAT))
        self.video(message_id=10, unique="u2", caption="")                         # a video now belongs to the news
        self.assertIsNone(self.got("10"))

    def test_a_helpers_video_needs_the_owners_yes(self):
        self.join("photo")
        self.calls.clear()
        self.video(RIMI, CAPTION)
        cid = f"{RIMI}-9"
        self.press(RIMI, f"o:{cid}")
        self.assertEqual(self.shown(), [(CHAT, "sendVideo", self.approve_buttons(cid))])
        self.press(RIMI, f"a:{cid}:now")
        self.assertEqual(self.jobs, [])
        self.press(CHAT, f"a:{cid}:now")
        self.assertEqual(len(self.jobs), 1)

    def test_a_publisher_approves_their_own(self):
        self.join("post")
        self.calls.clear()
        self.video(RIMI, CAPTION)
        self.press(RIMI, f"o:{RIMI}-9")
        self.assertEqual([s[0] for s in self.shown()], [str(RIMI)])

    def test_strangers_get_nothing(self):
        self.video(test_team.STRANGER, CAPTION)
        self.press(test_team.STRANGER, f"o:{test_team.STRANGER}-9")
        self.assertEqual((self.db.data.get("telegram_clips", {}), self.jobs), ({}, []))

    def test_unsuitable_videos_are_refused_before_approval(self):
        for n, about in enumerate(({"duration": 91}, {"duration": 2}, {"width": 1920, "height": 1080}, {"mime_type": "video/x-matroska"})):
            with self.subTest(about):
                self.video(caption=CAPTION, message_id=20 + n, unique=f"bad{n}", **about)
                self.press(CHAT, f"o:{20 + n}")
                self.assertEqual((self.got(str(20 + n))["status"], self.shown()), ("cancelled", []))

    def test_sent_as_a_file_stays_a_file_and_is_checked_before_uploading(self):
        self.video(caption=CAPTION, as_file=True)
        self.press(CHAT, "o:9")
        self.assertEqual(self.shown()[0][1], "sendDocument")
        self.press(CHAT, "a:9:now")
        with mock.patch.object(own_video, "check_file", side_effect=ValueError("লম্বালম্বি নয়")), self.assertRaises(ValueError):
            post_reel.telegram_post(self.db, "9")
        self.assertEqual((self.uploads, self.out, self.got()["status"]), ([], {}, "failed"))
        self.assertIn("লম্বালম্বি নয়", self.said(CHAT)[-1]["text"])

    def test_the_same_video_is_not_posted_twice_but_a_failed_one_may_be(self):
        self.video(caption=CAPTION)
        self.press(CHAT, "o:9")
        self.press(CHAT, "a:9:now")
        self.video(caption=CAPTION, message_id=10)
        self.press(CHAT, "o:10")
        self.assertEqual(self.got("10")["status"], "cancelled")
        self.db.collection("telegram_clips").document("9").set({"status": "failed", "post_failed": True}, merge=True)
        self.video(caption=CAPTION, message_id=11)
        self.press(CHAT, "o:11")
        self.assertEqual(self.got("11")["status"], "preview_sent")

    def test_next_slot_posts_it(self):
        self.video(caption=CAPTION)
        self.press(CHAT, "o:9")
        self.press(CHAT, "a:9:slot")
        self.write(CHAT, "⏳ পরের রিল")
        self.assertIn("সীমান্ত থেকে ফিরে গেলেন", self.said(CHAT)[-1]["text"])
        self.slot()
        self.assertEqual((self.uploads, self.got()["status"]), ([CAPTION], "posted"))

    def test_a_platform_that_fails_does_not_stop_the_others(self):
        self.video(caption=CAPTION)
        self.press(CHAT, "o:9")
        self.press(CHAT, "a:9:now")
        with mock.patch.object(post_reel, "post_instagram_reel", side_effect=RuntimeError("ig down")), \
                mock.patch.object(shorts, "upload_short", side_effect=RuntimeError("yt down")):
            post_reel.telegram_post(self.db, "9")
        self.assertEqual((self.uploads, self.out["tiktok"]), ([CAPTION], CAPTION))
        self.assertIn("ig down", self.said(CHAT)[-1]["text"])
        self.assertIn("yt down", self.said(CHAT)[-1]["text"])
        post_reel.retry_instagram(self.db, "latest")
        self.assertEqual(self.out["instagram"], CAPTION)

    def test_the_old_ways_still_work(self):
        self.story()
        self.video(message_id=9)
        self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["o:9", "s:9:0", "x:9"])
        self.press(CHAT, "s:9:0")
        self.assertEqual((self.got()["status"], self.jobs[-1]), ("rendering", {"telegram_clip": "9", "dry_run": "true"}))
        self.write(CHAT, photo=True, message_id=12)                                 # photos never get the button
        self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["s:12:0", "x:12"])
        self.story("a" * 36)
        self.video(caption="https://sondesh.web.app/story/" + "a" * 36, message_id=13)    # a link: its Reel, as before
        self.assertEqual((self.got("13")["status"], self.jobs[-1]["telegram_clip"]), ("rendering", "13"))

    def test_the_file_check_reads_size_length_and_phone_rotation(self):
        def probe(width, height, seconds, **more):
            reply = {"streams": [{"width": width, "height": height, **more}], "format": {"duration": str(seconds)}}
            with mock.patch.object(own_video.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(reply))):
                return self.real_check("v.mp4")
        self.assertEqual(probe(1080, 1920, 45), 45)
        self.assertEqual(probe(1920, 1080, 45, side_data_list=[{"rotation": -90}]), 45)
        for bad in ((1920, 1080, 45), (1080, 1920, 120), (None, None, 45)):
            with self.assertRaises(ValueError):
                probe(*bad)

    def test_english_caption(self):
        story = own_video.as_story({"caption": "Border update\nMore soon"})
        self.assertEqual((shorts.youtube_title(story), story["_lang"]), ("Border update", "en"))


# the parent's own tests already run in test_team
for name in [n for n in dir(test_team.Team) if n.startswith("test_")]:
    setattr(OwnVideo, name, None)
del name
