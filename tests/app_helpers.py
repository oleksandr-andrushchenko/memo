"""Exercise the production controllers through HTTPX or the Lambda entry adapter."""

import asyncio
from importlib import import_module
from unittest.mock import patch

import httpx

from lambda_adapter import make_handler
from local_server import local_app

api = import_module("api-lambda.app")
web = import_module("web-lambda.app")
local = local_app()
api_handler = make_handler(api.app)
web_handler = make_handler(web.app)


def gateway_request(event, store, settings, *, homepage=False):
    app, handler = (web.app, web_handler) if homepage else (api.app, api_handler)
    with patch.object(app.state, "settings", settings), patch("request_middleware.get_store", return_value=store):
        return handler(event, None)


def http_request(method, path, data, headers, store, settings):
    async def run():
        transport = httpx.ASGITransport(app=local, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            return await client.request(method, path, content=data, headers=headers)

    with patch.object(local.state, "settings", settings), patch("request_middleware.get_store", return_value=store):
        return asyncio.run(run())
