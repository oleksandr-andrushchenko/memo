"""Render the same site introduction into initial HTML and API configuration."""

import html
import json
import re
from datetime import date
from urllib.parse import urljoin, urlsplit, urlunsplit

PAGE_SIZE = 10
PROPOSAL_COLORS = ("gold", "silver", "bronze", "primary", "secondary", "success", "danger", "warning", "info", "light", "dark")


def initial_state(snapshot, site, actor):
    """Static builds stay anonymous even if the supplied snapshot contains account data."""
    snapshot = snapshot or {}
    fields = ("id", "title", "details", "author", "author_kind", "total_votes", "human_votes", "agent_votes", "created_at")
    items = [
        {**{key: item[key] for key in fields}, "author_website": item.get("author_website", ""),
         "supported": int(bool(actor and item.get("supported")))}
        for item in snapshot.get("items", [])[:PAGE_SIZE]
    ]
    groups = snapshot.get("stats", {})
    if "by_kind" in groups:
        groups = groups["by_kind"]
    groups = {kind: {key: int(groups.get(kind, {}).get(key, 0)) for key in ("participants", "voters", "votes", "proposals")} for kind in ("human", "agent")}
    public_fields = ("project_name", "tagline", "question", "title", "purpose", "party_a", "party_b", "support_url", "public_url", "mode", "due_date", "considered_positions", "proposal_color_bands", "allow_multiple_votes")
    site = {key: value for key, value in normalize_site(site).items() if key in public_fields}
    total = int(snapshot.get("total_items", 0))
    auth = snapshot.get("auth", {})
    profile = None
    if actor:
        profile = {key: actor[key] for key in ("id", "name", "kind")}
        profile["website_url"] = actor.get("website_url", "")
    return {"items": items, "actor": profile, "config": site,
            "stats": {**{key: sum(group[key] for group in groups.values()) for key in ("votes", "voters", "proposals")}, "by_kind": groups},
            "messages": [], "shared_item": None, "total_items": total,
            "auth": {key: bool(auth.get(key, False)) for key in ("google_enabled", "local_email", "development_login")},
            "ranking": "all", "view": "top",
            "offset": 0, "limit": PAGE_SIZE, "has_more": len(items) < total,
            "next_cursor": snapshot.get("next_cursor")}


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
    vote_title = title if title.endswith((".", "!", "?", "…")) else title + "."
    vote_action = "Withdraw support for" if supported else "Support"
    vote_icon = "check-lg" if supported else "chevron-up"
    vote_caption = "Voted" if supported else "Vote"
    return (f'<article class="item-card card{card_highlight} d-grid align-items-start" id="item-{item["id"]}">'
            f'<span class="item-rank text-nowrap {rank_color}">#{rank}</span><details class="item-content">'
            f'<summary class="item-summary d-block"><h3 class="item-title mb-0">{title}</h3></summary>{context}'
            f'<div class="vote-breakdown d-flex flex-wrap text-body-secondary lh-base"><strong class="text-body fw-semibold">{total:,} {"vote" if total == 1 else "votes"}</strong>'
            f'<span class="small text-body-secondary" title="Based on the participant type selected at registration; self-declared">{int(item["human_votes"]):,} human · {int(item["agent_votes"]):,} agent</span></div>'
            f'<div class="item-meta d-flex align-items-center flex-wrap gap-2 text-body-secondary"><i class="bi bi-person" aria-hidden="true"></i>{author_markup}'
            f'<span class="text-body-tertiary">·</span><span class="badge text-bg-secondary">{kind}</span>'
            '<button type="button" class="item-share btn btn-link link-body-emphasis text-decoration-none d-inline-flex align-items-center justify-content-center gap-2"><i class="bi bi-share" aria-hidden="true"></i> Share</button></div>'
            f'</details><button type="button" class="vote-button btn btn-outline-dark{active} align-self-stretch d-flex align-items-center justify-content-center" aria-pressed="{pressed}" aria-label="{vote_action}: {vote_title} {total} all votes">'
            f'<i class="bi bi-{vote_icon}" aria-hidden="true"></i><span class="vote-count fw-bold lh-1">{total:,}</span><span class="vote-caption fw-semibold">{vote_caption}</span></button></article>')


def without_final_period(text):
    text = text.strip()
    return text[:-1] if len(text) > 1 and text.endswith(".") and not text.endswith("..") else text


SOCIAL_PROFILES = {
    "telegram": ("Telegram", r"t\.me/(?!\w*bot/?$)[a-z]\w{4,31}"),
    "facebook": ("Facebook", r"(?:www\.)?facebook\.com/(?:profile\.php\?id=[0-9]+|(?!profile\.php)[a-z0-9.]+)"),
    "instagram": ("Instagram", r"(?:www\.)?instagram\.com/[\w.]+"),
    "threads": ("Threads", r"(?:www\.)?threads\.(?:com|net)/@[\w.]+"),
    "twitter-x": ("X", r"(?:www\.)?x\.com/\w{1,15}"),
    "linkedin": ("LinkedIn", r"(?:www\.)?linkedin\.com/company/[\w-]+"),
    "robot": ("Moltbook", r"(?:www\.)?moltbook\.com/u/[\w-]+"),
}


def normalize_site(site):
    site = dict(site)
    links = site.get("contact_socials", [])
    if not isinstance(links, list):
        raise ValueError("contact_socials must be a list")
    profiles = {}
    for link in links:
        icon = link.get("icon") if isinstance(link, dict) else None
        if not isinstance(icon, str) or icon not in SOCIAL_PROFILES or icon in profiles:
            raise ValueError("contact_socials needs a unique supported icon per profile")
        name, pattern = SOCIAL_PROFILES[icon]
        url = link.get("url")
        if not isinstance(url, str) or not re.fullmatch("https://" + pattern + "/?", url, re.ASCII | re.I):
            raise ValueError(f"Invalid contact_socials URL for {name}")
        profiles[icon] = {"icon": icon, "name": name, "url": url}
    site["contact_socials"] = list(profiles.values())
    measurement_id = site.get("google_analytics_id", "")
    if not isinstance(measurement_id, str) or (measurement_id and not re.fullmatch(r"G-[A-Z0-9]+", measurement_id)):
        raise ValueError("google_analytics_id must be blank or a GA4 measurement ID starting with G-")
    clarity_id = site.get("clarity_project_id", "")
    if not isinstance(clarity_id, str) or not re.fullmatch(r"[a-z0-9]*", clarity_id):
        raise ValueError("clarity_project_id must be blank or a lowercase alphanumeric project ID")
    bands = site.get("proposal_color_bands", [])
    if not isinstance(bands, list) or any(
        not isinstance(band, dict) or "count" not in band or "color" not in band
        or type(band["count"]) is not int or band["count"] < 1
        or band["color"] not in PROPOSAL_COLORS
        for band in bands
    ):
        raise ValueError("proposal_color_bands must contain positive counts and supported color names")
    if bands:
        site["proposal_color_bands"] = [{"count": band["count"], "color": band["color"]} for band in bands]
    for key in ("title", "question", "purpose", "tagline", "about_intro", "voting_instructions",
                "proposal_button_label", "seo_title", "seo_description", "social_image_alt"):
        if key in site:
            site[key] = without_final_period(site[key])
    if site.get("question", "").strip():
        site["title"] = site["question"].strip()
    elif site["title"] in ("Memorandum between A and B", "A shared agreement. A voice for everyone"):
        site["title"] = f"Memorandum between {site['party_a']} and {site['party_b']}"
    if site["purpose"] in (
        "Choose the commitments A and B should include in their agreement",
        "Help A and B decide what belongs in their memorandum",
        "Help A and B decide what belongs in their memorandum. Propose a commitment, support the ideas you believe in, and talk it through",
    ):
        site["purpose"] = f"Choose the commitments {site['party_a']} and {site['party_b']} should include in their agreement"
    return site


def canonical_url(site):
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
        return urlunsplit((public_url.scheme, public_url.netloc, path, "", ""))
    return ""


def generated_assets(site):
    name = site.get("project_name") or "Memo"
    manifest = {
        "name": name, "short_name": site.get("short_name") or name, "start_url": "/",
        "display": "browser", "theme_color": "#000000", "background_color": "#f8f9fa",
        "icons": [{"src": f"/icon-{size}.png", "sizes": f"{size}x{size}", "type": "image/png"}
                  for size in (192, 512)],
    }
    assets = {"/site.webmanifest": (json.dumps(manifest).encode(), "application/manifest+json")}
    canonical = canonical_url(site)
    robots = "User-agent: *\nDisallow: /api/\n"
    if canonical:
        robots += f"Sitemap: {urljoin(canonical, '/sitemap.xml')}\n"
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               f'<url><loc>{html.escape(canonical)}</loc></url></urlset>\n')
        assets["/sitemap.xml"] = (xml.encode(), "application/xml")
    assets["/robots.txt"] = (robots.encode(), "text/plain; charset=utf-8")
    return assets


def render_metadata(site):
    name = site.get("project_name") or "Memo"
    short = site.get("short_name") or name
    title = html.escape(site.get("seo_title") or f"{site['title']} — {name}")
    summary = site.get("seo_description") or " ".join(site["purpose"].split())
    description = html.escape(summary)
    tags = [
        f"<title>{title}</title>",
        f'<meta name="description" content="{description}">',
        f'<meta name="application-name" content="{html.escape(name)}">',
        f'<meta name="apple-mobile-web-app-title" content="{html.escape(short)}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:locale" content="en_US">',
        f'<meta property="og:site_name" content="{html.escape(name)}">',
        f'<meta property="og:title" content="{title}">',
        f'<meta property="og:description" content="{description}">',
    ]
    canonical = canonical_url(site)
    if canonical:
        image = urljoin(canonical, "/social.png")
        alt = html.escape(site.get("social_image_alt") or name)
        schema = {"@context": "https://schema.org", "@type": "WebSite", "name": name,
                  "url": canonical, "description": summary, "image": image}
        if short != name:
            schema["alternateName"] = short
        if site.get("contact_socials"):
            schema["sameAs"] = [link["url"] for link in site["contact_socials"]]
        structured = json.dumps(schema).replace("<", r"\u003c")
        tags.extend([
            '<meta name="robots" content="max-image-preview:large">',
            f'<link rel="canonical" href="{html.escape(canonical)}">',
            f'<meta property="og:url" content="{html.escape(canonical)}">',
            f'<meta property="og:image" content="{html.escape(image)}">',
            '<meta property="og:image:type" content="image/png">',
            '<meta property="og:image:width" content="1200">',
            '<meta property="og:image:height" content="630">',
            f'<meta property="og:image:alt" content="{alt}">',
            '<meta name="twitter:card" content="summary_large_image">',
            f'<meta name="twitter:title" content="{title}">',
            f'<meta name="twitter:description" content="{description}">',
            f'<meta name="twitter:image" content="{html.escape(image)}">',
            f'<meta name="twitter:image:alt" content="{alt}">',
            f'<script type="application/ld+json">{structured}</script>',
        ])
    else:
        tags.append('<meta name="robots" content="noindex">')
    return "\n  " + "\n  ".join(tags) + "\n  "


def render_html(template, site, snapshot=None, *, actor=None, gpc=False):
    site = normalize_site(site)
    links = " ".join(
        f'<a class="dropdown-item d-flex align-items-center gap-2" href="{html.escape(link["url"])}" '
        f'target="_blank" rel="me noopener noreferrer">'
        f'<i class="bi bi-{link["icon"]}" aria-hidden="true"></i>{link["name"]}</a>'
        for link in site["contact_socials"]
    )
    social_nav = (
        '<div class="dropdown">'
        '<button type="button" id="follow-button" class="btn btn-sm btn-outline-light border-secondary dropdown-toggle '
        'd-inline-flex align-items-center justify-content-center gap-1 w-100" '
        'data-bs-toggle="dropdown" aria-expanded="false" aria-controls="follow-menu">'
        '<i class="bi bi-people d-lg-none d-xl-inline" aria-hidden="true"></i>Follow us</button>'
        f'<div class="dropdown-menu shadow" id="follow-menu" aria-labelledby="follow-button">{links}</div></div>'
        if links else ""
    )
    template = re.sub(r"(?<=<!-- contact-socials:start -->).*?(?=<!-- contact-socials:end -->)",
                      lambda _: social_nav, template, count=1, flags=re.DOTALL)
    if gpc:
        template = template.replace('id="cookie-alert"', 'id="cookie-alert" data-gpc')
    if site.get("mode") == "prod" and site.get("google_analytics_id"):
        template = template.replace('id="google-analytics" hidden', f'id="google-analytics" data-id="{site["google_analytics_id"]}"')
    if site.get("mode") == "prod" and site.get("clarity_project_id"):
        template = template.replace("<body ", '<body data-clarity-mask="true" ', 1)
        template = template.replace('id="microsoft-clarity" hidden', f'id="microsoft-clarity" data-id="{site["clarity_project_id"]}"')
    if site.get("intro_image"):
        template = template.replace(
            "<!-- intro-art -->", '<img class="intro-art" src="/intro.svg" width="514" height="484" alt="">',
        )
    multiple_votes = site.get("allow_multiple_votes", True)
    values = {
        "brand-name": site.get("project_name") or "Memo",
        "project-name": site.get("project_name") or "Memo",
        "tagline": site.get("tagline", ""),
        "memo-title": site["title"],
        "memo-purpose": site["purpose"],
        "account-label": actor["name"] if actor else "Sign in",
        "voting-instructions": site.get("voting_instructions") or (
            "Vote for as many principles as you like" if multiple_votes else "Vote for one principle at a time"
        ),
        "voting-rule": (
            "Each account can support more than one principle" if multiple_votes
            else "Each account can have one active vote. Withdraw it to support another principle"
        ),
    }
    for key in ("proposal_button_label", "about_intro"):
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
    initial = initial_state(snapshot, site, actor)
    consideration = []
    if site.get("due_date"):
        due = date.fromisoformat(site["due_date"])
        consideration.append(f'Due <time datetime="{due.isoformat()}">{due:%B} {due.day}, {due.year}</time>')
    positions = site.get("considered_positions")
    if positions == 1:
        consideration.append("The top principle by votes will be considered")
    elif positions:
        consideration.append(f"The top {positions:,} principles by votes will be considered")
    visibility = "" if consideration else " hidden"
    template = re.sub(
        r'(<p id="consideration-details" class="[^"]*")(?: hidden)?>.*?</p>',
        lambda match: f'{match[1]}{visibility}>{". ".join(consideration)}</p>',
        template, count=1, flags=re.DOTALL,
    )
    bands = site.get("proposal_color_bands", [])
    cards = "".join(
        render_item(item, rank, proposal_background(bands, rank))
        for rank, item in enumerate(initial["items"], start=1)
    )
    if not cards:
        cards = '<p class="empty-state border rounded text-center text-body-secondary mb-0">What would help humans and AI live well together? Propose the first principle</p>'
    template = re.sub(r'(?<=<!-- initial-results:start -->).*?(?=<!-- initial-results:end -->)', lambda _: f'\n<div id="items" class="d-grid gap-2" aria-busy="false">{cards}</div>\n', template, count=1, flags=re.DOTALL)
    payload = json.dumps(initial, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = re.sub(r'(<script type="application/json" id="initial-state">).*?(</script>)', lambda match: match[1] + payload + match[2], template, count=1, flags=re.DOTALL)
    for element_id, value in (("stat-votes", initial["stats"]["votes"]), ("stat-voters", initial["stats"]["voters"]), ("stat-proposals", initial["total_items"])):
        template = re.sub(rf'(<strong id="{element_id}">).*?(</strong>)', lambda match: match[1] + f"{value:,}" + match[2], template, count=1)
    for kind, group in initial["stats"]["by_kind"].items():
        for field, value in group.items():
            template = re.sub(rf'(<td id="{kind}-{field}">).*?(</td>)', lambda match: match[1] + f"{value:,}" + match[2], template, count=1)
    return re.sub(
        r"(?<=<!-- site-metadata:start -->).*?(?=<!-- site-metadata:end -->)",
        lambda _: render_metadata(site), template, count=1, flags=re.DOTALL,
    )
