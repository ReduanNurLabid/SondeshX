"""Who may use the Telegram bot: invites, roles, and two people working at once."""
import re
from datetime import datetime, timedelta, timezone
from unittest import mock

from pipeline.social import post_reel, team
from pipeline.social import telegram_clips as tgc
from tests.test_reel_timing import CHAT, Base

RIMI, STRANGER = 77, 99


class Team(Base):
    def setUp(self):
        super().setUp()
        self.calls, self.blocked = [], set()

    def tg(self, method, **params):
        self.calls.append((method, params))
        if str(params.get("chat_id")) in self.blocked:
            raise RuntimeError("Forbidden: bot was blocked by the user")
        if method == "getMe":
            return {"username": "desk_bot"}
        super().tg(method, **params)
        return {"video": {"file_id": "vid"}}

    def said(self, chat):
        return [m for m in self.sent if str(m["chat_id"]) == str(chat)]

    def buttons(self, message):
        return [b["callback_data"] for row in message.get("reply_markup", {}).get("inline_keyboard", []) for b in row]

    def write(self, chat, text="", photo=False, message_id=9, kind="private"):
        msg = {"message_id": message_id, "chat": {"id": chat, "type": kind}, "from": {"first_name": "Rimi", "username": "rimi"}}
        msg.update({"caption": text, "photo": [{"file_id": f"f{chat}"}]} if photo else {"text": text})
        tgc.handle_updates(self.db, [{"update_id": 1, "message": msg}], CHAT)

    def press(self, chat, data):
        tgc.handle_updates(self.db, [{"update_id": 1, "callback_query": {
            "id": "1", "data": data, "message": {"message_id": 5, "chat": {"id": chat}}}}], CHAT)

    def invite(self):
        self.press(CHAT, "t:add")
        return re.search(r"start=(\S+)", self.said(CHAT)[-1]["text"]).group(1)

    def join(self, how="post", chat=RIMI):
        self.write(chat, f"/start {self.invite()}")
        self.press(CHAT, f"t:{how}:{chat}")

    def clip(self, cid="c1", chat=RIMI, status="preview_sent", sid="a"):
        self.db.collection("telegram_clips").document(cid).set(
            {"clip_id": cid, "chat_id": chat, "story_id": sid, "status": status, "preview_file_id": "vid"})

    def status(self, cid="c1"):
        return self.db.collection("telegram_clips").document(cid).get().to_dict()["status"]

    # joining
    def test_strangers_get_no_answer_and_no_access(self):
        self.story()
        for text in ("/start", "/start guess", "/reels", "/team"):
            self.write(STRANGER, text)
        self.write(STRANGER, "x", photo=True)
        for data in ("m:a", "n:a", "t:add", f"t:post:{STRANGER}"):
            self.press(STRANGER, data)
        self.assertEqual([m["text"] for m in self.said(STRANGER)], ["এই লিংকটি আর কাজ করছে না। নতুন লিংক চেয়ে নিন।"])
        self.assertEqual((self.said(CHAT), self.jobs, team.load(self.db)["people"]), ([], [], {}))

    def test_invite_needs_the_owners_yes_and_works_once(self):
        code = self.invite()
        self.write(RIMI, f"/start {code}")
        self.assertIsNone(team.role(self.db, RIMI))
        self.assertIn("Rimi (@rimi)", self.said(CHAT)[-1]["text"])
        self.press(RIMI, f"t:post:{RIMI}")                        # cannot approve themself
        self.assertIsNone(team.role(self.db, RIMI))
        self.press(CHAT, f"t:post:{RIMI}")
        self.assertEqual(team.role(self.db, RIMI), team.PUBLISHER)
        self.write(STRANGER, f"/start {code}")
        self.assertEqual(team.load(self.db)["requests"], {})

    def test_no_and_expired_and_group_invites(self):
        self.join("no")
        self.assertIsNone(team.role(self.db, RIMI))
        old = team.new_invite(self.db, datetime.now(timezone.utc) - timedelta(hours=25))
        self.write(RIMI, f"/start {old}")
        self.write(-5, f"/start {self.invite()}", kind="group")
        self.assertEqual(team.load(self.db)["requests"], {})

    # settings
    def test_owner_changes_and_removes(self):
        self.join("photo")
        self.assertEqual(team.role(self.db, RIMI), team.HELPER)
        self.write(CHAT, "/team")
        self.assertIn(f"t:flip:{RIMI}", self.buttons(self.said(CHAT)[-1]))
        self.press(CHAT, f"t:flip:{RIMI}")
        self.assertEqual(team.role(self.db, RIMI), team.PUBLISHER)
        self.press(CHAT, f"t:del:{RIMI}")
        self.assertIsNone(team.role(self.db, RIMI))
        self.clip()
        self.press(RIMI, "a:c1:now")                              # an old button after removal
        self.assertEqual((self.status(), self.jobs), ("preview_sent", []))

    def test_members_cannot_open_the_settings(self):
        self.join("post")
        self.write(RIMI, "/team")
        self.assertEqual(self.buttons(self.said(RIMI)[-1]), [])
        self.press(RIMI, "t:add")
        self.press(RIMI, f"t:del:{RIMI}")
        self.assertEqual(team.role(self.db, RIMI), team.PUBLISHER)

    # what each role can do
    def test_publisher_posts(self):
        self.story(); self.join("post"); self.clip()
        self.press(RIMI, "a:c1:now")
        self.assertEqual(self.status(), "approved_now")
        self.assertEqual(self.jobs, [{"telegram_post": "c1", "dry_run": "false"}])

    def test_helper_cannot_post_make_or_stop(self):
        self.story(); self.join("photo"); self.clip()
        for data in ("a:c1:now", "a:c1:slot", "m:a", "n:a"):
            self.press(RIMI, data)
        self.assertEqual((self.status(), self.jobs, tgc.rejected_stories(self.db)), ("preview_sent", [], set()))

    def test_helper_cannot_touch_anothers_clip(self):
        self.story(); self.join("photo"); self.clip(chat=int(CHAT))
        self.press(RIMI, "x:c1")
        self.assertEqual(self.status(), "preview_sent")

    def test_helper_list_has_only_photo_buttons(self):
        self.story(); self.join("photo")
        with mock.patch.object(tgc, "reel_candidates", return_value=[
                {**self.db.collection("daily_buzz").document("a").get().to_dict()}]):
            self.write(RIMI, "/reels")
            self.assertEqual(self.buttons(self.said(RIMI)[-1]), ["w:a"])
            self.write(CHAT, "/reels")
            self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["m:a", "w:a"])

    def preview(self):
        def video(chat, path, caption, buttons=None):
            self.videos.append((str(chat), buttons))
            return {"video": {"file_id": "vid"}}
        self.videos = []
        with mock.patch.object(tgc, "send_video", side_effect=video), \
                mock.patch.object(post_reel, "render_photo_reel", return_value=(27.0, {})):
            post_reel.telegram_preview(self.db, "c1", "http://x", "reel.mp4")

    def test_helper_preview_goes_to_the_owner_for_approval(self):
        self.story(); self.join("photo"); self.clip(status="rendering")
        self.db.collection("telegram_clips").document("c1").set({"media_type": "photo", "file_id": "f"}, merge=True)
        self.preview()
        self.assertEqual(self.videos, [(CHAT, tgc.approval_buttons("c1"))])
        copy = [p for m, p in self.calls if m == "sendVideo"]
        self.assertEqual([(p["chat_id"], "reply_markup" in p) for p in copy], [(RIMI, False)])
        self.press(CHAT, "a:c1:now")
        self.assertEqual(self.status(), "approved_now")

    def test_publisher_preview_goes_to_them(self):
        self.story(); self.join("post"); self.clip(status="rendering")
        self.db.collection("telegram_clips").document("c1").set({"media_type": "photo", "file_id": "f"}, merge=True)
        self.preview()
        self.assertEqual([v[0] for v in self.videos], [str(RIMI)])

    def test_posting_tells_the_owner_even_if_the_member_blocked_the_bot(self):
        self.story(); self.join("post"); self.clip(status="approved_now")
        self.blocked = {str(RIMI)}
        with mock.patch.object(tgc, "download_file"):
            post_reel.telegram_post(self.db, "c1")
        self.assertEqual((self.status(), len(self.uploads)), ("posted", 1))
        self.assertIn("Rimi", self.said(CHAT)[-1]["text"])

    # two people at once
    def test_each_person_keeps_their_own_story_and_clip(self):
        self.story("a"); self.story("b"); self.join("post")
        self.press(CHAT, "w:a")
        self.press(RIMI, "w:b")
        self.write(CHAT, photo=True, message_id=9)
        self.write(RIMI, photo=True, message_id=9)               # same number in another chat
        clips = {d.to_dict()["story_id"]: d.to_dict() for d in self.db.collection("telegram_clips").stream()}
        self.assertEqual({s: (c["chat_id"], c["file_ids"]) for s, c in clips.items()},
                         {"a": (CHAT, [f"f{CHAT}"]), "b": (RIMI, [f"f{RIMI}"])})

    def test_same_story_warns_and_posts_once(self):
        self.story(); self.join("post")
        self.press(RIMI, "w:a")
        self.press(CHAT, "w:a")
        self.assertIn("Rimi", self.said(CHAT)[-2]["text"])          # the photo list comes after it
        self.clip("c1", RIMI); self.clip("c2", int(CHAT))
        self.press(RIMI, "a:c1:now")
        self.press(CHAT, "a:c2:now")
        self.assertEqual((self.status("c1"), self.status("c2"), len(self.jobs)), ("approved_now", "preview_sent", 1))

    def test_photo_request_reaches_everyone_with_their_own_buttons(self):
        self.story(); self.join("photo"); self.join("post", chat=78); self.join("post", chat=79)
        self.blocked = {"79"}
        self.assertTrue(tgc.ask_for_photos(self.db, self.db.collection("daily_buzz").document("a").get().to_dict()))
        self.assertEqual(self.buttons(self.said(RIMI)[-1]), ["w:a"])
        self.assertEqual(self.buttons(self.said(78)[-1]), ["w:a", "m:a", "n:a"])
        self.assertEqual(self.buttons(self.said(CHAT)[-1]), ["w:a", "m:a", "n:a"])

    def test_owner_hears_when_a_publisher_stops_a_reel(self):
        self.story(); self.join("post")
        self.press(RIMI, "n:a")
        self.assertIn("a", tgc.rejected_stories(self.db))
        self.assertIn("Rimi", self.said(CHAT)[-1]["text"])

    # permanent buttons
    def labels(self, chat):
        menus = [m["reply_markup"]["keyboard"] for m in self.said(chat) if "keyboard" in m.get("reply_markup", {})]
        return [[b["text"] for row in m for b in row] for m in menus]

    def test_everyone_gets_their_own_buttons_once(self):
        self.join("photo")
        tgc.show_menus(self.db)
        tgc.show_menus(self.db)
        self.assertEqual(self.labels(CHAT), [["🎯 রিলের খবর", "⏳ পরের রিল", "➕ খবর দিন", "❓ সাহায্য", "👥 টিম"]])
        self.assertEqual(self.labels(RIMI), [["🎯 রিলের খবর", "⏳ পরের রিল", "➕ খবর দিন", "❓ সাহায্য"]])
        self.assertEqual(self.labels(STRANGER), [])

    def test_buttons_do_what_the_commands_do(self):
        self.write(CHAT, "👥 টিম")
        self.assertIn("t:add", self.buttons(self.said(CHAT)[-1]))
        with mock.patch.object(tgc, "send_digest", return_value=True) as digest:
            self.write(CHAT, "🎯 রিলের খবর")
        digest.assert_called_once()
        self.write(CHAT, "❓ সাহায্য")
        self.assertIn("/reels", self.said(CHAT)[-1]["text"])
        self.join("post")
        self.write(RIMI, "👥 টিম")                                # typed by a member: still refused
        self.assertEqual(self.buttons(self.said(RIMI)[-1]), [])

    def test_removed_member_loses_the_buttons_and_gets_them_back_on_return(self):
        self.join("post")
        tgc.show_menus(self.db)
        self.press(CHAT, f"t:del:{RIMI}")
        self.assertEqual(self.said(RIMI)[-1]["reply_markup"], {"remove_keyboard": True})
        self.join("post")
        tgc.show_menus(self.db)
        self.assertEqual(len(self.labels(RIMI)), 2)

    def test_a_blocked_member_is_not_retried_but_an_outage_is(self):
        self.join("post")
        self.blocked = {str(RIMI)}
        tgc.show_menus(self.db)
        before = len(self.calls)
        tgc.show_menus(self.db)
        self.assertEqual(len(self.calls), before)
        self.db.collection("admin_config").document("telegram").set({"menus": {CHAT: ""}}, merge=True)
        with mock.patch.object(tgc, "tg", side_effect=tgc.TelegramUnavailable("down")):
            tgc.show_menus(self.db)
        tgc.show_menus(self.db)
        self.assertEqual(len(self.labels(CHAT)), 2)


del Base     # its own tests already run in test_reel_timing
