"""JSON API and authentication Lambda entry point."""

from memo.lambda_adapter import invoke


def handler(event, context):
    return invoke(event, web=False)
