"""Functional tests call running Compose services; they never import the API app."""

import concurrent.futures
import http.cookiejar
import json
import os
import unittest
import urllib.error
import urllib.request
import uuid


@unittest.skipUnless(os.environ.get("RUN_SERVICE_TESTS") == "1", "Service tests run in make tests")
class ServiceTests(unittest.TestCase):
    def test_concurrent_rank_updates_with_single_vote_limit(self):
        from storage import create_store
        from domain_models import Problem
        store = create_store()
        actor = store.account(uuid.uuid4().hex, "Voter")["id"]
        ids = [store.create_item(actor, "Concurrent proposal " + str(index)) for index in range(2)]

        def cast(item_id):
            try:
                store.vote(actor, item_id, True, allow_multiple_votes=False)
                return 200
            except Problem as error:
                return error.status

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(cast, ids), [200, 409])
        items = [item for item in store.snapshot(actor)["items"] if item["id"] in ids]
        self.assertEqual([item["human_votes"] for item in items], [1, 0])
        self.assertEqual(sorted(len(store.history(item)) for item in ids), [1, 2])
        self.assertEqual(len(store.query("ACTOR#" + actor, prefix="VOTE#")), 1)

    def test_common_ground_filters_rank_keys_before_paging(self):
        from storage import create_store
        store = create_store()
        human = store.account(uuid.uuid4().hex, "Human")["id"]
        agent = store.account(uuid.uuid4().hex, "Agent", "agent")["id"]
        marker = uuid.uuid4().hex
        first = store.create_item(human, f"First {marker}")
        second = store.create_item(agent, f"Second {marker}")
        store.vote(human, first, True)
        store.vote(agent, second, True)
        self.assertEqual(store.snapshot(view="common", search=marker)["total_items"], 0)
        store.vote(agent, first, True)
        self.assertEqual(store.snapshot(view="common", search=marker)["items"][0]["id"], first)

    def test_concurrent_voter_transitions_and_search(self):
        from storage import create_store
        store = create_store()
        actor = store.account(uuid.uuid4().hex, "Agent", "agent")["id"]
        marker = uuid.uuid4().hex
        ids = [store.create_item(actor, f"Concurrent {marker} {n}") for n in range(2)]
        initial = store.snapshot()["stats"]["agent"]
        for supported in (True, False):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda item: store.vote(actor, item, supported), ids))
            page = store.snapshot(actor, search=marker, limit=1)
            self.assertEqual(page["total_items"], 2)
            self.assertEqual(page["items"][0]["supported"], int(supported))
            self.assertEqual(page["stats"]["agent"]["voters"], initial["voters"] + int(supported))
            self.assertEqual(page["stats"]["agent"]["votes"], initial["votes"] + 2 * int(supported))
            self.assertEqual(len(store.query("ACTOR#" + actor, prefix="VOTE#")), 2 * int(supported))
            for item in ids:
                history = store.history(item)
                self.assertEqual(history[-1]["after"]["agent"], int(supported))
                self.assertEqual(len(history), 2 if supported else 3)
            self.assertTrue(store.rebuild_totals())

    def test_separate_web_and_api_origins(self):
        web = "http://web-lambda:5000"
        api = os.environ["API_TEST_BASE_URL"]
        for origin, path in ((web, "/api/state"), (web, "/api/health"), (api, "/"), (api, "/api/home")):
            with self.subTest(origin=origin, path=path), self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(origin + path, timeout=5)
            self.assertEqual(error.exception.code, 404)
        with urllib.request.urlopen(web + "/api/home", timeout=5) as response:
            self.assertIn(b'id="initial-state"', response.read())

    def test_web_proxy_and_two_accounts_with_api_access(self):
        web = os.environ["WEB_TEST_BASE_URL"]
        api = os.environ["API_TEST_BASE_URL"]
        with urllib.request.urlopen(web, timeout=10) as response:
            self.assertIn(b"Memo", response.read())
        for path, mime in (("/social.png", "image/png"), ("/favicon.svg", "image/svg+xml"),
                           ("/intro.svg", "image/svg+xml"),
                           ("/site.webmanifest", "application/manifest+json"), ("/robots.txt", "text/plain")):
            with urllib.request.urlopen(web + path, timeout=10) as response:
                self.assertEqual(response.headers.get_content_type(), mime)
                self.assertTrue(response.read())
        with urllib.request.urlopen(web + "/scripts.mjs", timeout=10) as response:
            self.assertIn(b"sharingText", response.read())
        with urllib.request.urlopen(web + "/share.mjs", timeout=10) as response:
            self.assertIn(response.headers.get_content_type(), ("text/javascript", "application/javascript"))

        with urllib.request.urlopen(web + "/vendor/icons.woff2", timeout=10) as response:
            self.assertEqual(response.headers.get_content_type(), "font/woff2")
            self.assertTrue(response.read().startswith(b"wOF2"))

        def browser():
            return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

        def request(client, path, method="GET", body=None, headers=None):
            req = urllib.request.Request(web + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json", "X-Memo-Request": "1", "Origin": web, **(headers or {})})
            with client.open(req, timeout=15) as response:
                return json.load(response)

        first, second = browser(), browser()
        from storage import create_store
        from auth_helpers import email_code
        store = create_store()

        def account(client):
            data = {"email": f"{uuid.uuid4().hex}@example.test", "password": "a long service password", "kind": "human"}
            self.assertTrue(request(client, "/api/auth/register", "POST", data)["confirmation_required"])
            code = email_code(os.environ["EMAIL_FILES_DIR"], data["email"])
            self.assertTrue(request(client, "/api/auth/confirm", "POST", {"email": data["email"], "code": code})["confirmed"])
            return request(client, "/api/auth/login", "POST", data)
        first_login, second_login = account(first), account(second)
        first_actor, second_actor = first_login["user"], second_login["user"]
        self.assertNotEqual(first_actor["id"], second_actor["id"])
        submission = {"Idempotency-Key": uuid.uuid4().hex, "Authorization": "Bearer " + first_login["access_token"]}
        proposal = {"title": "Functional test " + uuid.uuid4().hex}
        def submit(_):
            return request(browser(), "/api/items", "POST", proposal, submission)["id"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(submit, range(4)))
        self.assertEqual(len(set(ids)), 1)
        item = ids[0]
        self.assertEqual(request(first, "/api/submission", headers=submission), {"id": item})

        def vote(_):
            return request(first, f"/api/items/{item}/vote", "PUT", {"supported": True})

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(vote, range(6)))
        for client, actor, voted in ((first, first_actor, 1), (second, second_actor, 0)):
            with client.open(web + "/", timeout=10) as response:
                self.assertIn("no-store", response.headers["Cache-Control"])
                page = response.read().decode()
            state = json.loads(page.split('id="initial-state">')[1].split("</script>")[0])
            self.assertEqual(state["actor"]["id"], actor["id"])
            self.assertEqual(next(row["supported"] for row in state["items"] if row["id"] == item), voted)
            self.assertEqual(state["messages"], [])
        snapshot = request(second, f"/api/state?item={item}")
        self.assertEqual(snapshot["shared_item"]["total_votes"], 1)
        self.assertEqual(snapshot["shared_item"]["supported"], 0)
        request(second, f"/api/items/{item}/vote", "PUT", {"supported": True})
        request(first, f"/api/items/{item}/vote", "PUT", {"supported": False})
        request(first, "/api/messages", "POST", {"text": "A message through the web proxy."})
        history = store.history(item)
        self.assertEqual([row["action"] for row in history],
                         ["proposal_created", "vote_added", "vote_added", "vote_withdrawn"])
        activity = request(browser(), "/api/activity?period=month")
        self.assertEqual(activity["period"], "month")
        self.assertTrue(activity["rows"])
        self.assertNotIn(first_actor["id"], str(activity))

        # API and browser credentials resolve to the same account, not an agent type.
        headers = {"Authorization": f"Bearer {second_login['access_token']}"}
        request(browser(), f"/api/items/{item}/vote", "PUT", {"supported": True}, headers)
        snapshot = request(second, f"/api/state?item={item}")
        self.assertEqual(snapshot["shared_item"]["total_votes"], 1)
        self.assertTrue(any(message["text"] == "A message through the web proxy." for message in snapshot["messages"]))
        self.assertEqual(snapshot["config"]["party_a"], "Test A")
        with urllib.request.urlopen(api + "/api/health", timeout=10) as response:
            self.assertTrue(json.load(response)["ok"])
