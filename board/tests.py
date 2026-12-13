import json
import time
from unittest import mock

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from .models import Comment, Report, Vote


def make_client(username, mod=False, staff=False):
    u = User.objects.create_user(username, password="correct-horse-9", is_staff=staff)
    if mod:
        u.groups.add(Group.objects.get_or_create(name="Moderators")[0])
    c = Client()
    c.force_login(u)
    return c


def post(client, body, parent=None, thread="t"):
    return client.post("/api/comments/", {"body": body, "thread": thread, "parent_id": parent},
                       content_type="application/json")


def jpost(client, url, data=None):
    return client.post(url, data or {}, content_type="application/json")


@override_settings(AI_CHECK_ASYNC=False, GROQ_API_KEY="")
class BoardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = make_client("alice")

    def test_deep_nesting_and_pagination(self):
        parent = None
        for i in range(30):
            parent = Comment.objects.create(thread="t", parent=parent, author="x", body=f"c{i}")
        self.assertEqual(post(self.alice, "reply at depth 31", parent=parent.id).status_code, 201)
        root = Comment.objects.filter(parent=None).first()
        for i in range(12):
            Comment.objects.create(thread="t", parent=root, author="x", body=f"s{i}")
        r = self.alice.get(f"/api/comments/?thread=t&parent={root.id}&limit=5").json()
        self.assertEqual((len(r["comments"]), r["has_more"]), (5, True))
        r2 = self.alice.get(f"/api/comments/?thread=t&parent={root.id}&limit=50&after={r['next_after']}").json()
        self.assertEqual(len(r2["comments"]), 13 - 5)
        self.assertFalse(r2["has_more"])

    def test_rate_limit_per_account(self):
        for i in range(5):
            self.assertEqual(post(self.alice, f"hi {i}").status_code, 201)
        r = post(self.alice, "one too many")
        self.assertEqual(r.status_code, 429)
        self.assertGreater(r.json()["retry_after"], 0)

    def test_keyword_filter_hides_until_moderator_acts(self):
        cid = post(self.alice, "you are a stupid idiot").json()["comment"]["id"]
        self.assertEqual(Comment.objects.get(id=cid).status, "pending_review")
        self.assertEqual(Report.objects.filter(source="filter").count(), 1)   # labelled as filter, not AI
        self.assertIn("awaiting moderator", self.alice.get(f"/api/comments/{cid}/").json()["comment"]["body"])
        mod = make_client("mod", mod=True)
        self.assertIn("idiot", mod.get(f"/api/comments/{cid}/").json()["comment"]["body"])

    def test_remove_keeps_replies_and_wipes_body(self):
        parent = post(self.alice, "bad parent").json()["comment"]["id"]
        post(make_client("bob"), "good reply", parent=parent)
        jpost(make_client("carol"), f"/api/comments/{parent}/report/")
        mod = make_client("mod", mod=True)
        rid = mod.get("/api/moderation/queue/").json()["reports"][0]["id"]
        self.assertEqual(jpost(self.alice, f"/api/moderation/reports/{rid}/resolve/", {"action": "remove"}).status_code, 403)
        jpost(mod, f"/api/moderation/reports/{rid}/resolve/", {"action": "remove"})
        self.assertEqual(Comment.objects.get(id=parent).body, "bad parent")        # kept in the database as evidence
        self.assertEqual(self.alice.get(f"/api/comments/{parent}/").json()["comment"]["body"], "[deleted]")
        self.assertEqual(self.alice.get(f"/api/comments/?thread=t&parent={parent}").json()["comments"][0]["body"], "good reply")

    def test_ai_failure_lets_comment_through(self):
        with mock.patch("board.ai.check_comment", side_effect=TimeoutError), mock.patch("board.ai.time.sleep"):
            cid = post(self.alice, "hello").json()["comment"]["id"]
        c = Comment.objects.get(id=cid)
        self.assertEqual((c.status, c.ai_status), ("visible", "unchecked"))

    def test_ai_down_still_catches_obvious_abuse(self):
        with mock.patch("board.ai.check_comment", side_effect=TimeoutError), mock.patch("board.ai.time.sleep"):
            cid = post(self.alice, "you stupid idiot").json()["comment"]["id"]
        self.assertEqual(Comment.objects.get(id=cid).status, "pending_review")
        self.assertEqual(Report.objects.get().source, "filter")


@override_settings(AI_CHECK_ASYNC=False, GROQ_API_KEY="")
class AiReliabilityTests(TestCase):
    def setUp(self):
        self.alice = make_client("alice")

    def test_three_attempts_with_growing_wait(self):
        with mock.patch("board.ai.check_comment", side_effect=TimeoutError) as chk, \
                mock.patch("board.ai.time.sleep") as sleep:
            post(self.alice, "hello")
        self.assertEqual(chk.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])   # waits between tries only

    def test_second_try_can_succeed(self):
        good = {"category": "ok", "confidence": 0.9, "reason": "", "source": "filter"}
        with mock.patch("board.ai.check_comment", side_effect=[TimeoutError, good]), mock.patch("board.ai.time.sleep"):
            cid = post(self.alice, "hello").json()["comment"]["id"]
        self.assertEqual(Comment.objects.get(id=cid).ai_status, "checked")

    def test_recheck_stale_finishes_interrupted_checks(self):
        from datetime import timedelta
        from django.utils import timezone
        from board import ai
        failed = Comment.objects.create(thread="t", author="alice", body="hello", ai_status="unchecked")
        old = Comment.objects.create(thread="t", author="alice", body="you stupid idiot", ai_status="pending")
        Comment.objects.filter(id=old.id).update(created_at=timezone.now() - timedelta(minutes=10))
        fresh = Comment.objects.create(thread="t", author="alice", body="just posted", ai_status="pending")
        self.assertEqual(ai.recheck_stale(), 2)                      # `fresh` may still be in flight: left alone
        self.assertEqual(Comment.objects.get(id=failed.id).ai_status, "checked")
        self.assertEqual(Comment.objects.get(id=old.id).status, "pending_review")
        self.assertEqual(Comment.objects.get(id=fresh.id).ai_status, "pending")

    def test_concurrency_is_capped(self):
        import threading
        from board import ai
        running, peak, lock = [0], [0], threading.Lock()

        def slow(_id):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
        with mock.patch("board.ai.run_check", side_effect=slow):
            ts = [threading.Thread(target=ai._worker, args=(i, False)) for i in range(10)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertLessEqual(peak[0], 3)


@override_settings(AI_CHECK_ASYNC=False, GROQ_API_KEY="test-key")
class GroqTests(TestCase):
    def fake_groq(self, content):
        resp = mock.MagicMock()
        resp.read.return_value = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        resp.__enter__.return_value = resp
        return mock.patch("board.ai.urllib.request.urlopen", return_value=resp)

    def test_groq_flag_creates_ai_report(self):
        alice = make_client("alice")
        with self.fake_groq('{"category":"abuse","confidence":0.93,"reason":"insult"}') as m:
            cid = post(alice, "whatever").json()["comment"]["id"]
        req = m.call_args[0][0]
        self.assertIn("groq.com", req.full_url)
        self.assertEqual(req.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(Comment.objects.get(id=cid).status, "pending_review")
        self.assertEqual(Report.objects.get().source, "ai")

    def test_groq_garbage_is_treated_as_failed_check(self):
        alice = make_client("alice")
        with self.fake_groq('{"category":"banana","confidence":1}'), mock.patch("board.ai.time.sleep"):
            cid = post(alice, "hello").json()["comment"]["id"]
        self.assertEqual(Comment.objects.get(id=cid).ai_status, "unchecked")


@override_settings(AI_CHECK_ASYNC=False, GROQ_API_KEY="")
class VoteAndPresenceTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_vote_toggle_score_and_rules(self):
        ann = make_client("ann")
        cid = post(ann, "nice post").json()["comment"]["id"]
        post(make_client("x1"), "r1", parent=cid); post(make_client("x2"), "r2", parent=cid)
        voters = {u: make_client(u) for u in ("bob", "cat", "dan")}
        vote = lambda c: jpost(c, f"/api/comments/{cid}/vote/")
        self.assertEqual(vote(ann).status_code, 400)
        for c in voters.values():
            vote(c)
        c = vote(voters["bob"]).json()["comment"]
        self.assertEqual((c["score"], c["voted"], c["reply_count"]), (2, False, 2))
        self.assertTrue(voters["cat"].get(f"/api/comments/{cid}/").json()["comment"]["voted"])

    def test_cannot_vote_on_hidden_comment(self):
        cid = post(make_client("ann"), "you stupid idiot").json()["comment"]["id"]
        self.assertEqual(jpost(make_client("bob"), f"/api/comments/{cid}/vote/").status_code, 400)

    def test_presence_and_threads(self):
        from .views import online_users, touch_presence
        touch_presence("room", "ann"); touch_presence("room", "ann"); touch_presence("other", "bob")
        self.assertEqual(online_users("room"), ["ann"])
        post(make_client("ann"), "hello", thread="room")
        names = [t["name"] for t in make_client("zed").get("/api/threads/").json()["threads"]]
        self.assertIn("room", names); self.assertIn("general", names)


@override_settings(AI_CHECK_ASYNC=False, GROQ_API_KEY="")
class AccountSecurityTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_everything_requires_login(self):
        anon = Client()
        for url in ("/api/comments/", "/api/threads/", "/api/moderation/queue/", "/api/auth/me/", "/stream/"):
            self.assertEqual(anon.get(url).status_code, 401, url)
        self.assertEqual(post(anon, "hi").status_code, 401)

    def test_forged_role_and_user_headers_do_nothing(self):
        alice = make_client("alice")
        cid = post(alice, "you stupid idiot").json()["comment"]["id"]
        hdrs = {"HTTP_X_ROLE": "moderator", "HTTP_X_USER": "someoneelse"}
        self.assertEqual(alice.get("/api/moderation/queue/", **hdrs).status_code, 403)
        self.assertIn("awaiting moderator", alice.get(f"/api/comments/{cid}/", **hdrs).json()["comment"]["body"])
        self.assertEqual(Comment.objects.get(id=cid).author, "alice")

    def test_signup_login_logout_flow(self):
        c = Client()
        r = jpost(c, "/api/auth/signup/", {"username": "newbie", "password": "a-long-password-1"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(c.get("/api/auth/me/").json()["user"], {"username": "newbie", "is_moderator": False, "is_admin": False})
        jpost(c, "/api/auth/logout/")
        self.assertEqual(c.get("/api/auth/me/").status_code, 401)
        self.assertEqual(jpost(c, "/api/auth/login/", {"username": "newbie", "password": "nope"}).status_code, 401)
        self.assertEqual(jpost(c, "/api/auth/login/", {"username": "newbie", "password": "a-long-password-1"}).status_code, 200)

    def test_signup_validation(self):
        c = Client()
        make_client("Taken")
        bad = [("ab", "a-long-password-1", 400), ("has space", "a-long-password-1", 400),
               ("taken", "a-long-password-1", 409), ("admin", "a-long-password-1", 409),
               ("fine_name", "short", 400), ("fine_name", "password", 400)]
        for u, p, code in bad:
            cache.clear()   # signup is IP rate limited; reset so each case tests validation, not the limiter
            self.assertEqual(jpost(c, "/api/auth/signup/", {"username": u, "password": p}).status_code, code, (u, p))

    def test_signup_ip_limit(self):
        c = Client()
        codes = [jpost(c, "/api/auth/signup/", {"username": f"user{i}", "password": "a-long-password-1"}).status_code for i in range(6)]
        self.assertEqual(codes, [201] * 5 + [429])

    def test_login_lockout_after_repeated_failures(self):
        make_client("victim")
        c = Client()
        for _ in range(8):
            jpost(c, "/api/auth/login/", {"username": "victim", "password": "wrong"})
        self.assertEqual(jpost(c, "/api/auth/login/", {"username": "victim", "password": "correct-horse-9"}).status_code, 429)

    def test_csrf_enforced(self):
        User.objects.create_user("carl", password="correct-horse-9")
        c = Client(enforce_csrf_checks=True)
        r = c.post("/api/auth/login/", {"username": "carl", "password": "correct-horse-9"}, content_type="application/json")
        self.assertEqual(r.status_code, 403)                                   # no token -> rejected
        c.get("/")                                                              # page sets the csrftoken cookie
        token = c.cookies["csrftoken"].value
        r = c.post("/api/auth/login/", {"username": "carl", "password": "correct-horse-9"},
                   content_type="application/json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200)
        token = c.cookies["csrftoken"].value                                    # rotated on login
        self.assertEqual(c.post("/api/comments/", {"body": "x"}, content_type="application/json").status_code, 403)
        self.assertEqual(c.post("/api/comments/", {"body": "x"}, content_type="application/json", HTTP_X_CSRFTOKEN=token).status_code, 201)

    def test_roles_come_from_admin_flags_and_ban_is_immediate(self):
        regular, staff, mod = make_client("reg"), make_client("stf", staff=True), make_client("mdr", mod=True)
        self.assertEqual([c.get("/api/moderation/queue/").status_code for c in (regular, staff, mod)], [403, 200, 200])
        User.objects.filter(username="mdr").update(is_active=False)             # admin bans the moderator
        self.assertEqual(mod.get("/api/moderation/queue/").status_code, 401)

    def test_author_can_delete_own_comment_replies_survive(self):
        author, other = make_client("author"), make_client("other")
        parent = post(author, "my parent comment").json()["comment"]["id"]
        child = post(other, "a reply to it", parent=parent).json()["comment"]["id"]
        grandchild = post(author, "reply to the reply", parent=child).json()["comment"]["id"]
        self.assertEqual(jpost(other, f"/api/comments/{parent}/remove/").status_code, 403)     # not yours
        self.assertEqual(Comment.objects.get(id=parent).status, "visible")
        self.assertEqual(jpost(author, f"/api/comments/{parent}/remove/").status_code, 200)    # yours
        p = other.get(f"/api/comments/{parent}/").json()["comment"]
        self.assertEqual((p["body"], p["status"]), ("[deleted]", "removed"))
        row = Comment.objects.get(id=parent)
        self.assertEqual(row.body, "my parent comment")                                        # KEPT in the DB as evidence
        self.assertTrue(row.removed_by_author and row.removed_by_name == "author" and row.removed_at)
        mod = make_client("modx", mod=True).get(f"/api/comments/{parent}/").json()["comment"]
        self.assertEqual((mod["body"], mod["removed_by"]), ("my parent comment", "author"))    # moderators can still read it
        self.assertNotIn("my parent comment", json.dumps(other.get("/api/comments/?thread=t").json()))   # users never get it
        kids = other.get(f"/api/comments/?thread=t&parent={parent}").json()["comments"]
        self.assertEqual([k["body"] for k in kids], ["a reply to it"])                         # child stays
        self.assertEqual(Comment.objects.get(id=grandchild).body, "reply to the reply")        # grandchild stays
        self.assertEqual(jpost(author, f"/api/comments/{parent}/remove/").status_code, 200)    # idempotent
        self.assertEqual(jpost(other, f"/api/comments/{parent}/vote/").status_code, 400)       # can't upvote deleted

    def test_moderator_can_remove_any_comment(self):
        cid = post(make_client("a"), "fine comment").json()["comment"]["id"]
        self.assertEqual(jpost(make_client("b"), f"/api/comments/{cid}/remove/").status_code, 403)
        self.assertEqual(jpost(make_client("m", mod=True), f"/api/comments/{cid}/remove/").status_code, 200)
        self.assertEqual(Comment.objects.get(id=cid).body, "fine comment")                     # kept as evidence

    def test_seed_demo_accounts(self):
        from django.core.management import call_command
        from io import StringIO
        with override_settings(DEBUG=True):                     # the test runner forces DEBUG=False
            call_command("seed_demo", stdout=StringIO())
            call_command("seed_demo", stdout=StringIO())        # safe to run twice
        c = Client()
        self.assertEqual(jpost(c, "/api/auth/login/", {"username": "demo_mod", "password": "demo-pass-123"}).status_code, 200)
        self.assertTrue(c.get("/api/auth/me/").json()["user"]["is_moderator"])
        c2 = Client()
        jpost(c2, "/api/auth/login/", {"username": "demo_user", "password": "demo-pass-123"})
        self.assertFalse(c2.get("/api/auth/me/").json()["user"]["is_moderator"])
        with override_settings(DEBUG=False), self.assertRaises(Exception):
            call_command("seed_demo", stdout=StringIO())        # refuses outside development

    def test_admin_panel_closed_to_regular_users(self):
        self.assertEqual(make_client("reg").get("/admin/").status_code, 302)    # redirected to admin login
        self.assertEqual(make_client("stf", staff=True).get("/admin/").status_code, 200)
