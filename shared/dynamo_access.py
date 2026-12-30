"""Thread-local DynamoDB clients, consistent reads and transaction primitives."""

import time
from threading import local

from boto3 import Session
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from domain_models import Problem


class DynamoAccess:
    def __init__(self, table, endpoint="", region="us-west-2", *, audit_table="", security_table=""):
        self.audit_table = audit_table or table
        self.security_table = security_table or table
        self.table = table
        self.region = region
        self.endpoint = endpoint or None
        self._thread = local()
        self.serializer = TypeSerializer()
        self.deserializer = TypeDeserializer()

    @property
    def client(self):
        # The invocation worker pool survives warm requests. Each worker owns its SDK session.
        if not hasattr(self._thread, "client"):
            self._thread.client = Session().client("dynamodb", region_name=self.region, endpoint_url=self.endpoint)
        return self._thread.client

    def encode(self, record):
        return {key: self.serializer.serialize(value) for key, value in record.items()}

    def decode(self, record):
        return {key: self.deserializer.deserialize(value) for key, value in record.items()}

    def get(self, pk, sk):
        item = self.client.get_item(TableName=self.table, Key=self.encode({"pk": pk, "sk": sk}), ConsistentRead=True).get("Item")
        return self.decode(item) if item else None

    def query(self, pk, limit=None, reverse=False, prefix=None, after=None, before=None, *, table=None):
        args = {"TableName": table or self.table, "KeyConditionExpression": "pk=:pk", "ExpressionAttributeValues": self.encode({":pk": pk}), "ConsistentRead": True, "ScanIndexForward": not reverse}
        if after:
            args["ExclusiveStartKey"] = self.encode({"pk": pk, "sk": after})
        if before:
            args["KeyConditionExpression"] += " AND sk < :before"
            args["ExpressionAttributeValues"].update(self.encode({":before": before}))
        if prefix:
            args["KeyConditionExpression"] += " AND begins_with(sk, :prefix)"
            args["ExpressionAttributeValues"].update(self.encode({":prefix": prefix}))
        rows = []
        while True:
            if limit:
                args["Limit"] = limit - len(rows)
            result = self.client.query(**args)
            rows.extend(self.decode(item) for item in result["Items"])
            if (limit and len(rows) >= limit) or not result.get("LastEvaluatedKey"):
                return rows[:limit] if limit else rows
            args["ExclusiveStartKey"] = result["LastEvaluatedKey"]

    def batch(self, keys, projection=None):
        rows = []
        for offset in range(0, len(keys), 100):
            pending = {self.table: {"Keys": [self.encode(key) for key in keys[offset:offset + 100]], "ConsistentRead": True}}
            if projection:
                pending[self.table].update(ProjectionExpression=", ".join("#" + key for key in projection),
                                           ExpressionAttributeNames={"#" + key: key for key in projection})
            for attempt in range(6):
                result = self.client.batch_get_item(RequestItems=pending)
                rows.extend(self.decode(item) for item in result.get("Responses", {}).get(self.table, []))
                pending = result.get("UnprocessedKeys", {})
                if not pending:
                    break
                time.sleep(0.02 * 2 ** attempt)
            if pending:
                raise Problem("Storage is busy. Please retry shortly", 503)
        return rows

    def put_action(self, record):
        return {"Put": {"TableName": self.table, "Item": self.encode(record), "ConditionExpression": "attribute_not_exists(pk)"}}

    def transact(self, actions):
        for attempt in range(5):
            try:
                return self.client.transact_write_items(TransactItems=actions)
            except ClientError as error:
                code = error.response["Error"]["Code"]
                reasons = error.response.get("CancellationReasons", [])
                conflict = code == "TransactionConflictException" or (
                    code == "TransactionCanceledException" and any(r.get("Code") == "TransactionConflict" for r in reasons))
                if not conflict or attempt == 4:
                    raise
                time.sleep(0.02 * 2 ** attempt)
