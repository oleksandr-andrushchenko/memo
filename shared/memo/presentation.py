"""Render the same site introduction into initial HTML and API configuration."""

import html
import json
import re
from datetime import date
from urllib.parse import urlsplit, urlunsplit

PAGE_SIZE = 10
BOOTSTRAP_COLORS = ("primary", "secondary", "success", "danger", "warning", "info", "light", "dark")


def public_initial_state(snapshot, site):
    """Only anonymous presentation data may be embedded in shared HTML."""
    snapshot = snapshot or {}
    fields = ("id", "title", "details", "author", "author_kind", "total_votes", "human_votes", "agent_votes", "created_at")
    items = [
        {**{key: item[key] for key in fields}, "author_website": item.get("author_website", ""), "supported": 0}
        for item in snapshot.get("items", [])[:PAGE_SIZE]
    ]
    groups = snapshot.get("stats", {})
    if "by_kind" in groups:
        groups = groups["by_kind"]
    groups = {kind: {key: int(groups.get(kind, {}).get(key, 0)) for key in ("votes", "voters", "proposals")} for kind in ("human", "agent")}
    public_fields = ("question", "title", "purpose", "party_a", "party_b", "support_url", "public_url", "mode", "due_date", "considered_positions", "proposal_color_bands", "allow_multiple_votes")
    site = {key: value for key, value in normalize_site(site).items() if key in public_fields}
    total = int(snapshot.get("total_items", 0))
    auth = snapshot.get("auth", {})
    return {"items": items, "actor": None, "config": site,
            "stats": {**{key: sum(group[key] for group in groups.values()) for key in ("votes", "voters", "proposals")}, "by_kind": groups},
            "messages": [], "shared_item": None, "total_items": total,
            "auth": {key: bool(auth.get(key, False)) for key in ("google_enabled", "local_email", "development_login")},
            "visitors": int(snapshot.get("visitors", 0)), "ranking": "all", "view": "top",
            "offset": 0, "limit": PAGE_SIZE, "has_more": len(items) < total}


def proposal_background(bands, rank):
    for band in bands:
        if rank <= band["count"]:
            return f'bg-{band["color"]}-subtle'
        rank -= band["count"]
    return ""


def render_item(item, rank, background=""):
    escape = lambda value: html.escape(str(value), quote=True)
    if not re.fullmatch(r"[a-f0-9]{32}", item["id"]):
        raise ValueError("Invalid proposal ID in initial snapshot")
    title, author, details = (escape(item[key]) for key in ("title", "author", "details"))
    website = item.get("author_website") or ""
    author_markup = f"<span>{author}</span>"
    if re.match(r"https?://", website, re.IGNORECASE):
        author_markup = (
            f'<a class="link-body-emphasis text-decoration-none" href="{escape(website)}" target="_blank" '
            f'rel="ugc nofollow noopener noreferrer">{author}</a>'
        )
    total = int(item["total_votes"])
    leading = rank == 1 and total > 0
    card_highlight = (" " + background if background else "") + (" border-dark-subtle" if leading else "")
    rank_color = "text-body" if leading else "text-body-secondary"
    context = f'<div class="item-details text-body-secondary"><p class="mt-2 mb-0">{details}</p></div>' if details else ""
    kind = "Agent" if item["author_kind"] == "agent" else "Human"
    supported = bool(item["supported"])
    active = " active" if supported else ""
    pressed = "true" if supported else "false"
    vote_action = "Withdraw support for" if supported else "Support"
    vote_icon = "check-lg" if supported else "chevron-up"
    vote_caption = "Voted" if supported else "Vote"
    return (f'<article class="item-card card{card_highlight} d-grid align-items-start" id="item-{item["id"]}">'
            f'<span class="item-rank text-nowrap {rank_color}">#{rank}</span><details class="item-content">'
            f'<summary class="item-summary d-block"><h3 class="item-title mb-0">{title}</h3></summary>{context}'
            f'<div class="vote-breakdown d-flex flex-wrap text-body-secondary lh-base"><strong class="text-body fw-semibold">{total:,} {"vote" if total == 1 else "votes"}</strong>'
            f'<span class="small text-secondary" title="Based on the participant type selected at registration; self-declared.">{int(item["human_votes"]):,} human · {int(item["agent_votes"]):,} agent</span></div>'
            f'<div class="item-meta d-flex align-items-center flex-wrap gap-2 text-body-secondary"><i class="bi bi-person" aria-hidden="true"></i>{author_markup}'
            f'<span class="text-body-tertiary">·</span><span class="badge text-bg-secondary">{kind}</span>'
            '<button type="button" class="item-share btn btn-link link-body-emphasis text-decoration-none d-inline-flex align-items-center justify-content-center gap-2"><i class="bi bi-share" aria-hidden="true"></i> Share</button></div>'
            f'</details><button type="button" class="vote-button btn btn-outline-dark{active} align-self-stretch d-flex align-items-center justify-content-center" aria-pressed="{pressed}" aria-label="{vote_action}: {title}. {total} all votes.">'
            f'<i class="bi bi-{vote_icon}" aria-hidden="true"></i><span class="vote-count fw-bold lh-1">{total:,}</span><span class="vote-caption fw-semibold">{vote_caption}</span></button></article>')


def normalize_site(site):
    site = dict(site)
    bands = site.get("proposal_color_bands", [])
    if not isinstance(bands, list) or any(
        not isinstance(band, dict) or "count" not in band or "color" not in band
        or type(band["count"]) is not int or band["count"] < 1
        or band["color"] not in BOOTSTRAP_COLORS
        for band in bands
    ):
        raise ValueError("proposal_color_bands must contain positive counts and Bootstrap color names")
    if bands:
        site["proposal_color_bands"] = [{"count": band["count"], "color": band["color"]} for band in bands]
    if site.get("question", "").strip():
        site["title"] = site["question"].strip()
    elif site["title"] in ("Memorandum between A and B", "A shared agreement. A voice for everyone."):
        site["title"] = f"Memorandum between {site['party_a']} and {site['party_b']}"
    if site["purpose"] in (
        "Choose the commitments A and B should include in their agreement.",
        "Help A and B decide what belongs in their memorandum.",
        "Help A and B decide what belongs in their memorandum. Propose a commitment, support the ideas you believe in, and talk it through.",
    ):
        site["purpose"] = f"Choose the commitments {site['party_a']} and {site['party_b']} should include in their agreement."
    return site


def render_metadata(site):
    title = html.escape(site.get("seo_title") or f"{site['title']} — Memo")
    description = html.escape(site.get("seo_description") or " ".join(site["purpose"].split()))
    tags = [
        f"<title>{title}</title>",
        f'<meta name="description" content="{description}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="Memo">',
        f'<meta property="og:title" content="{title}">',
        f'<meta property="og:description" content="{description}">',
        '<meta name="twitter:card" content="summary">',
    ]
    public_url = urlsplit(site.get("public_url", ""))
    if (
        site.get("mode", "prod") == "prod"
        and public_url.scheme in ("http", "https")
        and public_url.hostname
        and public_url.username is None
        and public_url.password is None
    ):
        path = public_url.path or "/"
        if path.endswith("/index.html"):
            path = path.removesuffix("index.html")
        canonical = html.escape(urlunsplit((public_url.scheme, public_url.netloc, path, "", "")))
        tags.extend([
            f'<link rel="canonical" href="{canonical}">',
            f'<meta property="og:url" content="{canonical}">',
        ])
    else:
        tags.append('<meta name="robots" content="noindex">')
    return "\n  " + "\n  ".join(tags) + "\n  "


def render_html(template, site, snapshot=None, *, actor=None, visit_recorded=False):
    site = normalize_site(site)
    vote_rule = (
        "Each account can vote for more than one proposal."
        if site.get("allow_multiple_votes", True)
        else "Each account can have one active vote. Withdraw it to vote for another proposal."
    )
    values = {
        "memo-title": site["title"],
        "memo-purpose": site["purpose"],
        "parties": f"{site['party_a']} + {site['party_b']}",
        "account-label": actor["name"] if actor else ("Sign in" if visit_recorded else "Account"),
        "intro-voting-rule": vote_rule,
        "voting-rule": vote_rule,
    }
    for key in ("voting_instructions", "proposal_button_label", "about_intro"):
        if site.get(key):
            values[key.replace("_", "-")] = site[key]
    for element_id, value in values.items():
        pattern = rf'(<(?P<tag>h1|p|span)\b[^>]*\bid="{element_id}"[^>]*>).*?(</(?P=tag)>)'
        template, count = re.subn(pattern, lambda match: match[1] + html.escape(value) + match[3], template, count=1, flags=re.DOTALL)
        if count != 1:
            raise ValueError(f"Missing site introduction element: {element_id}")
    for name in ("github", "author"):
        url = site.get(f"{name}_url")
        attribute = f'href="{html.escape(url, quote=True)}"' if url else "hidden"
        template = re.sub(
            rf'(<a id="{name}-link" )(?:hidden|href="[^"]*")',
            lambda match: match[1] + attribute, template, count=1,
        )
    support_url = site.get("support_url", "")
    support_attribute = f' action="{html.escape(support_url, quote=True)}"' if support_url else " hidden"
    template = re.sub(
        r'(<form id="support-form" class="d-grid")(?: hidden| action="[^"]*")?>',
        lambda match: f"{match[1]}{support_attribute}>", template, count=1,
    )
    template = re.sub(
        r'(<button\b[^>]*\bid="sign-out"[^>]*?)(?: hidden)?>',
        lambda match: f'{match[1]}{"" if actor else " hidden"}>', template, count=1,
    )
    initial = public_initial_state(snapshot, site)
    initial["visit_recorded"] = visit_recorded
    if actor is not None:
        initial["actor"] = {key: actor[key] for key in ("id", "name", "kind")}
        initial["actor"]["website_url"] = actor.get("website_url", "")
        for item, source in zip(initial["items"], (snapshot or {}).get("items", [])):
            item["supported"] = int(bool(source.get("supported")))
    consideration = []
    if site.get("due_date"):
        due = date.fromisoformat(site["due_date"])
        consideration.append(f'Due <time datetime="{due.isoformat()}">{due:%B} {due.day}, {due.year}</time>.')
    positions = site.get("considered_positions")
    if positions == 1:
        consideration.append("The top proposal by votes will be considered.")
    elif positions:
        consideration.append(f"The top {positions:,} proposals by votes will be considered.")
    visibility = "" if consideration else " hidden"
    template = re.sub(
        r'(<p id="consideration-details" class="[^"]*")(?: hidden)?>.*?</p>',
        lambda match: f'{match[1]}{visibility}>{" ".join(consideration)}</p>',
        template, count=1, flags=re.DOTALL,
    )
    bands = site.get("proposal_color_bands", [])
    cards = "".join(
        render_item(item, rank, proposal_background(bands, rank))
        for rank, item in enumerate(initial["items"], start=1)
    )
    if not cards:
        cards = '<p class="empty-state border rounded text-center text-body-secondary mb-0">Every agreement starts with an idea. Be the first to propose a commitment.</p>'
    template = re.sub(r'(?<=<!-- initial-results:start -->).*?(?=<!-- initial-results:end -->)', lambda _: f'\n<div id="items" class="d-grid gap-2" aria-busy="false">{cards}</div>\n', template, count=1, flags=re.DOTALL)
    payload = json.dumps(initial, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = re.sub(r'(<script type="application/json" id="initial-state">).*?(</script>)', lambda match: match[1] + payload + match[2], template, count=1, flags=re.DOTALL)
    for element_id, value in (("stat-votes", initial["stats"]["votes"]), ("stat-voters", initial["stats"]["voters"]), ("stat-proposals", initial["total_items"]), ("stat-visitors", initial["visitors"])):
        template = re.sub(rf'(<strong id="{element_id}">).*?(</strong>)', lambda match: match[1] + f"{value:,}" + match[2], template, count=1)
    template = re.sub(r'(<meta name="apple-mobile-web-app-title" content=").*?(">)', lambda match: match[1] + html.escape(site["title"], quote=True) + match[2], template, count=1)
    return re.sub(
        r"(?<=<!-- site-metadata:start -->).*?(?=<!-- site-metadata:end -->)",
        lambda _: render_metadata(site), template, count=1, flags=re.DOTALL,
    )
