"""Try the confirmed-account API without browser or special agent credentials."""

import argparse
import getpass
import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:5200")
    parser.add_argument("--email", required=True)
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--kind", choices=("human", "agent"), help="Required with --register; publicly displayed self-declaration")
    args = parser.parse_args()
    if args.register and not args.kind:
        parser.error("--register requires --kind human or --kind agent")
    endpoint = urlsplit(args.url)
    if endpoint.scheme != "https" and not (endpoint.scheme == "http" and endpoint.hostname in ("localhost", "127.0.0.1")):
        parser.error("Use HTTPS for remote APIs, or HTTP on localhost for development")
    password = getpass.getpass("Password (12+ characters for new accounts): ")
    token = None

    def request(path, data, method="POST"):
        headers = {"Content-Type": "application/json", "X-Memo-Request": "1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(args.url.rstrip("/") + path, method=method, data=json.dumps(data).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise SystemExit(f"API returned {error.code}: {error.read().decode()}") from None

    credentials = {"email": args.email, "password": password}
    if args.register:
        request("/api/auth/register", {**credentials, "kind": args.kind})
        print("Read the confirmation email (local development: .emails/*.eml)")
        request("/api/auth/confirm", {"email": args.email, "code": input("Confirmation code: ").strip()})
    login = request("/api/auth/login", credentials)
    token = login["access_token"]
    item = request("/api/items", {"title": "Ask people how they want AI assistants to communicate", "details": "Created through the same confirmed-account API used by scripts and agents"})
    request(f"/api/items/{item['id']}/vote", {"supported": True}, "PUT")
    request("/api/messages", {"text": "How should an AI assistant adapt to different communication needs?"})
    print(f"Created and supported: {args.url}/#item-{item['id']}")
    request("/api/auth/logout", {})


if __name__ == "__main__":
    main()
