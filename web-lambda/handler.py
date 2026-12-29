"""Render the uncached homepage for the current browser session."""

from memo.lambda_adapter import invoke


def handler(event, context):
    return invoke(event, web=True)
