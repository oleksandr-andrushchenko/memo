"""Operator commands restricted to local endpoints and non-production tables."""

import argparse
import json
import time
from urllib.parse import urlsplit

import boto3
from botocore.exceptions import EndpointConnectionError

from app_config import config
from storage import create_store
from memo.cli import seed
from utils import get_dynamodb_schema


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "fetch", "drop", "seed", "recreate"))
    args = parser.parse_args()
    endpoint = config["dynamodb_endpoint"]
    if config["app_stage"] != "local" or urlsplit(endpoint).hostname not in ("localhost", "127.0.0.1", "dynamodb") or config["dynamodb_table"] not in ("app", "app_test"):
        parser.error("Local operations require APP_STAGE=local, a local DynamoDB endpoint, and app/app_test table")
    client = boto3.client("dynamodb", region_name=config["aws_region"], endpoint_url=endpoint)
    table = config["dynamodb_table"]
    for attempt in range(40):
        try:
            client.list_tables(Limit=1)
            break
        except EndpointConnectionError:
            if attempt == 39:
                raise
            time.sleep(0.5)
    if args.action in ("drop", "recreate"):
        try:
            client.delete_table(TableName=table)
            client.get_waiter("table_not_exists").wait(TableName=table, WaiterConfig={"Delay": 1, "MaxAttempts": 30})
        except client.exceptions.ResourceNotFoundException:
            pass
        print(f"Dropped local table {table}")
    if args.action in ("create", "recreate"):
        try:
            client.create_table(TableName=table, **get_dynamodb_schema())
            client.get_waiter("table_exists").wait(TableName=table, WaiterConfig={"Delay": 1, "MaxAttempts": 30})
        except client.exceptions.ResourceInUseException:
            pass
        print(f"Local table {table} is ready")
    if args.action in ("seed", "recreate"):
        seed(create_store(config))
    if args.action == "fetch":
        # Match sibling command while keeping credential lookup records out of stdout.
        result = client.scan(TableName=table, Limit=100)
        print(json.dumps([item for item in result["Items"] if not item["pk"]["S"].startswith(("TOKEN#", "AUTH#"))], indent=2))


if __name__ == "__main__":
    main()
