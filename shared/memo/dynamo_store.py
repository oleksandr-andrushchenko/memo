"""DynamoDB adapter shared by local containers and the Lambda runtime.

Vote records and their per-item/per-actor counters change in one transaction.
Directory records support consistent enumeration without full-table scans.
"""

import hashlib
import re
import secrets
import time
import uuid

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

from . import audit
from .store import SINGLE_VOTE_CONFLICT, Problem, Store, clean_text, clean_website_url, next_cursor, now, page_key, read_cursor


class DynamoStore:
    def __init__(self, table, endpoint="", region="us-west-2", *, audit_table="", security_table=""):
        self.audit_table = audit_table or table
        self.security_table = security_table or table
        self.table = table
        self.client = boto3.client("dynamodb", region_name=region, endpoint_url=endpoint or None)
        self.serializer = TypeSerializer()
        self.deserializer = TypeDeserializer()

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

    @staticmethod
    def actor_view(record):
        return {"id": record["pk"].removeprefix("ACTOR#"), "kind": record["kind"], "name": record["name"], "website_url": record.get("website_url", "")}

    def totals_action(self, **changes):
        changes["revision"] = 1
        return {"Update": {
            "TableName": self.table, "Key": self.encode({"pk": "STATS", "sk": "site"}),
            "UpdateExpression": "ADD " + ", ".join(f"#{key} :{key}" for key in changes),
            "ExpressionAttributeNames": {"#" + key: key for key in changes},
            "ExpressionAttributeValues": self.encode({":" + key: value for key, value in changes.items()}),
        }}

    def initialize_totals(self):
        # Only a genuinely empty table can start at zero. Legacy tables keep
        # computing their totals until an operator verifies and publishes them.
        if self.get("STATS", "site"):
            return
        if any(self.query("DIRECTORY#" + group, limit=1) for group in ("actors", "items", "visitors")):
            return
        try:
            self.client.put_item(TableName=self.table, ConditionExpression="attribute_not_exists(pk)",
                                 Item=self.encode({"pk": "STATS", "sk": "site", "ready": True, "revision": 0}))
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def count_totals(self, *, verify=False):
        totals = {"visitors": len(self.query("DIRECTORY#visitors"))}
        keys = [{"pk": "ACTOR#" + row["sk"], "sk": "PROFILE"} for row in self.query("DIRECTORY#actors")]
        profiles = self.batch(keys, ("pk", "kind", "active_votes"))
        if len(profiles) != len(keys):
            raise Problem("Incomplete profile directory. Check stored data before rebuilding", 409)
        kinds = {}
        for profile in profiles:
            kind = profile["kind"]
            kinds[profile["pk"][6:]] = kind
            active = int(profile["active_votes"])
            if verify and len(self.query(profile["pk"], prefix="VOTE#")) != active:
                raise Problem("Profile vote count mismatch. Repair the profile before rebuilding totals")
            for key, value in (("participants", 1), ("votes", active), ("voters", int(active > 0))):
                field = f"{kind}_{key}"
                totals[field] = totals.get(field, 0) + value
        for row in self.query("DIRECTORY#items"):
            kind = row.get("author_kind")
            if verify or not kind:
                item = self.get("ITEM#" + row["sk"], "ITEM")
                if not item or item["actor_id"] not in kinds:
                    raise Problem("Incomplete proposal directory. Check stored data before rebuilding", 409)
                kind = kinds[item["actor_id"]]
            field = f"{kind}_proposals"
            totals[field] = totals.get(field, 0) + 1
        return totals

    def rebuild_totals(self, apply=False):
        before = self.get("STATS", "site")
        counts = self.count_totals(verify=True)
        if before != self.get("STATS", "site"):
            raise Problem("Activity changed during verification. Retry later", 409)
        if before and before.get("ready") and self.display_totals(before) == self.display_totals(counts):
            return True
        if not apply:
            return False
        revision = before["revision"] if before else 0
        args = {"ConditionExpression": "attribute_not_exists(pk)"}
        if before:
            args.update(ConditionExpression="#r=:r", ExpressionAttributeNames={"#r": "revision"},
                        ExpressionAttributeValues=self.encode({":r": revision}))
        try:
            self.client.put_item(TableName=self.table, Item=self.encode({
                "pk": "STATS", "sk": "site", "ready": True, "revision": revision + 1, **counts,
            }), **args)
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Problem("Activity changed during rebuild. Retry later", 409) from None
            raise
        return True

    @staticmethod
    def display_totals(row):
        groups = {kind: {key: int(row.get(f"{kind}_{key}", 0)) for key in ("participants", "voters", "votes", "proposals")}
                  for kind in ("human", "agent")}
        return groups, int(row.get("visitors", 0))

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

    def account(self, identity, name, kind="human"):
        if kind not in ("human", "agent"):
            raise Problem("Choose Human or Agent")
        actor_id = hashlib.sha256(identity.encode()).hexdigest()[:32]
        if not self.actor_by_id(actor_id):
            self.initialize_totals()
            record = {"pk": f"ACTOR#{actor_id}", "sk": "PROFILE", "kind": kind, "name": clean_text(name, "Display name", 32), "active_votes": 0, "created_at": now()}
            try:
                self.transact([self.put_action(record), self.put_action({"pk": "DIRECTORY#actors", "sk": actor_id}),
                               self.totals_action(**{kind + "_participants": 1})])
            except ClientError:
                if not self.actor_by_id(actor_id):
                    raise
        return self.actor_by_id(actor_id)

    def actor_by_id(self, actor_id):
        row = self.get(f"ACTOR#{actor_id}", "PROFILE")
        return self.actor_view(row) if row else None

    def first_actor(self):
        actors = self.batch([{"pk": f"ACTOR#{row['sk']}", "sk": "PROFILE"} for row in self.query("DIRECTORY#actors")])
        if not actors:
            return None
        return self.actor_view(min(actors, key=lambda actor: (actor["created_at"], actor["pk"])))

    def auth_get(self, key):
        row = self.get(f"AUTH#{key}", "AUTH")
        return row["data"] if row and ("expires_at" not in row or row["expires_at"] > time.time()) else None

    def auth_put(self, key, data, expires=None, new=False):
        record = {"pk": f"AUTH#{key}", "sk": "AUTH", "data": data}
        if expires is not None:
            record["expires_at"] = int(expires)
        args = {"TableName": self.table, "Item": self.encode(record)}
        if new:
            args.update(ConditionExpression="attribute_not_exists(pk) OR expires_at <= :now", ExpressionAttributeValues=self.encode({":now": int(time.time())}))
        try:
            self.client.put_item(**args)
            return True
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def auth_take(self, key):
        result = self.client.delete_item(TableName=self.table, Key=self.encode({"pk": f"AUTH#{key}", "sk": "AUTH"}), ReturnValues="ALL_OLD")
        row = self.decode(result["Attributes"]) if result.get("Attributes") else None
        return row["data"] if row and ("expires_at" not in row or row["expires_at"] > time.time()) else None

    def auth_patch(self, key, changes):
        names = {"#data": "data", **{f"#f{index}": name for index, name in enumerate(changes)}}
        values = {f":v{index}": value for index, value in enumerate(changes.values())}
        expression = "SET " + ", ".join(f"#data.#f{index}=:v{index}" for index in range(len(changes)))
        self.client.update_item(TableName=self.table, Key=self.encode({"pk": f"AUTH#{key}", "sk": "AUTH"}), UpdateExpression=expression, ExpressionAttributeNames=names, ExpressionAttributeValues=self.encode(values), ConditionExpression="attribute_exists(pk)")

    def auth_rate(self, key, maximum, seconds):
        stamp = int(time.time())
        try:
            self.client.update_item(TableName=self.table, Key=self.encode({"pk": f"AUTH#RATE#{key}:{stamp // seconds}", "sk": "AUTH"}), UpdateExpression="SET expires_at=:expiry ADD #count :one", ConditionExpression="attribute_not_exists(#count) OR #count < :max", ExpressionAttributeNames={"#count": "count"}, ExpressionAttributeValues=self.encode({":expiry": stamp + seconds, ":one": 1, ":max": maximum}))
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Problem("Too many attempts. Please try again later", 429) from None
            raise

    def visit(self, token):
        key = {"pk": "DIRECTORY#visitors", "sk": Store.token_hash(token)}
        if self.get(**key):
            return
        self.initialize_totals()
        try:
            self.transact([self.put_action(key), self.totals_action(visitors=1)])
            return True
        except ClientError:
            if not self.get(**key):
                raise

    def create_actor(self, kind="human", name="Visitor"):
        if kind not in ("human", "agent"):
            raise Problem("Unknown participant type")
        name = clean_text(name, "Display name", 32)
        actor_id = uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        profile = {"pk": f"ACTOR#{actor_id}", "sk": "PROFILE", "kind": kind, "name": name, "active_votes": 0, "created_at": now()}
        self.initialize_totals()
        self.transact([
            self.totals_action(**{kind + "_participants": 1}),
            self.put_action(profile),
            self.put_action({"pk": f"TOKEN#{Store.token_hash(token)}", "sk": "TOKEN", "actor_id": actor_id}),
            self.put_action({"pk": "DIRECTORY#actors", "sk": actor_id}),
        ])
        return self.actor_view(profile), token

    def authenticate(self, token):
        if not isinstance(token, str) or not token or len(token) > 200:
            return None
        mapping = self.get(f"TOKEN#{Store.token_hash(token)}", "TOKEN")
        if not mapping:
            return None
        profile = self.get(f"ACTOR#{mapping['actor_id']}", "PROFILE")
        return self.actor_view(profile) if profile else None

    def rename(self, actor_id, name, *, website_url=None):
        name = clean_text(name, "Display name", 32)
        update = "SET #name=:name"
        values = {":name": name}
        if website_url is not None:
            website_url = clean_website_url(website_url)
            if website_url:
                update += ", website_url=:website"
                values[":website"] = website_url
            else:
                update += " REMOVE website_url"
        self.client.update_item(TableName=self.table, Key=self.encode({"pk": f"ACTOR#{actor_id}", "sk": "PROFILE"}), UpdateExpression=update, ExpressionAttributeNames={"#name": "name"}, ExpressionAttributeValues=self.encode(values), ConditionExpression="attribute_exists(pk)")

    def rate_limit(self, actor_id, action, maximum, seconds=60):
        # Fixed windows bound sustained activity; chat also has an exact cooldown.
        stamp = int(time.time())
        try:
            self.client.update_item(
                TableName=self.table,
                Key=self.encode({"pk": f"ACTOR#{actor_id}", "sk": f"RATE#{action}#{stamp // seconds}"}),
                UpdateExpression="SET expires_at=:expires ADD #count :one",
                ConditionExpression="attribute_not_exists(#count) OR #count < :maximum",
                ExpressionAttributeNames={"#count": "count"},
                ExpressionAttributeValues=self.encode({":expires": stamp + 3600, ":one": 1, ":maximum": maximum}),
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Problem("Please slow down and try again shortly", 429) from None
            raise

    @staticmethod
    def rank_keys(item, author, scores=("all", "human", "agent", "newest")):
        identifier = item["pk"][5:]
        for score in scores:
            key = page_key({**item, "id": identifier}, score)
            for group in ("all", author):
                yield {"pk": f"RANK#{group}#{score}", "sk": key}

    @staticmethod
    def search_text(item):
        return item["title"].casefold() + "\0" + item.get("details", "").casefold()

    def index_actions(self, item, author):
        rows = [{"pk": "DIRECTORY#items", "sk": item["pk"][5:], "author_kind": author,
                 "search_indexed": True, "search_text": self.search_text(item)},
                *self.rank_keys(item, author)]
        actions = [{"Put": {"TableName": self.table, "Item": self.encode(row)}} for row in rows]
        actions.append({"Update": {
            "TableName": self.table,
            "Key": self.encode({"pk": "ACTOR#" + item["actor_id"], "sk": "PROFILE"}),
            "UpdateExpression": "ADD proposal_count :one",
            "ExpressionAttributeValues": self.encode({":one": 1}),
            "ConditionExpression": "attribute_exists(pk)",
        }})
        return actions

    def backfill_rankings(self):
        # Mark each directory entry in the same transaction as its rank keys.
        for row in self.query("DIRECTORY#items"):
            if "author_kind" in row:
                if not row.get("search_indexed"):
                    item = self.get("ITEM#" + row["sk"], "ITEM")
                    self.client.update_item(
                        TableName=self.table, Key=self.encode({"pk": row["pk"], "sk": row["sk"]}),
                        UpdateExpression="SET search_text=:text, search_indexed=:ready",
                        ConditionExpression="attribute_exists(pk)",
                        ExpressionAttributeValues=self.encode({":text": self.search_text(item), ":ready": True}),
                    )
                continue
            item = self.get("ITEM#" + row["sk"], "ITEM")
            author = self.actor_by_id(item["actor_id"])["kind"]
            actions = self.index_actions(item, author)
            actions.append({"Update": {
                "TableName": self.table, "Key": self.encode({"pk": item["pk"], "sk": "ITEM"}),
                "UpdateExpression": "SET author_kind=:kind",
                "ConditionExpression": "human_votes=:h AND agent_votes=:a AND attribute_not_exists(author_kind)",
                "ExpressionAttributeValues": self.encode({":h": item["human_votes"], ":a": item["agent_votes"], ":kind": author}),
            }})
            self.transact(actions)
        self.client.put_item(TableName=self.table, Item=self.encode({"pk": "RANK#meta", "sk": "ready"}))

    def security_action(self, row):
        record = {**row, "pk": "SECURITY#" + row["at"][:10], "sk": row["at"] + "#" + row["event_id"]}
        action = self.put_action(record)
        action["Put"]["TableName"] = self.security_table
        return action

    def security_events(self, day):
        return [row for row in self.query("SECURITY#" + day, table=self.security_table)
                if row["expires_at"] > time.time()]

    def count_usage(self, client):
        fields = audit.analytics_fields(client)
        names = {f"#f{i}": field for i, field in enumerate(fields)}
        self.client.update_item(TableName=self.table, Key=self.encode({"pk": "USAGE", "sk": now()[:10]}),
                                UpdateExpression="ADD " + ", ".join(key + " :one" for key in names),
                                ExpressionAttributeNames=names, ExpressionAttributeValues=self.encode({":one": 1}))

    def usage(self, day):
        return {key: int(value) for key, value in (self.get("USAGE", day) or {}).items() if key not in ("pk", "sk")}

    def record_security(self, row):
        self.client.put_item(**self.security_action(row)["Put"])

    def participation_actions(self, item_id, actor_id, kind, revision, counts, delta, client):
        event, private = audit.participation(item_id, actor_id, kind, revision, counts, delta, client)
        action = self.put_action({**event, "pk": "AUDIT#" + item_id, "sk": f"{revision:020d}"})
        action["Put"]["TableName"] = self.audit_table
        actions = [action, {"Update": {
            "TableName": self.table, "Key": self.encode({"pk": "ACTIVITY", "sk": event["at"][:10]}),
            "UpdateExpression": "ADD #field :one",
            "ExpressionAttributeNames": {"#field": kind + "_" + event["action"]},
            "ExpressionAttributeValues": self.encode({":one": 1}),
        }}]
        if private:
            actions.append(self.security_action(private))
        return actions

    def history(self, item_id):
        return self.query("AUDIT#" + item_id, table=self.audit_table)

    def activity(self, period):
        return audit.report(((row["sk"], row) for row in self.query("ACTIVITY")), period)

    def create_item(self, actor_id, title, details="", *, client=None):
        title = clean_text(title, "Proposal", 160, minimum=5)
        details = clean_text(details, "Details", 1000, minimum=0)
        self.rate_limit(actor_id, "proposal", 5)
        item_id = uuid.uuid4().hex
        record = {"pk": f"ITEM#{item_id}", "sk": "ITEM", "actor_id": actor_id, "title": title, "created_at": now(), "human_votes": 0, "agent_votes": 0, "total_votes": 0}
        if details:
            record["details"] = details
        record["author_kind"] = self.actor_by_id(actor_id)["kind"]
        actions = [self.put_action(record), *self.index_actions(record, record["author_kind"])]
        actions.append(self.totals_action(**{record["author_kind"] + "_proposals": 1}))
        actions.extend(self.participation_actions(item_id, actor_id, record["author_kind"], 0,
                                                  dict.fromkeys(audit.KINDS, 0), 0, client))
        if not self.query("DIRECTORY#items", limit=1):
            actions.append({"Put": {"TableName": self.table, "Item": self.encode({"pk": "RANK#meta", "sk": "ready"})}})
        self.transact(actions)
        return item_id

    def vote(self, actor_id, item_id, supported, *, allow_multiple_votes=True, client=None):
        if type(supported) is not bool:
            raise Problem("supported must be true or false")
        item = self.get(f"ITEM#{item_id}", "ITEM")
        if not item:
            raise Problem("That proposal does not exist", 404)
        actor_key = {"pk": f"ACTOR#{actor_id}", "sk": "PROFILE"}
        actor = self.get(**actor_key)
        self.rate_limit(actor_id, "vote", 120)
        vote_key = {"pk": f"ACTOR#{actor_id}", "sk": f"VOTE#{item_id}"}
        delta = 1 if supported else -1
        single_vote = supported and not allow_multiple_votes
        actor_condition = "active_votes=:active"
        actor_values = {":delta": delta}
        if single_vote:
            actor_condition += " AND active_votes = :zero"
            actor_values[":zero"] = 0
        for attempt in range(5):
            if bool(self.get(**vote_key)) == supported:
                return
            if attempt:
                item = self.get(f"ITEM#{item_id}", "ITEM")
                actor = self.get(**actor_key)
            active = int(actor["active_votes"])
            actor_values[":active"] = active
            changes = {actor["kind"] + "_votes": delta}
            if active == 0 or active + delta == 0:
                changes[actor["kind"] + "_voters"] = delta
            vote_action = self.put_action({**vote_key, "created_at": now()}) if supported else {"Delete": {"TableName": self.table, "Key": self.encode(vote_key), "ConditionExpression": "attribute_exists(pk)"}}
            revision = int(item.get("audit_revision", 0))
            version_check = "audit_revision=:revision" if revision else "attribute_not_exists(audit_revision)"
            values = {":delta": delta, ":h": item["human_votes"], ":a": item["agent_votes"], ":one": 1}
            if revision:
                values[":revision"] = revision
            actions = [vote_action, self.totals_action(**changes), {"Update": {
                "TableName": self.table, "Key": self.encode({"pk": f"ITEM#{item_id}", "sk": "ITEM"}),
                "UpdateExpression": "ADD #count :delta, total_votes :delta, audit_revision :one",
                "ExpressionAttributeNames": {"#count": f"{actor['kind']}_votes"},
                "ExpressionAttributeValues": self.encode(values),
                "ConditionExpression": version_check + " AND human_votes=:h AND agent_votes=:a AND " + (
                    "attribute_exists(author_kind)" if "author_kind" in item else "attribute_not_exists(author_kind)"),
            }}, {"Update": {
                "TableName": self.table, "Key": self.encode(actor_key),
                "UpdateExpression": "ADD active_votes :delta",
                "ExpressionAttributeValues": self.encode(actor_values),
                "ConditionExpression": actor_condition,
            }}]
            counts = {kind: int(item[kind + "_votes"]) for kind in audit.KINDS}
            actions.extend(self.participation_actions(item_id, actor_id, actor["kind"], revision + 1, counts, delta, client))
            if "author_kind" in item:
                scores = ("all", actor["kind"])
                updated = dict(item)
                updated["total_votes"] += delta
                updated[actor["kind"] + "_votes"] += delta
                for key in self.rank_keys(item, item["author_kind"], scores):
                    actions.append({"Delete": {"TableName": self.table, "Key": self.encode(key)}})
                actions.extend(self.put_action(key) for key in self.rank_keys(updated, item["author_kind"], scores))
            try:
                self.transact(actions)
                return True
            except ClientError as error:
                if error.response["Error"]["Code"] not in ("TransactionCanceledException", "TransactionConflictException"):
                    raise
                if single_vote:
                    profile = self.get(**actor_key)
                    if profile and profile["active_votes"] > 0:
                        if self.get(**vote_key):
                            return
                        raise Problem(SINGLE_VOTE_CONFLICT, 409) from None
                time.sleep(0.02 * 2 ** attempt)
        if bool(self.get(**vote_key)) != supported:
            raise Problem("The vote could not be saved. Please retry", 503)

    def message(self, actor_id, text, reply_to=None):
        text = clean_text(text, "Message", 500)
        preview = None
        if reply_to is not None:
            parent = self.get("CHAT#main", reply_to) if isinstance(reply_to, str) and re.fullmatch(r"[0-9]{16}#[0-9a-f]{32}", reply_to) else None
            if not parent:
                raise Problem("Unknown reply target")
            preview = parent["text"][:100]
        self.rate_limit(actor_id, "chat", 20)
        stamp = int(time.time() * 1000)
        try:
            self.client.update_item(
                TableName=self.table, Key=self.encode({"pk": f"ACTOR#{actor_id}", "sk": "CHAT_COOLDOWN"}),
                UpdateExpression="SET last_at=:now, expires_at=:expires",
                ConditionExpression="attribute_not_exists(last_at) OR last_at <= :cutoff",
                ExpressionAttributeValues=self.encode({":now": stamp, ":expires": stamp // 1000 + 3600, ":cutoff": stamp - 2000}),
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Problem("Please slow down and try again shortly", 429) from None
            raise
        message_id = f"{stamp:016d}#{uuid.uuid4().hex}"
        self.client.put_item(TableName=self.table, Item=self.encode({"pk": "CHAT#main", "sk": message_id, "reply_to": reply_to, "reply_preview": preview, "actor_id": actor_id, "text": text, "created_at": now()}))
        return message_id

    def search_ids(self, search, author_kind):
        # Exact totals require evaluating the directory. Transfer only matching
        # keys, with a bounded fallback for entries written before search_text.
        args = {
            "TableName": self.table, "ConsistentRead": True, "KeyConditionExpression": "pk=:pk",
            "FilterExpression": "attribute_not_exists(search_text) OR contains(search_text, :q)",
            "ProjectionExpression": "sk, author_kind, search_indexed",
            "ExpressionAttributeValues": self.encode({":pk": "DIRECTORY#items", ":q": search}),
            "Limit": 100,
        }
        matches = set()
        while True:
            page = self.client.query(**args)
            legacy = []
            for raw in page["Items"]:
                row = self.decode(raw)
                if author_kind not in ("all", row["author_kind"]):
                    continue
                if row.get("search_indexed"):
                    matches.add(row["sk"])
                else:
                    legacy.append({"pk": "ITEM#" + row["sk"], "sk": "ITEM"})
            for item in self.batch(legacy, ("pk", "title", "details")):
                if search in item["title"].casefold() or search in item.get("details", "").casefold():
                    matches.add(item["pk"][5:])
            if not page.get("LastEvaluatedKey"):
                return matches
            args["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def ranked_ids(self, partition, newest, after, offset, limit, matches):
        ids = []
        while len(ids) < limit:
            size = min(1000, offset + limit - len(ids)) if matches is None else 100
            rows = self.query(partition, limit=size, reverse=newest, after=after)
            for row in rows:
                identifier = row["sk"].rsplit("#", 1)[1]
                if matches is not None and identifier not in matches:
                    continue
                if offset:
                    offset -= 1
                else:
                    ids.append(identifier)
                    if len(ids) == limit:
                        break
            if len(rows) < size:
                break
            after = rows[-1]["sk"]
        return set(ids)

    def common_ids(self, author_kind, stats, matches, offset, limit):
        # The denominators change when anyone starts or stops voting. Intersect
        # positive rank keys so we only fetch proposal bodies for the page.
        if not stats["human"]["voters"] or not stats["agent"]["voters"]:
            return set(), 0
        scores = {}
        for kind, other in (("human", "agent"), ("agent", "human")):
            values = {}
            for row in self.query(f"RANK#{author_kind}#{kind}", before="999999999999#"):
                inverse, stamp, identifier = row["sk"].split("#")
                if matches is None or identifier in matches:
                    values[stamp, identifier] = (999999999999 - int(inverse)) * stats[other]["voters"]
            scores[kind] = values
        human, agent = scores["human"], scores["agent"]
        common = sorted(human.keys() & agent.keys(), key=lambda key: (-min(human[key], agent[key]), key))
        return {identifier for _, identifier in common[offset:offset + limit]}, len(common)

    def snapshot(self, actor_id=None, ranking="human", view="top", offset=0, item_id=None, limit=10, author_kind="all", search="", cursor=None):
        search = clean_text(search, "Search", 100, minimum=0).casefold()
        if author_kind not in ("all", "human", "agent"):
            raise Problem("Unknown proposal author type")
        if ranking not in ("human", "agent", "all") or view not in ("top", "newest", "all", "common"):
            raise Problem("Unknown proposal view or ranking")
        if not isinstance(offset, int) or not 0 <= offset <= 1_000_000:
            raise Problem("Invalid page offset")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise Problem("Page size must be between 1 and 1000")
        offset, after = read_cursor(cursor, ranking, view, author_kind, search, offset)
        totals = self.get("STATS", "site")
        stats, visitors = self.display_totals(totals if totals and totals.get("ready") else self.count_totals())
        indexed = self.get("RANK#meta", "ready") is not None
        total = sum(group["proposals"] for kind, group in stats.items() if author_kind in ("all", kind))
        if indexed:
            score = "newest" if view == "newest" else ranking
            matches = self.search_ids(search, author_kind) if search else None
            if matches is not None:
                total = len(matches)
            if view == "common":
                page, total = self.common_ids(author_kind, stats, matches, offset, limit)
            else:
                page = self.ranked_ids(f"RANK#{author_kind}#{score}", view == "newest", after,
                                       0 if after else offset, limit, matches) if offset < total else set()
            ids = page | ({item_id} if item_id and len(item_id) == 32 else set())
        else:
            ids = {row["sk"] for row in self.query("DIRECTORY#items")}
        records = self.batch([{"pk": f"ITEM#{identifier}", "sk": "ITEM"} for identifier in ids])
        chat = self.query("CHAT#main", limit=60, reverse=True)
        authors = {row["actor_id"] for row in records + chat}
        actors = self.batch([{"pk": "ACTOR#" + identifier, "sk": "PROFILE"} for identifier in authors],
                            ("pk", "kind", "name", "website_url"))
        actor_map = {row["pk"][6:]: row for row in actors}
        my_votes = set()
        if actor_id:
            keys = [{"pk": "ACTOR#" + actor_id, "sk": "VOTE#" + identifier} for identifier in ids]
            my_votes = {row["sk"][5:] for row in self.batch(keys, ("sk",))}
        items = []
        shared = None
        for record in records:
            author = actor_map[record["actor_id"]]
            identifier = record["pk"].removeprefix("ITEM#")
            item = {"id": identifier, "actor_id": record["actor_id"], "title": record["title"], "details": record.get("details", ""), "created_at": record["created_at"], "author": author["name"], "author_kind": author["kind"], "supported": int(identifier in my_votes)}
            item["author_website"] = author.get("website_url", "")
            for kind in ("human", "agent"):
                item[f"{kind}_votes"] = int(record[f"{kind}_votes"])
            item["total_votes"] = item["human_votes"] + item["agent_votes"]
            if identifier == item_id:
                shared = item
            if indexed and identifier not in page:
                continue
            if search and search not in item["title"].casefold() and search not in item["details"].casefold():
                continue
            if author_kind in ("all", author["kind"]):
                items.append(item)
        if view == "common":
            items = [item for item in items if item["human_votes"] and item["agent_votes"]]
            items.sort(key=lambda item: (-min(item["human_votes"] * stats["agent"]["voters"],
                                               item["agent_votes"] * stats["human"]["voters"]),
                                         item["created_at"], item["id"]))
        elif view == "newest":
            items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
        else:
            score = "total_votes" if ranking == "all" else f"{ranking}_votes"
            items.sort(key=lambda item: (-item[score], item["created_at"], item["id"]))
        messages = []
        for record in reversed(chat):
            author = actor_map[record["actor_id"]]
            messages.append({"id": record["sk"], "reply_to": record.get("reply_to"), "reply_preview": record.get("reply_preview"), "author": author["name"], "author_kind": author["kind"], "author_website": author.get("website_url", ""), "text": record["text"], "created_at": record["created_at"]})
        if not indexed:
            total = len(items)
            items = items[offset:offset + limit]
        return {"items": items, "shared_item": shared, "stats": stats, "messages": messages,
                "total_items": total, "visitors": visitors, "ranking": ranking,
                "view": view, "author_kind": author_kind, "offset": offset, "limit": limit,
                "next_cursor": next_cursor(items, ranking, view, author_kind, search, offset, total),
                "has_more": offset + limit < total, "updated_at": now()}
