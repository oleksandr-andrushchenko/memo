"""Confirmed accounts and opaque, revocable sessions for browsers and API clients."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from .store import Problem, account_id, clean_text

SESSION_SECONDS = 7 * 24 * 3600
GOOGLE_SECONDS = 600


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def email_address(value):
    if not isinstance(value, str) or len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value.strip()):
        raise Problem("Enter a valid email address")
    return value.strip().lower()


def password_text(value):
    if not isinstance(value, str) or not 12 <= len(value) <= 128:
        raise Problem("Use a password with 12–128 characters")
    return value


class Auth:
    def __init__(self, store, settings):
        self.store = store
        self.settings = settings
        self.mode = settings.get("auth_provider", "local")
        if self.mode not in ("local", "cognito"):
            raise ValueError("AUTH_PROVIDER must be local or cognito")
        if self.mode == "local" and settings.get("app_stage", "local") != "local":
            raise ValueError("Local authentication is restricted to APP_STAGE=local")
        if self.mode == "cognito" and not all(settings.get(key) for key in ("cognito_client_id", "cognito_user_pool_id")):
            raise ValueError("Cognito authentication requires COGNITO_CLIENT_ID and COGNITO_USER_POOL_ID")

    @property
    def client(self):
        import boto3
        return boto3.client("cognito-idp", region_name=self.settings["aws_region"])

    def cognito(self, operation, **kwargs):
        from botocore.exceptions import ClientError
        try:
            return getattr(self.client, operation)(**kwargs)
        except ClientError as error:
            code = error.response["Error"]["Code"]
            if code in ("TooManyRequestsException", "LimitExceededException"):
                raise Problem("Too many attempts. Please try again later", 429) from None
            if code == "UserNotConfirmedException":
                raise Problem("Confirm your email before signing in", 403) from None
            if operation == "sign_up" and code == "UserLambdaValidationException":
                raise Problem("Unable to register. Try your original sign-in method", 409) from None
            if code == "UsernameExistsException":
                raise Problem("An account already exists. Sign in or reset your password", 409) from None
            raise Problem("The credentials or confirmation code were not accepted", 400) from None

    def rate(self, action, email, maximum=10, seconds=60):
        self.store.auth_rate(f"{action}:{digest(email)}", maximum, seconds)

    def send_local_code(self, email, purpose):
        code = f"{secrets.randbelow(1000000):06d}"
        self.store.auth_put(f"{purpose}:{digest(email)}", {"hash": digest(code)}, int(time.time()) + 900)
        message = EmailMessage()
        name = self.settings.get("site", {}).get("project_name") or "Memo"
        message["From"] = formataddr((name, "no-reply@example.test"))
        message["To"] = email
        message["Subject"] = f"Confirm your {name} email" if purpose == "confirm" else f"Reset your {name} password"
        message.set_content(f"Your confirmation code is: {code}\n\nIt expires in 15 minutes.\nThis is a local development email; it was not sent over the internet")
        directory = Path(self.settings.get("email_files_dir", ".emails"))
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{secrets.token_hex(12)}.eml").write_bytes(message.as_bytes())

    def claim_code(self, email, code, purpose):
        self.rate(purpose, email, 10, 600)
        key = f"{purpose}:{digest(email)}"
        record = self.store.auth_get(key)
        supplied = digest(str(code).strip())
        if not record or not hmac.compare_digest(record["hash"], supplied):
            raise Problem("The code is incorrect or expired. Request a new one")
        claimed = self.store.auth_take(key)
        if not claimed or not hmac.compare_digest(claimed["hash"], supplied):
            raise Problem("This code has already been used. Request a new one")

    def register(self, data):
        kind = data.get("kind")
        if kind not in ("human", "agent"):
            raise Problem("Choose Human or Agent")
        email = email_address(data.get("email"))
        password = password_text(data.get("password"))
        name = clean_text(data.get("name") or email.split("@")[0][:32], "Display name", 32)
        self.rate("register", email, 5, 3600)
        if self.mode == "cognito":
            result = self.cognito("sign_up", ClientId=self.settings["cognito_client_id"], Username=email, Password=password, UserAttributes=[{"Name": "email", "Value": email}, {"Name": "name", "Value": name}])
            identity = f"cognito:{self.settings['cognito_user_pool_id']}:{result['UserSub']}"
            self.store.auth_put("declaration:" + identity, {"kind": kind}, new=True)
        else:
            salt = secrets.token_hex(16)
            hashed = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
            user = {"email": email, "subject": secrets.token_hex(16), "name": name, "kind": kind, "password": salt + ":" + hashed, "confirmed": False, "version": secrets.token_hex(16)}
            if not self.store.auth_put("user:" + digest(email), user, new=True):
                raise Problem("An account already exists. Sign in or reset your password", 409)
            self.send_local_code(email, "confirm")
        return {"confirmation_required": True, "message": "Check your email for a confirmation code"}

    def confirm(self, data):
        email = email_address(data.get("email"))
        if self.mode == "cognito":
            self.rate("confirm", email)
            self.cognito("confirm_sign_up", ClientId=self.settings["cognito_client_id"], Username=email, ConfirmationCode=str(data.get("code", "")).strip())
        else:
            user = self.store.auth_get("user:" + digest(email))
            if not user:
                raise Problem("The code is incorrect or expired")
            self.claim_code(email, data.get("code"), "confirm")
            self.store.auth_patch("user:" + digest(email), {"confirmed": True})
        return {"confirmed": True}

    def resend(self, data, purpose="confirm"):
        email = email_address(data.get("email"))
        self.rate("send-code", email, 5, 3600)
        if self.mode == "cognito":
            operation = "resend_confirmation_code" if purpose == "confirm" else "forgot_password"
            self.cognito(operation, ClientId=self.settings["cognito_client_id"], Username=email)
        else:
            user = self.store.auth_get("user:" + digest(email))
            if user and (purpose == "reset" or not user["confirmed"]):
                self.send_local_code(email, purpose)
        return {"message": "If the account is eligible, a code has been sent"}

    def reset_password(self, data):
        email = email_address(data.get("email"))
        password = password_text(data.get("password"))
        if self.mode == "cognito":
            self.rate("reset", email)
            self.cognito("confirm_forgot_password", ClientId=self.settings["cognito_client_id"], Username=email, ConfirmationCode=str(data.get("code", "")).strip(), Password=password)
            response = self.cognito("initiate_auth", ClientId=self.settings["cognito_client_id"], AuthFlow="USER_PASSWORD_AUTH", AuthParameters={"USERNAME": email, "PASSWORD": password})
            identity, name = self.cognito_profile(response["AuthenticationResult"]["AccessToken"])
            declaration = self.store.auth_get("declaration:" + identity) or {}
            actor = self.store.account(identity, name[:32] or "Member", declaration.get("kind", "human"))
            self.store.auth_put("account-version:" + actor["id"], {"version": secrets.token_hex(16)})
        else:
            self.claim_code(email, data.get("code"), "reset")
            user = self.store.auth_get("user:" + digest(email))
            if not user:
                raise Problem("The code is incorrect or expired")
            salt = secrets.token_hex(16)
            password_hash = salt + ":" + hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
            self.store.auth_patch("user:" + digest(email), {"password": password_hash, "version": secrets.token_hex(16)})
        return {"message": "Password changed. Sign in with your new password"}

    def issue(self, identity, name, local=None, kind=None):
        declaration = self.store.auth_get("declaration:" + identity) or {}
        actor = self.store.account(identity, name[:32] or "Member", declaration.get("kind", kind or "human"))
        return self.issue_session(actor, local=local)

    @property
    def development_login_enabled(self):
        return self.settings.get("app_stage") in ("local", "dev", "test")

    @property
    def google_enabled(self):
        return bool(self.mode == "cognito" and self.settings.get("google_enabled")
                    and self.settings.get("cognito_domain", "").startswith("https://")
                    and self.settings.get("auth_callback_url"))

    def public_options(self):
        return {"google_enabled": self.google_enabled, "local_email": self.mode == "local",
                "development_login": self.development_login_enabled}

    def development_login(self):
        if not self.development_login_enabled:
            raise Problem("Not found", 404)
        actor = self.store.first_actor() or self.store.account("development:first-user", "Local user")
        return self.issue_session(actor, development=True)

    def issue_session(self, actor, local=None, development=False):
        version_key = "account-version:" + actor["id"]
        self.store.auth_put(version_key, {"version": secrets.token_hex(16)}, new=True)
        version = self.store.auth_get(version_key)["version"]
        token = secrets.token_urlsafe(32)
        record = {"actor_id": actor["id"], "account_version": version}
        if development:
            record["development"] = True
        if local:
            record.update(local_key="user:" + digest(local["email"]), version=local["version"])
        self.store.auth_put("session:" + digest(token), record, int(time.time()) + SESSION_SECONDS, new=True)
        return {"user": actor, "access_token": token, "token_type": "Bearer", "expires_in": SESSION_SECONDS}

    def cognito_profile(self, access_token):
        # Cognito verifies its access token; ID-token claims are never decoded/trusted.
        result = self.cognito("get_user", AccessToken=access_token)
        attributes = {item["Name"]: item["Value"] for item in result["UserAttributes"]}
        if attributes.get("email_verified") != "true" or not attributes.get("sub"):
            raise Problem("A confirmed email address is required", 403)
        return f"cognito:{self.settings['cognito_user_pool_id']}:{attributes['sub']}", attributes.get("name") or attributes["email"].split("@")[0]

    def cognito_identity(self, access_token, kind=None):
        return self.issue(*self.cognito_profile(access_token), kind=kind)

    def login(self, data):
        email = email_address(data.get("email"))
        password = data.get("password")
        if not isinstance(password, str) or len(password) > 128:
            raise Problem("Email or password is incorrect", 401)
        self.rate("login", email)
        if self.mode == "cognito":
            response = self.cognito("initiate_auth", ClientId=self.settings["cognito_client_id"], AuthFlow="USER_PASSWORD_AUTH", AuthParameters={"USERNAME": email, "PASSWORD": password})
            if "AuthenticationResult" not in response:
                raise Problem("This account requires an additional sign-in step", 403)
            return self.cognito_identity(response["AuthenticationResult"]["AccessToken"])
        user = self.store.auth_get("user:" + digest(email))
        salt, expected = user["password"].split(":") if user else ("00" * 16, "00" * 64)
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
        if not user or not hmac.compare_digest(actual, expected):
            raise Problem("Email or password is incorrect", 401)
        if not user["confirmed"]:
            raise Problem("Confirm your email before signing in", 403)
        return self.issue("local:" + user.get("subject", digest(email)), user["name"], user, kind=user.get("kind", "human"))

    def authenticate(self, token):
        if not isinstance(token, str) or not 20 <= len(token) <= 200:
            return None
        session = self.store.auth_get("session:" + digest(token))
        if not session:
            return None
        if session.get("development") and not self.development_login_enabled:
            return None
        version = self.store.auth_get("account-version:" + session["actor_id"])
        if not version or version["version"] != session.get("account_version"):
            return None
        if session.get("local_key"):
            user = self.store.auth_get(session["local_key"])
            if not user or not user["confirmed"] or user["version"] != session["version"]:
                return None
        return self.store.actor_by_id(session["actor_id"])

    def logout(self, token):
        if token:
            self.store.auth_take("session:" + digest(token))

    def google_start(self, data):
        if not self.google_enabled:
            raise Problem("Google sign-in is unavailable. Use email to continue", 503)
        if "kind" in data and data["kind"] not in ("human", "agent"):
            raise Problem("Choose Human or Agent for a new account")
        state, binding, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        self.store.auth_put("oauth:" + digest(state), {"binding": digest(binding), "verifier": verifier, "kind": data.get("kind")}, int(time.time()) + GOOGLE_SECONDS, new=True)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        query = urllib.parse.urlencode({"client_id": self.settings["cognito_client_id"], "response_type": "code", "scope": "openid email profile aws.cognito.signin.user.admin", "redirect_uri": self.settings["auth_callback_url"], "identity_provider": "Google", "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        return {"authorize_url": self.settings["cognito_domain"].rstrip("/") + "/oauth2/authorize?" + query}, binding

    def google_finish(self, code, state, binding):
        if not self.google_enabled or not all(isinstance(value, str) and 1 <= len(value) <= 4096 for value in (state, binding)):
            raise Problem("Sign-in expired. Please try again")
        key = "oauth:" + digest(state)
        pending = self.store.auth_get(key)
        if not pending or not hmac.compare_digest(pending["binding"], digest(binding)):
            raise Problem("Sign-in expired. Please try again")
        pending = self.store.auth_take(key)
        if not pending or not hmac.compare_digest(pending["binding"], digest(binding)):
            raise Problem("This sign-in has already been completed")
        if not isinstance(code, str) or not 1 <= len(code) <= 4096:
            raise Problem("Sign-in was not completed. Please try again")
        data = urllib.parse.urlencode({"grant_type": "authorization_code", "client_id": self.settings["cognito_client_id"], "code": code, "redirect_uri": self.settings["auth_callback_url"], "code_verifier": pending["verifier"]}).encode()
        request = urllib.request.Request(self.settings["cognito_domain"].rstrip("/") + "/oauth2/token", data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                tokens = json.load(response)
        except (urllib.error.URLError, ValueError, TimeoutError):
            raise Problem("Google sign-in could not be completed. Please try again") from None
        if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str) or not tokens["access_token"]:
            raise Problem("Google sign-in could not be completed. Please try again", 503)
        identity, name = self.cognito_profile(tokens["access_token"])
        actor = self.store.actor_by_id(account_id(identity))
        if actor:
            return self.issue_session(actor)
        # Older clients ask for a declaration before the redirect.
        if pending["kind"]:
            return self.issue(identity, name, kind=pending["kind"])
        signup = secrets.token_urlsafe(32)
        self.store.auth_put("google-signup:" + digest(signup), {"identity": identity}, int(time.time()) + GOOGLE_SECONDS, new=True)
        return {"signup": signup}

    def google_register(self, data, signup):
        if not self.google_enabled or not signup:
            raise Problem("Google sign-in expired. Please sign in again", 401)
        if data.get("kind") not in ("human", "agent"):
            raise Problem("Choose Human or Agent")
        name = clean_text(data.get("name"), "Display name", 32)
        pending = self.store.auth_take("google-signup:" + digest(signup))
        if not pending:
            raise Problem("Google sign-in expired. Please sign in again", 401)
        return self.issue(pending["identity"], name, kind=data["kind"])
