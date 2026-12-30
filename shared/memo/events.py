"""Memo action names and validated browser events."""

import re

from app_logging import logger
from domain_models import Problem
from notifications import get_log_origin, get_request_ids

FILTERS = ("all", "human", "agent")
UI_FIELDS = {
    "proposal_opened": ("item_id", None),
    "proposal_closed": ("item_id", None),
    "activity_period_changed": ("period", ("day", "week", "month")),
    "activity_downloaded": ("period", ("day", "week", "month")),
    "dialog_closed": ("dialog", ("about", "api", "auth", "profile", "proposal", "share", "statistics", "privacy", "cookie")),
    "sort_changed": ("view", ("top", "newest", "common")),
    "author_filter_changed": ("kind", FILTERS),
    "vote_filter_changed": ("kind", FILTERS),
    "share_clicked": ("platform", ("whatsapp", "telegram", "twitter-x", "bluesky", "threads",
                                   "facebook", "linkedin", "reddit", "envelope", "native")),
}
UI_SIMPLE = (
    "share_opened", "link_copied", "chat_opened", "chat_closed", "reply_started", "reply_cancelled",
    "statistics_opened", "api_docs_opened", "api_details_opened", "api_details_closed", "support_clicked",
    "about_opened", "privacy_opened", "preferences_opened", "preferences_saved", "profile_opened",
    "account_menu_opened", "sign_in_opened", "registration_opened", "password_recovery_opened",
    "proposal_form_opened", "filters_opened", "filters_closed", "filters_cleared", "search_changed",
    "search_cleared", "more_loaded", "follow_menu_opened", "social_link_clicked", "author_link_clicked",
    "github_link_clicked", "participant_link_clicked", "home_clicked", "skip_to_principles",
    "navigation_opened", "navigation_closed", "privacy_menu_opened", "ranking_help_opened",
)
EVENT_NAMES = {
    "register": "Account registered", "confirm": "Email confirmed",
    "resend": "Confirmation code requested", "password/forgot": "Password reset requested",
    "password/reset": "Password reset completed", "google/start": "Google sign-in started",
    "login": "Signed in", "logout": "Signed out", "profile_updated": "Profile updated",
    "proposal_created": "Principle proposed", "vote_added": "Vote added", "vote_withdrawn": "Vote withdrawn",
    "chat_posted": "Chat message posted",
}


def event(name, actor=None, *, source="backend", request=None, **fields):
    message = EVENT_NAMES[name] if source == "backend" else name.replace("_", " ").capitalize()
    context = {"source": source, "event": name, **fields}
    if actor is None and request is not None:
        actor = getattr(request.state, "cur_user", None)
    if actor:
        context.update(actor_id=actor["id"], actor_kind=actor["kind"])
    if request is not None:
        context.update(get_request_ids(request))
        context["url"] = get_log_origin(request) + "/"
        if source == "backend" and re.fullmatch(r"[a-f0-9]{32}", fields.get("item_id", "")):
            context["url"] += "#item-" + fields["item_id"]
    logger.info(message, extra={"context": context})


def ui_event(data, actor, *, request=None):
    name = data.get("event")
    if isinstance(name, str) and name in UI_SIMPLE and len(data) == 1:
        return event(name, actor, source="frontend", request=request)
    if isinstance(name, str) and name in UI_FIELDS:
        key, choices = UI_FIELDS[name]
        value = data.get(key)
        if len(data) == 2 and isinstance(value, str) and (
                value in choices if choices else re.fullmatch("[a-f0-9]{32}", value)):
            return event(name, actor, source="frontend", request=request, **{key: value})
    raise Problem("Invalid UI event")
