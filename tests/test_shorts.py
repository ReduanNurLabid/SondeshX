"""YouTube Shorts and the TikTok handoff: after the Reel is out, and never in its way."""
import json
import os
import tempfile
import unittest
from unittest import mock

import requests

from pipeline.social import post_reel, shorts
from tests import test_team
from tests.test_reel_timing import CHAT

RIMI, HELPER = 77, 88
KEYS = {"YT_CLIENT_ID": "cid", "YT_CLIENT_SECRET": "hidden-secret", "YT_REFRESH_TOKEN": "hidden-refresh"}


class Reply:
    def __init__(self, code=200, body=None, headers=None):
        self.status_code, self.body, self.headers = code, body or {}, headers or {}

    def json(self):
        return self.body


def story(title="ঢাকায় বৃষ্টি", lang="bn"):
    return {"story_id": "a", "_lang": lang, "daily_buzz": {"title_bn": title, "title_en": "Rain in Dhaka"}}


class YouTube(unittest.TestCase):
    def setUp(self):
        f = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        f.write(b"0123456789")
        f.close()
        self.video = f.name
        self.addCleanup(os.unlink, f.name)
        self.posts, self.puts, self.got = [], [], []
        self.token = Reply(200, {"access_token": "tok"})
        self.start = Reply(200, {}, {"Location": "https://up"})
        self.answers = [Reply(200, {"id": "yt1"})]
        for p in (mock.patch.dict(os.environ, KEYS), mock.patch.object(shorts.time, "sleep"),
                  mock.patch.object(shorts.requests, "post", side_effect=self.post),
                  mock.patch.object(shorts.requests, "put", side_effect=self.put)):
            p.start()
            self.addCleanup(p.stop)

    def post(self, url, **k):
        self.posts.append((url, k))
        return self.token if url == shorts.TOKEN_URL else self.start

    def put(self, url, data=None, headers=None, **k):
        self.puts.append(headers["Content-Range"])
        if data:
            self.got.append(data.read())
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def upload(self, **k):
        return shorts.upload_short(self.video, "T", "D", **k)

    def test_uploads_public_news_without_the_ai_label(self):
        self.assertEqual(self.upload(), "yt1")
        body = json.loads(self.posts[1][1]["data"])
        self.assertEqual(body["status"], {"privacyStatus": "public", "selfDeclaredMadeForKids": False,
                                          "containsSyntheticMedia": False})
        self.assertEqual(body["snippet"]["categoryId"], "25")
        self.assertEqual(self.got, [b"0123456789"])

    def test_a_broken_connection_continues_where_it_stopped(self):
        self.answers = [requests.ConnectionError("x"), Reply(308, headers={"Range": "bytes=0-3"}), Reply(200, {"id": "yt2"})]
        self.assertEqual(self.upload(), "yt2")
        self.assertEqual(self.puts, ["bytes 0-9/10", "bytes */10", "bytes 4-9/10"])
        self.assertEqual(self.got[-1], b"456789")

    def test_an_upload_that_did_arrive_is_not_sent_twice(self):
        self.answers = [requests.ReadTimeout("x"), Reply(200, {"id": "yt3"})]
        self.assertEqual(self.upload(), "yt3")
        self.assertEqual(len(self.got), 1)

    def test_a_refusal_stops_at_once_and_shows_no_keys(self):
        self.answers = [Reply(403, {"error": {"message": "quota exceeded"}})]
        with self.assertRaisesRegex(RuntimeError, "quota exceeded"):
            self.upload()
        self.token = Reply(400, {"error": "invalid_grant"})
        with self.assertRaisesRegex(RuntimeError, "youtube_connect") as caught:
            self.upload()
        self.assertNotIn("hidden", str(caught.exception))

    def test_texts(self):
        long = shorts.youtube_title(story("শব্দ " * 40))
        self.assertLessEqual(len(long), 100)
        self.assertTrue(long.endswith("শব্দ…"))
        self.assertEqual(shorts.youtube_title(story("ক <খ>")), "ক খ")
        for lang in ("bn", "en"):
            caption = post_reel.build_caption(story(lang=lang))
            youtube, tiktok = shorts.youtube_description(story(lang=lang), caption), shorts.tiktok_caption(story(lang=lang), caption)
            self.assertIn("https://sondesh.web.app/story/a/", youtube)
            self.assertEqual(tiktok, caption)
            custom = "আমার লেখা\n\n" + shorts.reel_language.word(story(lang=lang), "link")
            self.assertIn("sondesh.web.app", shorts.tiktok_caption(story(lang=lang), custom))
            self.assertNotIn("👇", shorts.tiktok_caption(story(lang=lang), custom))
        self.assertLessEqual(len(shorts.youtube_description(story(), "খ" * 6000).encode()), 5000)


class Buffer(unittest.TestCase):
    """TikTok through Buffer, against a pretend Buffer."""

    def setUp(self):
        f = tempfile.NamedTemporaryFile(suffix=".mp4", delete=False)
        f.write(b"0123456789")
        f.close()
        self.video = f.name
        self.addCleanup(os.unlink, f.name)
        self.sent, self.disconnected, self.service = [], False, "tiktok"
        self.created = {"post": {"id": "p1"}}
        self.states = [{"status": "sending"}, {"status": "sent", "externalLink": "https://tiktok/1"}]
        self.upload = Reply(201, {"id": "as1", "status": "ready"})
        for p in (mock.patch.dict(os.environ, {"BUFFER_API_KEY": "hidden-key"}), mock.patch.object(shorts.time, "sleep"),
                  mock.patch.object(shorts.requests, "post", side_effect=self.post)):
            p.start()
            self.addCleanup(p.stop)

    def post(self, url, json=None, data=None, headers=None, **k):
        if url == shorts.BUFFER_UPLOAD:
            self.assertEqual((data.read(), headers["Upload-Length"]), (b"0123456789", "10"))
            return self.upload
        query = json["query"]
        if "organizations" in query:
            body = {"account": {"organizations": [{"id": "o1"}]}}
        elif "channels" in query:
            body = {"channels": [{"id": "c0", "name": "x", "service": "youtube", "isDisconnected": False},
                                 {"id": "c1", "name": "sondeshexpress", "service": self.service, "isDisconnected": self.disconnected}]}
        elif "createPost" in query:
            self.sent.append(json["variables"]["input"])
            if isinstance(self.created, Exception):
                raise self.created
            body = {"createPost": self.created}
        else:
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            if isinstance(state, Exception):
                raise state
            body = {"post": state}
        return Reply(200, {"data": body})

    def test_posts_now_and_waits_until_tiktok_has_it(self):
        self.states.insert(0, requests.ConnectionError("x"))
        self.assertEqual(shorts.post_tiktok(self.video, "C"), {"id": "p1", "link": "https://tiktok/1", "sent": True})
        self.assertEqual(len(self.sent), 1)
        order = self.sent[0]
        self.assertEqual((order["channelId"], order["mode"], order["assets"]), ("c1", "shareNow", [{"video": {"id": "as1"}}]))
        self.assertIs(order["metadata"]["tiktok"]["isAiGenerated"], False)

    def test_failures_say_why_and_show_no_key(self):
        for change, words in (({"disconnected": True}, "disconnected"), ({"service": "x"}, "no TikTok"),
                              ({"upload": Reply(403, {"error": "no scope"})}, "no scope"),
                              ({"created": {"message": "limit reached"}}, "limit reached"),
                              ({"states": [{"status": "error", "error": {"message": "too many"}}]}, "too many")):
            with self.subTest(words), mock.patch.multiple(self, **change):
                with self.assertRaisesRegex(RuntimeError, words) as caught:
                    shorts.post_tiktok(self.video, "C")
                self.assertNotIn("hidden", str(caught.exception))

    def test_no_answer_to_the_order_is_not_called_a_failure(self):
        self.created = requests.ReadTimeout("x")
        with self.assertRaises(shorts.Unsure):
            shorts.post_tiktok(self.video, "C")
        self.assertEqual(len(self.sent), 1)

    def test_still_sending_and_test_mode(self):
        self.states = [{"status": "sending"}]
        self.assertFalse(shorts.post_tiktok(self.video, "C")["sent"])
        self.sent.clear()
        shorts.post_tiktok(self.video, "C", test=True)
        self.assertEqual(self.sent, [])


class Handoff(test_team.Team):
    """Both, through the real posting path."""

    def setUp(self):
        super().setUp()
        self.uploaded = []
        self.fail = None

        def up(video, title, description, language="bn", privacy="public"):
            if self.fail:
                raise RuntimeError(self.fail)
            self.uploaded.append((title, privacy))
            return "yt1"
        for p in (mock.patch.dict(os.environ, KEYS), mock.patch.object(shorts, "upload_short", side_effect=up),
                  mock.patch("pipeline.social.telegram_clips.send_video", side_effect=self.send_video),
                  mock.patch("pipeline.social.telegram_clips.download_file")):
            p.start()
            self.addCleanup(p.stop)
        self.story()
        self.join("post", RIMI)
        self.join("photo", HELPER)
        self.calls.clear()
        self.sent.clear()

    def send_video(self, chat, path, caption, buttons=None):
        return self.tg("sendVideo", chat_id=chat, caption=caption, reply_markup={"inline_keyboard": buttons or []})

    def tg(self, method, **params):
        return {**super().tg(method, **params), "message_id": 500 + len(self.calls)}

    def videos(self):
        return [str(p["chat_id"]) for m, p in self.calls if m == "sendVideo"]

    def run_reel(self, *extra):
        with mock.patch("sys.argv", ["post_reel", "--story-id", "a", *extra]), mock.patch("sys.stdout", None):
            post_reel.main()

    def post(self, doc="a"):
        return self.db.collection("social_posts").document(doc).get().to_dict()

    def test_goes_to_youtube_and_to_the_people_who_may_publish(self):
        self.run_reel()
        self.assertEqual(self.uploaded, [("খবর a", "public")])
        self.assertEqual(self.post()["youtube_video_id"], "yt1")
        self.assertEqual(self.videos(), [CHAT, str(RIMI)])
        self.assertIn("youtube.com/shorts/yt1", self.said(CHAT)[-1]["text"])

    def test_a_youtube_failure_is_told_and_stops_nothing(self):
        self.fail = "quota exceeded"
        self.run_reel()
        self.assertEqual(self.post()["video_id"], "v1")
        self.assertIn("quota exceeded", self.said(CHAT)[-1]["text"])
        self.assertEqual(len(self.videos()), 2)

    def test_someone_who_blocked_the_bot_does_not_stop_the_others(self):
        self.blocked = {CHAT}
        self.run_reel()
        self.assertEqual([m["chat"] for m in self.post()["tiktok_messages"]], [str(RIMI)])

    def test_posted_button_works_once_and_clears_for_everyone(self):
        self.run_reel()
        self.calls.clear()
        self.press(RIMI, "tk:a")
        self.assertEqual([str(p["chat_id"]) for m, p in self.calls if m == "editMessageCaption"], [CHAT, str(RIMI)])
        first = self.post()["tiktok_posted_at"]
        self.press(CHAT, "tk:a")
        self.assertEqual(self.post()["tiktok_posted_at"], first)
        self.assertIn("Rimi", self.said(CHAT)[-1]["text"])
        self.press(CHAT, "tk:gone")
        self.press(999, "tk:a")

    def with_buffer(self, result):
        for p in (mock.patch.dict(os.environ, {"BUFFER_API_KEY": "k"}),
                  mock.patch.object(shorts, "post_tiktok", side_effect=[result])):
            p.start()
            self.addCleanup(p.stop)

    def test_automatic_tiktok_needs_no_hands(self):
        self.with_buffer({"id": "p1", "link": "https://tiktok/1", "sent": True})
        self.run_reel()
        self.assertEqual(self.videos(), [])
        self.assertEqual(self.post()["tiktok_url"], "https://tiktok/1")
        self.assertIn("https://tiktok/1", self.said(CHAT)[-1]["text"])

    def test_the_team_takes_over_when_tiktok_fails(self):
        for err, words in ((RuntimeError("too many"), "হাতে পোস্ট"), (shorts.Unsure("x"), "আগে দেখে নিন")):
            self.calls.clear()
            with mock.patch.dict(os.environ, {"BUFFER_API_KEY": "k"}), mock.patch.object(shorts, "post_tiktok", side_effect=err):
                shorts.share(self.db, "a", story(), "reel.mp4", "C")
            self.assertEqual(self.videos(), [CHAT, str(RIMI)])
            self.assertIn(words, [p["caption"] for m, p in self.calls if m == "sendVideo"][0])

    def test_team_footage_never_goes_to_tiktok_by_itself(self):
        self.with_buffer(AssertionError("must not post"))
        shorts.share(self.db, "a", story(), "reel.mp4", "C", auto=False)
        self.assertEqual((self.uploaded, len(self.videos())), ([], 2))

    def test_off_switches(self):
        with mock.patch.dict(os.environ, {"YT_POSTING": "off", "TIKTOK_HANDOFF": "off"}):
            self.run_reel()
        self.assertEqual((self.uploaded, self.videos()), ([], []))

    def test_practice_posts_nothing_and_the_share_test_stays_private(self):
        self.run_reel("--dry-run")
        self.assertEqual((self.uploaded, self.videos()), ([], []))
        self.run_reel("--dry-run", "--share-test")
        self.assertEqual((self.uploaded, self.videos()), ([("খবর a", "private")], [CHAT]))
        self.assertIsNone(self.post())

    def test_team_footage_waits_for_a_person_on_youtube(self):
        for kind, expected in (("video", 0), ("photo", 1)):
            self.clip(kind, status="approved_now")
            self.db.collection("telegram_clips").document(kind).set({"media_type": kind}, merge=True)
            post_reel.telegram_post(self.db, kind)
            self.assertEqual(len(self.uploaded), expected)
            self.assertTrue(self.post(f"tg_{kind}")["tiktok_messages"])


# the parent's own tests already run in test_team
for name in [n for n in dir(test_team.Team) if n.startswith("test_")]:
    setattr(Handoff, name, None)
del name

if __name__ == "__main__":
    unittest.main()
