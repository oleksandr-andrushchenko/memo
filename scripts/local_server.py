"""Run both sets of endpoints on a single local Uvicorn port."""

import argparse
import socket
from importlib import import_module

import uvicorn

from app_config import config
from request_middleware import register_request_middleware
from web import Application


def local_app():
    api = import_module("api-lambda.app")
    web = import_module("web-lambda.local_web").app
    app = Application(routes=[*api.app.routes, *web.routes])
    register_request_middleware(app)
    app.add_exception_handler(404, api.unknown_endpoint)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=config["port"])
    parser.add_argument("--host", default=config["host"])
    parser.add_argument("--db", help="Use SQLite at this path instead of the configured backend")
    args = parser.parse_args()
    if args.db:
        config.update(storage_backend="sqlite", memo_db=args.db)
    with socket.create_server((args.host, args.port)) as listener:
        port = listener.getsockname()[1]
        config["allowed_hosts"] = ",".join((f"localhost:{port}", f"127.0.0.1:{port}", config["allowed_hosts"]))
        server = uvicorn.Server(uvicorn.Config(local_app(), access_log=False, proxy_headers=False, log_level="warning"))
        print(f"Memo is running at http://localhost:{port}", flush=True)
        server.run(sockets=[listener])


if __name__ == "__main__":
    main()
