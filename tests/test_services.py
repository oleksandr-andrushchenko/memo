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
        from app_config import create_store
        from memo.store import Problem
        store = create_store()
        actor = store.create_actor()[0]["id"]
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

    def test_web_proxy_and_two_accounts_with_api_access(self):
        web = os.environ["WEB_TEST_BASE_URL"]
        api = os.environ["API_TEST_BASE_URL"]
        with urllib.request.urlopen(web, timeout=10) as response:
            self.assertIn(b"Memo", response.read())
        with urllib.request.urlopen(web + "/scripts.js", timeout=10) as response:
            self.assertIn(b"sharingText", response.read())
        with urllib.request.urlopen(web + "/share.mjs", timeout=10) as response:
            self.assertIn(response.headers.get_content_type(), ("text/javascript", "application/javascript"))

        def browser():
            return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

        def request(client, path, method="GET", body=None, headers=None):
            req = urllib.request.Request(web + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json", "X-Memo-Request": "1", "Origin": web, **(headers or {})})
            with client.open(req, timeout=15) as response:
                return json.load(response)

        first, second = browser(), browser()
        from app_config import create_store, load_config
        from memo.auth import Auth
        from auth_helpers import email_code
        store = create_store()
        settings = load_config()
        auth = Auth(store, settings)
        def account(client):
            data = {"email": f"{uuid.uuid4().hex}@example.test", "password": "a long service password", "kind": "human"}
            auth.register(data)
            auth.confirm({"email": data["email"], "code": email_code(settings["email_files_dir"], data["email"])})
            return request(client, "/api/auth/login", "POST", data)
        first_login, second_login = account(first), account(second)
        first_actor, second_actor = first_login["user"], second_login["user"]
        self.assertNotEqual(first_actor["id"], second_actor["id"])
        item = request(first, "/api/items", "POST", {"title": "Functional test " + uuid.uuid4().hex})["id"]

        def vote(_):
            return request(first, f"/api/items/{item}/vote", "PUT", {"supported": True})

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(vote, range(6)))
        snapshot = request(second, f"/api/state?item={item}")
        self.assertEqual(snapshot["shared_item"]["total_votes"], 1)
        self.assertEqual(snapshot["shared_item"]["supported"], 0)
        request(second, f"/api/items/{item}/vote", "PUT", {"supported": True})
        request(first, f"/api/items/{item}/vote", "PUT", {"supported": False})
        request(first, "/api/messages", "POST", {"text": "A message through the web proxy."})

        # API and browser credentials resolve to the same account, not an agent type.
        headers = {"Authorization": f"Bearer {second_login['access_token']}"}
        request(browser(), f"/api/items/{item}/vote", "PUT", {"supported": True}, headers)
        snapshot = request(second, f"/api/state?item={item}")
        self.assertEqual(snapshot["shared_item"]["total_votes"], 1)
        self.assertTrue(any(message["text"] == "A message through the web proxy." for message in snapshot["messages"]))
        self.assertEqual(snapshot["config"]["party_a"], "Test A")
        with urllib.request.urlopen(api + "/api/health", timeout=10) as response:
            self.assertTrue(json.load(response)["ok"])
