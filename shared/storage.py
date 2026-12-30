"""Build the application store for the configured backend."""

from functools import cache

from app_config import config


def create_store(settings=None):
    settings = settings or config
    if settings["storage_backend"] == "sqlite":
        from memo.store import Store
        return Store(settings["memo_db"])
    if settings["storage_backend"] == "dynamodb":
        if settings.get("app_stage") == "prod" and (not settings.get("security_table") or not settings.get("audit_table")
                                                     or len({settings["security_table"], settings["audit_table"], settings["dynamodb_table"]}) != 3):
            raise ValueError("Production requires separate application, audit and security tables")
        from memo.dynamo_store import DynamoStore
        return DynamoStore(settings["dynamodb_table"], settings["dynamodb_endpoint"], settings["aws_region"],
                           audit_table=settings.get("audit_table"), security_table=settings.get("security_table"))
    raise ValueError("STORAGE_BACKEND must be sqlite or dynamodb")


@cache
def get_store():
    return create_store(config)
