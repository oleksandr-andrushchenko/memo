"""Run the same voting contract against a mocked AWS DynamoDB service."""

import unittest
from unittest.mock import patch

import test_store

try:
    import boto3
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
        self.human, self.human_token = self.store.create_actor("human", "Alex")
        self.agent, self.agent_token = self.store.create_actor("agent", "Helper")
        self.item = self.store.create_item(self.human["id"], "Publish a public progress report.")

    def test_votes_survive_reopening_the_store(self):
        self.store.vote(self.agent["id"], self.item, True)
        reopened = DynamoStore("contract_test")
        self.assertEqual(reopened.authenticate(self.agent_token)["kind"], "agent")
        self.assertEqual(reopened.snapshot()["items"][0]["agent_votes"], 1)

    def test_credentials_are_hashed_and_invalid_tokens_rejected(self):
        from memo.store import Store
        self.assertIsNone(self.store.authenticate("wrong"))
        self.assertEqual(self.store.authenticate(self.human_token)["id"], self.human["id"])
        mapping = self.store.get(f"TOKEN#{Store.token_hash(self.human_token)}", "TOKEN")
        self.assertEqual(mapping["actor_id"], self.human["id"])
        self.assertNotIn(self.human_token, str(mapping))
