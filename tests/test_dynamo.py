"""Run the same voting contract against a mocked AWS DynamoDB service."""

import threading
import unittest
from unittest.mock import patch

import test_store

try:
    import boto3
    from botocore.client import BaseClient
    from moto import mock_aws
    from memo.dynamo_store import DynamoStore
except ImportError:
    mock_aws = None


@unittest.skipUnless(mock_aws, "Install tests/requirements.txt or run make tests for DynamoDB contract tests")
class DynamoTests(test_store.StoreTests):
    def setUp(self):
        environment = patch.dict("os.environ", {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "", "AWS_DEFAULT_REGION": "us-west-2"})
        environment.start()
        self.addCleanup(environment.stop)
        mock = mock_aws()
        mock.start()
        self.addCleanup(mock.stop)
        boto3.client("dynamodb", region_name="us-west-2").create_table(
            TableName="contract_test", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        )
        self.store = DynamoStore("contract_test")
        self.human = self.store.account("test:alex", "Alex")
        self.agent = self.store.account("test:helper", "Helper", "agent")
        self.item = self.store.create_item(self.human["id"], "Publish a public progress report.")

    def test_each_worker_reuses_its_own_client(self):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=1) as executor:
            client = executor.submit(lambda: self.store.client).result()
            self.assertIs(client, executor.submit(lambda: self.store.client).result())
        self.assertIsNot(client, self.store.client)

    def test_production_style_tables_keep_audit_and_security_out_of_application_table(self):
        for name in ("audit_test", "security_test"):
            self.store.client.create_table(
                TableName=name, BillingMode="PAY_PER_REQUEST",
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")],
                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}])
        store = DynamoStore("contract_test", audit_table="audit_test", security_table="security_test")
        client = {"ip": "192.0.2.10"}
        item = store.create_item(self.human["id"], "Second principle", client=client)
        store.vote(self.agent["id"], item, True, client=client)
        history = store.history(item)
        self.assertEqual(len(history), 2)
        self.assertEqual(len(store.security_events(history[0]["at"][:10])), 2)
        self.assertEqual(store.query("AUDIT#" + item), [])
        self.assertEqual(store.query("SECURITY#" + history[0]["at"][:10]), [])

    def test_concurrent_submissions_commit_once(self):
        self.run_concurrent(super().test_concurrent_submissions_commit_once)

    def test_homepage_skips_chat_and_chat_only_authors(self):
        self.store.message(self.agent["id"], "Chat only")
        with patch.object(self.store, "query", wraps=self.store.query) as query, \
                patch.object(self.store, "batch", wraps=self.store.batch) as batch:
            snapshot = self.store.snapshot(ranking="all", include_chat=False)
        self.assertEqual(snapshot["messages"], [])
        self.assertEqual(snapshot["items"], self.store.snapshot(ranking="all")["items"])
        self.assertNotIn("CHAT#main", [call.args[0] for call in query.call_args_list])
        self.assertNotIn(self.agent["id"], str(batch.call_args_list))

    def test_concurrent_duplicate_votes_count_once(self):
        self.run_concurrent(super().test_concurrent_duplicate_votes_count_once)

    def test_concurrent_single_votes_on_different_items_allow_only_one(self):
        self.run_concurrent(super().test_concurrent_single_votes_on_different_items_allow_only_one)

    def run_concurrent(self, test):
        # Moto deep-copies mutable tables per transaction. Protect each mock API
        # call across all worker clients. DynamoDB Local runs without this lock.
        lock = threading.Lock()
        call = BaseClient._make_api_call

        def locked_call(client, *args, **kwargs):
            with lock:
                return call(client, *args, **kwargs)

        with patch.object(BaseClient, "_make_api_call", locked_call):
            test()
        self.assertTrue(self.store.rebuild_totals())

    def test_counter_rebuild_is_guarded_and_read_only_by_default(self):
        store = self.store
        store.visit("visitor")
        store.visit("visitor")
        store.vote(self.human["id"], self.item, True)
        expected = store.snapshot()
        key = {"pk": "STATS", "sk": "site"}
        store.client.delete_item(TableName=store.table, Key=store.encode(key))
        self.assertFalse(store.rebuild_totals())
        self.assertIsNone(store.get(**key))
        self.assertEqual(store.snapshot()["stats"], expected["stats"])
        self.assertTrue(store.rebuild_totals(apply=True))
        self.assertEqual(store.snapshot()["visitors"], 1)
        store.client.update_item(TableName=store.table, Key=store.encode(key),
                                 UpdateExpression="SET human_votes=:bad", ExpressionAttributeValues=store.encode({":bad": 9}))
        self.assertFalse(store.rebuild_totals())
        count = store.count_totals

        def concurrent(**kwargs):
            totals = count(**kwargs)
            store.vote(self.agent["id"], self.item, True)
            return totals

        with patch.object(store, "count_totals", concurrent), self.assertRaises(test_store.Problem):
            store.rebuild_totals(apply=True)
        self.assertTrue(store.rebuild_totals(apply=True))
        self.assertEqual(store.snapshot()["stats"]["agent"]["votes"], 1)
        self.assertEqual(store.snapshot()["stats"]["human"]["votes"], 1)

    def test_page_reads_only_visible_profiles_and_votes(self):
        store = self.store
        store.account("test:other", "Unrelated", "agent")
        store.message(self.agent["id"], "In chat")
        store.create_item(self.human["id"], "A second proposal")
        cursor = store.snapshot(limit=1)["next_cursor"]
        with patch.object(store, "query", wraps=store.query) as query, patch.object(store, "batch", wraps=store.batch) as batch:
            store.snapshot(self.agent["id"], limit=1, cursor=cursor)
        self.assertEqual([call.args[0] for call in query.call_args_list], ["RANK#all#human", "CHAT#main"])
        self.assertEqual(query.call_args_list[0].kwargs["limit"], 1)
        self.assertTrue(query.call_args_list[0].kwargs["after"])
        self.assertEqual([len(call.args[0]) for call in batch.call_args_list], [1, 2, 1])

    def test_already_ranked_legacy_items_remain_searchable_during_backfill(self):
        store = self.store
        key = {"pk": "DIRECTORY#items", "sk": self.item}
        store.client.put_item(TableName=store.table, Item=store.encode({**key, "author_kind": "human"}))
        self.assertEqual(store.snapshot(search="REPORT")["total_items"], 1)
        store.backfill_rankings()
        self.assertTrue(store.get(**key)["search_indexed"])
        self.assertEqual(store.snapshot(search="REPORT")["total_items"], 1)
        self.assertEqual(store.snapshot(search="REPORT", author_kind="agent")["total_items"], 0)
        self.assertTrue(store.rebuild_totals())

    def test_backfill_and_bounded_item_reads(self):
        store = self.store
        record = store.get("ITEM#" + self.item, "ITEM")
        for key in store.rank_keys(record, "human"):
            store.client.delete_item(TableName=store.table, Key=store.encode(key))
        store.client.delete_item(TableName=store.table, Key=store.encode({"pk": "RANK#meta", "sk": "ready"}))
        store.client.update_item(TableName=store.table, Key=store.encode({"pk": "ACTOR#" + self.human["id"], "sk": "PROFILE"}),
                                 UpdateExpression="REMOVE proposal_count")
        del record["author_kind"]
        for row in (record, {"pk": "DIRECTORY#items", "sk": self.item}):
            store.client.put_item(TableName=store.table, Item=store.encode(row))
        store.vote(self.agent["id"], self.item, True)
        store.create_item(self.agent["id"], "Next proposal")
        self.assertEqual(store.snapshot(ranking="agent")["items"][0]["id"], self.item)
        store.backfill_rankings()
        store.backfill_rankings()
        with patch.object(store, "batch", wraps=store.batch) as batch, patch.object(store, "query", wraps=store.query) as query:
            page = store.snapshot(ranking="agent", limit=1)
            self.assertEqual(page["items"][0]["id"], self.item)
            self.assertEqual(page["total_items"], 2)
            self.assertEqual(len(batch.call_args.args[0]), 1)
            self.assertNotIn("DIRECTORY#items", [call.args[0] for call in query.call_args_list])
        store.vote(self.agent["id"], self.item, False)
        self.assertEqual(len(store.query("RANK#all#agent")), 2)

    def test_votes_survive_reopening_the_store(self):
        self.store.vote(self.agent["id"], self.item, True)
        reopened = DynamoStore("contract_test")
        self.assertEqual(reopened.actor_by_id(self.agent["id"])["kind"], "agent")
        self.assertEqual(reopened.snapshot()["items"][0]["agent_votes"], 1)
