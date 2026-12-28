"""When Facebook refuses a Reel: its reason is shown, no token leaks, and it can be tried again."""
import os
import tempfile
import unittest
from unittest import mock

from pipeline.social import facebook_connect, post_reel
from pipeline.social import telegram_clips as tgc
from tests import test_team
from tests.test_reel_timing import CHAT

real_upload = post_reel.upload_reel
ENV = {"FB_PAGE_ID": "1", "FB_PAGE_TOKEN": "hidden-token"}
EXPIRED = {"error": {"message": "Error validating access token", "code": 190}}


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self.ok, self.body = status, status < 400, body or {}

    def json(self):
        return self.body

    def raise_for_status(self):
        if not self.ok:
            raise post_reel.requests.HTTPError(f"{self.status_code} Error", response=self)


class Refusal(test_team.Team):
    def post(self, *replies):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, path)
        with mock.patch.dict(os.environ, ENV), mock.patch.object(post_reel.requests, "post", side_effect=list(replies)):
            return real_upload(path, "C")

    def test_reasons_without_the_token(self):
        started = Reply(body={"video_id": "v", "upload_url": "http://up"})
        with self.assertRaises(post_reel.FacebookRefused) as e:
            self.post(Reply(400, EXPIRED))
        self.assertIn("Error validating access token", str(e.exception))
        self.assertIn("নতুন টোকেন", str(e.exception))
        with self.assertRaises(post_reel.FacebookRefused):
            self.post(started, Reply(400, {"error": {"message": "bad file"}}))
        with self.assertRaises(post_reel.requests.HTTPError) as e:         # may already be published
            self.post(started, Reply(), Reply(500))
        self.assertNotIsInstance(e.exception, post_reel.FacebookRefused)
        self.assertEqual(self.post(started, Reply(), Reply()), "v")
        with mock.patch.dict(os.environ, ENV), mock.patch.object(post_reel.requests, "get", return_value=Reply(400, EXPIRED)), \
                self.assertRaises(post_reel.FacebookRefused) as e:
            post_reel.instagram_user_id()
        self.assertNotIn("hidden-token", str(e.exception))

    def refuse(self, error):
        with mock.patch.object(tgc, "download_file"), mock.patch.object(post_reel, "upload_reel", side_effect=error), \
                self.assertRaises(type(error)):
            post_reel.telegram_post(self.db, "c1")

    def test_a_refused_reel_can_be_posted_later(self):
        self.story(); self.clip(chat=int(CHAT), status="approved_now")
        self.refuse(post_reel.FacebookRefused("token ended"))
        self.assertEqual(self.status(), "preview_sent")
        self.assertIn("token ended", self.said(CHAT)[-1]["text"])
        self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["a:c1:now", "a:c1:slot", "x:c1"])
        self.press(CHAT, "a:c1:now")
        with mock.patch.object(tgc, "download_file"):
            post_reel.telegram_post(self.db, "c1")
        self.assertEqual((self.status(), len(self.uploads)), ("posted", 1))

    def test_a_helper_hears_it_and_the_owner_gets_the_buttons(self):
        self.story(); self.join("photo"); self.clip(status="approved_now")
        self.refuse(post_reel.FacebookRefused("token ended"))
        self.assertEqual(self.buttons(self.said(test_team.RIMI)[-1]), [])
        self.assertIn("a:c1:now", self.buttons(self.said(CHAT)[-1]))

    def test_an_unclear_failure_is_never_offered_again(self):
        self.story(); self.clip(chat=int(CHAT), status="approved_now")
        self.refuse(post_reel.requests.HTTPError("500"))
        self.assertEqual((self.status(), self.buttons(self.said(CHAT)[-1])), ("failed", []))


class Connect(unittest.TestCase):
    """facebook_connect: a lasting Page token, or a clear reason and nothing saved."""

    def run_it(self, answer="2", **change):
        replies = {"me/permissions": {"data": [{"permission": p, "status": "granted"} for p in facebook_connect.NEEDED]},
                   "oauth/access_token": {"access_token": "long"},
                   "me/accounts": {"data": [{"id": "1", "name": "Other", "access_token": "t1"},
                                            {"id": "2", "name": "Sondesh Express", "access_token": "t2"}]},
                   "debug_token": {"data": {"is_valid": True, "expires_at": 0}},
                   "2": {"instagram_business_account": {"id": "9"}}, **change}

        def get(url, params, timeout):
            reply = replies[url.split(post_reel.GRAPH + "/")[1]]
            return reply if isinstance(reply, Reply) else Reply(body=reply)
        with mock.patch.object(facebook_connect.requests, "get", side_effect=get), mock.patch("builtins.print"):
            return facebook_connect.connect("secret-token", "app", "app-secret", choose=lambda _: answer)

    def test_it(self):
        self.assertEqual(self.run_it(), {"id": "2", "name": "Sondesh Express", "token": "t2"})
        for words, change in (("instagram_basic", {"me/permissions": {"data": []}}), ("no Page", {"me/accounts": {"data": []}}),
                              ("runs out", {"debug_token": {"data": {"is_valid": True, "expires_at": 99}}}),
                              ("not one of", {"answer": "5"}), ("Error validating", {"oauth/access_token": Reply(400, EXPIRED)})):
            with self.subTest(words), self.assertRaises(SystemExit) as e:
                self.run_it(**change)
            self.assertIn(words, str(e.exception))
            self.assertNotIn("secret", str(e.exception))


# the parent's own tests already run in test_team
for name in [n for n in dir(test_team.Team) if n.startswith("test_")]:
    setattr(Refusal, name, None)
del name
