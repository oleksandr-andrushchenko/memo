import contextlib
import html
import io
import json
import re
import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app_config import ROOT, load_config
from generate_site_build import build
from memo.presentation import render_html
from memo.store import Store
from memo.cli import seed


class PresentationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.template = (ROOT / "web-lambda/index.html").read_text()

    def settings(self, **values):
        return load_config({"MEMO_DB": str(self.path / "test.sqlite3"), **values}, site_file=self.path / "unused.json")

    def test_public_social_profiles_match_metadata_and_header(self):
        site = dict(self.settings()["site"], public_url="https://example.org", mode="prod")
        profiles = {"telegram": "t.me/SampleOrg", "instagram": "www.instagram.com/sample.org/",
                    "facebook": "www.facebook.com/SampleOrg", "threads": "www.threads.com/@sample.org",
                    "linkedin": "www.linkedin.com/company/sample-org/", "twitter-x": "x.com/SampleOrg",
                    "robot": "moltbook.com/u/sample_org"}
        links = [{"icon": icon, "url": "https://" + path} for icon, path in profiles.items()]
        page = render_html(self.template, dict(site, contact_socials=links))
        schema = json.loads(page.split('type="application/ld+json">')[1].split("</script>")[0])
        self.assertEqual(schema["sameAs"], [link["url"] for link in links])
        self.assertNotIn("<footer", page)
        header = page.split("</header>")[0].split("<header")[1]
        self.assertIn('aria-controls="follow-menu"', header)
        self.assertIn('Follow us</button>', header)
        menu = header.split('aria-labelledby="follow-button">')[1].split('</div>')[0]
        for link in links:
            self.assertEqual(page.count(f'href="{link["url"]}"'), 1)
            self.assertIn(f'href="{link["url"]}"', menu)
            self.assertIn(f'class="bi bi-{link["icon"]}"', menu)
        self.assertIn('Privacy &amp; cookies</button>', header)
        self.assertIn('</i>Moltbook</a>', menu)
        for url in ("https://moltbook.com/claim/example", "https://moltbook.com/u/sample_org?extra=1"):
            with self.assertRaisesRegex(ValueError, "contact_socials"):
                render_html(self.template, dict(site, contact_socials=[{"icon": "robot", "url": url}]))
        privacy = header.split('aria-labelledby="privacy-button">')[1].split('</div>')[0]
        self.assertIn('id="open-privacy"', privacy)
        self.assertIn('id="cookie-settings"', privacy)
        facebook = {"icon": "facebook", "url": "https://www.facebook.com/profile.php?id=123456789"}
        self.assertIn(f'href="{facebook["url"]}"', render_html(self.template, dict(site, contact_socials=[facebook])))
        facebook["url"] += "&tracking=1"
        with self.assertRaisesRegex(ValueError, "contact_socials"):
            render_html(self.template, dict(site, contact_socials=[facebook]))
        cleared = render_html(page, site)
        self.assertNotIn("follow-button", cleared)
        self.assertNotIn("follow-menu", cleared)
        self.assertNotIn("sameAs", cleared)
        for url in ("https://t.me/sample_bot", "https://t.me/+private", "https://t.me@evil.org/sample",
                    "http://t.me/sample", "https://t.me/sample?secret=1", "https://t.me/sample/42"):
            with self.assertRaisesRegex(ValueError, "contact_socials"):
                render_html(self.template, dict(site, contact_socials=[{"icon": "telegram", "url": url}]))

    def test_clarity_is_optional_and_production_only(self):
        site = self.settings()["site"]
        marker = 'id="microsoft-clarity" data-id='
        self.assertNotIn(marker, render_html(self.template, {**site, "mode": "prod"}))
        self.assertNotIn("data-clarity-mask", render_html(self.template, {**site, "mode": "prod"}))
        site["clarity_project_id"] = "abc123"
        for mode in ("local", "test", "dev"):
            self.assertNotIn(marker, render_html(self.template, {**site, "mode": mode}))
        page = render_html(self.template, {**site, "mode": "prod"})
        self.assertIn(f'{marker}"abc123"', page)
        self.assertIn('<body data-clarity-mask="true"', page)
        self.assertNotIn('id="google-analytics" data-id=', page)
        for invalid in (None, "abc/123", 'abc"><script>'):
            with self.assertRaisesRegex(ValueError, "clarity_project_id"):
                render_html(self.template, {**site, "clarity_project_id": invalid})

    def test_ga4_requires_a_configured_production_site(self):
        site = self.settings()["site"]
        marker = 'id="google-analytics" data-id='
        self.assertNotIn(marker, render_html(self.template, {**site, "mode": "prod"}))
        site_file = self.path / "site.json"
        site_file.write_text('{"google_analytics_id":"G-123456ABCD"}')
        site = load_config({}, site_file)["site"]
        for mode in ("local", "test", "dev"):
            self.assertNotIn(marker, render_html(self.template, {**site, "mode": mode}))
        build(self.path, snapshot={}, settings={"site": {**site, "mode": "prod"}})
        page = (self.path / "index.html").read_text()
        self.assertEqual(page.count(f'{marker}"G-123456ABCD"'), 1)
        for invalid in (None, "GTM-123", 'G-123"><script>'):
            site_file.write_text(json.dumps({"google_analytics_id": invalid}))
            with self.assertRaisesRegex(ValueError, "google_analytics_id"):
                load_config({}, site_file)

    def test_living_draft_is_readable_before_the_first_principle(self):
        site_file = self.path / "site.json"
        site_file.write_text(json.dumps({
            "project_name": "Human–AI Memorandum", "tagline": "Our shared future. Our shared principles.",
            "question": "How should humans and AI live together?", "party_a": "Humans", "party_b": "AI",
        }))
        page = render_html(self.template, load_config({}, site_file)["site"])
        self.assertNotIn("Humans + AI", page)
        self.assertIn('aria-hidden="true"></span>Living draft · Open for voting', page)
        self.assertIn('id="memo-title">How should humans and AI live together?</h1>', page)
        self.assertIn('property="og:site_name" content="Human–AI Memorandum"', page)
        self.assertIn("Our shared future. Our shared principles", page)
        self.assertIn("Propose the first principle", page)
        self.assertNotIn("Both parties approve", page)
        self.assertNotIn("<article", page)

    def test_default_introduction_matches_api_configuration_before_javascript(self):
        settings = self.settings(PARTY_A="Residents", PARTY_B="Organizers")
        site = settings["site"]
        self.assertEqual(site["title"], "Memorandum between Residents and Organizers")
        self.assertIn("Residents and Organizers", site["purpose"])
        rendered = render_html(self.template, site)
        self.assertIn(f'<h1 class="mb-0" id="memo-title">{site["title"]}</h1>', rendered)
        self.assertIn(f'id="memo-purpose">{site["purpose"]}</p>', rendered)
        self.assertIn('id="voting-instructions">Vote for as many principles as you like</p>', rendered)
        self.assertNotIn("Each account can support", rendered.split("</main>")[0])
        self.assertNotIn('>Memorandum between A and B<', rendered)
        self.assertEqual(render_html(rendered, site), rendered)

    def test_custom_text_is_escaped_and_not_replaced_with_generic_copy(self):
        site = self.settings(MEMO_TITLE='A <shared> agreement & "terms"', MEMO_PURPOSE='Agree on <em>clear</em> commitments.', PARTY_A="A & B")["site"]
        rendered = render_html(self.template, site)
        self.assertIn(html.escape(site["title"]), rendered)
        self.assertIn(html.escape(site["purpose"]), rendered)
        self.assertIn('<meta name="apple-mobile-web-app-title" content="Memo">', rendered)
        self.assertNotIn("<em>clear</em>", rendered)
        self.assertIn(f'<title>{html.escape(site["title"])} — Memo</title>', rendered)

    def test_static_build_contains_configured_copy_without_waiting_for_api(self):
        settings = self.settings(MEMO_TITLE="Our shared garden", MEMO_PURPOSE="Agree how to maintain the garden.")
        with patch("generate_site_build.load_config", return_value=settings):
            output = build(self.path / "site")
        page = (output / "index.html").read_text()
        self.assertIn('<h1 class="mb-0" id="memo-title">Our shared garden</h1>', page)
        self.assertIn('id="memo-purpose">Agree how to maintain the garden</p>', page)

    def test_live_site_build_renders_configured_search_social_and_page_copy(self):
        site_file = self.path / "site.json"
        site_file.write_text(json.dumps({
            "question": "How should we care for the park?",
            "seo_title": "Park plan & proposals",
            "seo_description": 'Vote on "park care" <proposals>.',
            "voting_instructions": "Choose the priorities you support.",
            "proposal_button_label": "Suggest a park improvement",
            "about_intro": "Read the plan & share your feedback.",
        }))
        settings = load_config({
            "APP_STAGE": "prod", "PUBLIC_URL": "https://memo.example/index.html?source=example",
        }, site_file=site_file)
        page = (build(self.path / "site", settings=settings, snapshot={}) / "index.html").read_text()
        self.assertIn("<title>Park plan &amp; proposals</title>", page)
        self.assertIn('content="Vote on &quot;park care&quot; &lt;proposals&gt;"', page)
        self.assertIn('<meta property="og:title" content="Park plan &amp; proposals">', page)
        self.assertIn('<link rel="canonical" href="https://memo.example/">', page)
        self.assertIn('<meta property="og:url" content="https://memo.example/">', page)
        self.assertIn('name="robots" content="max-image-preview:large"', page)
        self.assertIn('id="memo-title">How should we care for the park?</h1>', page)
        self.assertIn('id="voting-instructions">Choose the priorities you support</p>', page)
        self.assertIn('id="proposal-button-label">Suggest a park improvement</span>', page)
        self.assertRegex(page, r'<p\b[^>]*\bid="about-intro"[^>]*>Read the plan &amp; share your feedback</p>')

    def test_brand_and_crawl_files_follow_the_selected_site(self):
        source = self.path / "site.json"
        custom = self.path / "static/branding/park"
        shutil.copytree(ROOT / "static/branding/document", custom)
        (custom / "trees.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        (custom / "favicon.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><title>Park</title></svg>')
        source.write_text(json.dumps({
            "brand_icon": "park", "intro_image": "trees.svg", "project_name": "Park Council", "short_name": "Park",
            "social_image_alt": "Trees & paths", "seo_description": "Safe </script> copy.",
        }))
        settings = load_config({"APP_STAGE": "prod", "PUBLIC_URL": "https://memo.example/index.html?x=1#top"}, source)
        with patch("generate_site_build.ROOT", self.path), patch("generate_site_build.ASSETS", {}):
            (self.path / "web-lambda").mkdir()
            (self.path / "web-lambda/index.html").write_text(self.template)
            output = build(self.path / "site", settings=settings, snapshot={})
        page = (output / "index.html").read_text()
        self.assertIn('id="brand-name" class="text-truncate">Park Council</span>', page)
        self.assertIn('src="/intro.svg" width="514" height="484" alt=""', page)
        self.assertEqual((output / "intro.svg").read_bytes(), (custom / "trees.svg").read_bytes())
        self.assertIn('name="twitter:card" content="summary_large_image"', page)
        self.assertEqual(page.count('content="https://memo.example/social.png"'), 2)
        self.assertEqual(page.count('content="Trees &amp; paths"'), 2)
        schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', page)[1])
        self.assertEqual(schema["description"], "Safe </script> copy")
        self.assertEqual(schema["url"], "https://memo.example/")
        manifest = json.loads((output / "site.webmanifest").read_text())
        self.assertEqual(manifest["name"], schema["name"])
        self.assertEqual(manifest["short_name"], schema["alternateName"])
        self.assertIn("Sitemap: https://memo.example/sitemap.xml", (output / "robots.txt").read_text())
        self.assertIn("<loc>https://memo.example/</loc>", (output / "sitemap.xml").read_text())
        for brand in (custom, ROOT / "static/branding/document"):
            if brand != custom:
                build(output, settings=self.settings(), snapshot={})
                self.assertNotIn("/intro.svg", (output / "index.html").read_text())
                self.assertFalse((output / "intro.svg").exists())
                self.assertFalse((output / "sitemap.xml").exists())
                self.assertNotIn("Sitemap:", (output / "robots.txt").read_text())
            self.assertEqual((output / "favicon.svg").read_bytes(), (brand / "favicon.svg").read_bytes())
            for filename, size in (("favicon-48", 48), ("apple-touch-icon", 180), ("icon-192", 192), ("icon-512", 512), ("social", 1200)):
                png = (output / (filename + ".png")).read_bytes()
                self.assertEqual(struct.unpack(">II", png[16:24]), (size, 630 if filename == "social" else size))
        for key, value in (("brand_icon", "../private"), ("intro_image", "../private.svg"), ("intro_image", "data.json")):
            source.write_text(json.dumps({key: value}))
            with self.assertRaisesRegex(ValueError, key):
                load_config({}, source)

    def test_preview_uses_purpose_and_stays_out_of_search(self):
        settings = self.settings(APP_STAGE="dev", PUBLIC_URL="https://dev.example/", MEMO_PURPOSE="Agree on a park plan.")
        page = (build(self.path / "site", settings=settings, snapshot={}) / "index.html").read_text()
        self.assertIn('<meta name="description" content="Agree on a park plan">', page)
        self.assertIn('<meta name="robots" content="noindex">', page)
        self.assertNotIn('rel="canonical"', page)

    def test_optional_site_links_are_independent_and_escaped(self):
        site_file = self.path / "site.json"
        for name, other in (("github", "author"), ("author", "github")):
            key = f"{name}_url"
            site_file.write_text(json.dumps({key: "https://example.com/?a=1&b=2"}))
            site = load_config({}, site_file=site_file)["site"]
            page = render_html(self.template, site)
            self.assertIn(f'id="{name}-link" href="https://example.com/?a=1&amp;b=2"', page)
            self.assertIn(f'id="{other}-link" hidden', page)
            self.assertEqual(render_html(page, self.settings()["site"]), render_html(self.template, self.settings()["site"]))
            site_file.write_text(json.dumps({key: "javascript:alert(1)"}))
            with self.assertRaisesRegex(ValueError, key):
                load_config({}, site_file=site_file)

    def test_initial_header_uses_configured_support_and_request_account(self):
        site_file = self.path / "site.json"
        site_file.write_text(json.dumps({"support_url": "https://example.com/support?a=1&b=2", "allow_multiple_votes": False}))
        site = load_config({"SUPPORT_URL": ""}, site_file=site_file)["site"]
        actor = {"id": "test", "name": "Alex & team", "kind": "agent"}
        rendered = render_html(self.template, site, actor=actor)
        self.assertIn('id="support-form" class="d-grid" action="https://example.com/support?a=1&amp;b=2"', rendered)
        self.assertIn('id="account-label">Alex &amp; team</span>', rendered)
        self.assertNotRegex(rendered, r'id="sign-out"[^>]*\bhidden\b')
        self.assertIn('id="voting-instructions">Vote for one principle at a time</p>', rendered)
        self.assertRegex(rendered, r'<p\b[^>]*\bid="voting-rule"[^>]*>Each account can have one active vote\.')
        self.assertNotIn('id="ranking-description"', rendered)
        static = render_html(self.template, site)
        self.assertIn('id="account-label">Sign in</span>', static)
        self.assertRegex(static, r'id="sign-out"[^>]*\bhidden\b')

    def test_question_sets_heading_and_search_title_in_static_build(self):
        question = "What should A & B agree on?"
        (self.path / "site.json").write_text(json.dumps({"question": question}))
        settings = load_config({"MEMO_DB": str(self.path / "test.sqlite3")}, site_file=self.path / "site.json")
        self.assertEqual(settings["site"]["title"], question)
        self.assertEqual(load_config({"MEMO_QUESTION": ""}, site_file=self.path / "site.json")["site"]["title"], question)
        with patch("generate_site_build.load_config", return_value=settings):
            page = (build(self.path / "site") / "index.html").read_text()
        self.assertIn('<h1 class="mb-0" id="memo-title">What should A &amp; B agree on?</h1>', page)
        self.assertIn('<title>What should A &amp; B agree on? — Memo</title>', page)
        self.assertEqual(self.settings(MEMO_QUESTION="  Another question?  ")["site"]["title"], "Another question?")

    def test_question_rejects_nontext_configuration(self):
        with self.assertRaisesRegex(ValueError, "question must be text"):
            self.settings(MEMO_QUESTION=123)

    def test_configured_consideration_details_are_in_initial_html_and_state(self):
        site_file = self.path / "site.json"
        site_file.write_text(json.dumps({"due_date": "2026-12-01", "considered_positions": 5}))
        settings = load_config({"MEMO_DB": str(self.path / "test.sqlite3")}, site_file=site_file)
        page = (build(self.path / "site", settings=settings) / "index.html").read_text()
        self.assertIn('Due <time datetime="2026-12-01">December 1, 2026</time>.', page)
        self.assertIn("The top 5 principles by votes will be considered", page)
        initial = json.loads(re.search(r'id="initial-state">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual(initial["config"]["due_date"], "2026-12-01")
        self.assertEqual(initial["config"]["considered_positions"], 5)

    def test_invalid_consideration_settings_are_rejected(self):
        site_file = self.path / "site.json"
        for field, value in (("due_date", "2026-02-30"), ("due_date", "20261201"),
                             ("considered_positions", 0), ("considered_positions", True)):
            with self.subTest(field=field, value=value):
                site_file.write_text(json.dumps({field: value}))
                with self.assertRaisesRegex(ValueError, field):
                    load_config({}, site_file=site_file)

    def test_initial_statistics_include_accounts_without_votes(self):
        store = Store(self.path / "stats.sqlite3")
        store.account("test:human", "Alex")
        store.account("test:agent", "Atlas", "agent")
        store.account("test:other-agent", "Nova", "agent")
        groups = store.snapshot()["stats"]
        for stats in (groups, {"by_kind": groups}):
            with self.subTest(stats=stats):
                page = render_html(self.template, self.settings()["site"], {"stats": stats})
                initial = json.loads(re.search(r'id="initial-state">(.*?)</script>', page, re.DOTALL)[1])
                self.assertEqual(initial["stats"]["by_kind"], groups)
                self.assertIn('<td id="human-participants">1</td>', page)
                self.assertIn('<td id="agent-participants">2</td>', page)
                self.assertEqual(initial["stats"]["voters"], 0)

    def test_static_build_has_first_ten_results_without_javascript(self):
        store = Store(self.path / "seed.sqlite3")
        with contextlib.redirect_stdout(io.StringIO()):
            seed(store)
        page = (build(self.path / "site", store=store, settings=self.settings()) / "index.html").read_text()
        snapshot = store.snapshot(ranking="all", view="top", limit=10)
        self.assertEqual(page.count('<article class="item-card card'), 10)
        self.assertNotRegex(page, r'<article class="item-card[^"]*\bbg-')
        self.assertEqual(page.count('<details class="item-content">'), 10)
        self.assertEqual(len(re.findall(r'<summary class="item-summary\b[^"\n]*"><h3 class="item-title\b[^"\n]*">', page)), 10)
        self.assertNotRegex(page, r'<details[^>]*\bopen\b')
        self.assertEqual(len(re.findall(
            r'</summary><div class="item-details\b[^"]*"><p[^>]*>[^<]+</p></div>'
            r'<div class="vote-breakdown\b[^"]*">.*?</details><button type="button" class="vote-button',
            page,
        )), 10)
        for item in snapshot["items"]:
            self.assertIn(f'id="item-{item["id"]}"', page)
            self.assertIn(html.escape(item["title"]), page)
        self.assertEqual([int(count) for count in re.findall(r'<span class="vote-count\b[^"]*">(\d+)</span>', page)],
                         [item["total_votes"] for item in snapshot["items"]])
        self.assertNotIn("Loading principles…", page)
        initial = json.loads(re.search(r'id="initial-state">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual((initial["view"], initial["limit"], initial["total_items"], initial["has_more"]), ("top", 10, 25, True))
        self.assertTrue(initial["next_cursor"])
        self.assertEqual(initial["next_cursor"], snapshot["next_cursor"])
        self.assertEqual([item["id"] for item in initial["items"]], [item["id"] for item in snapshot["items"]])
        self.assertEqual(initial["messages"], [])
        self.assertEqual(initial["auth"], {"google_enabled": False, "local_email": True, "development_login": True})

    def test_configured_proposal_color_bands_render_in_initial_html(self):
        bands = [{"count": 3, "color": "primary"}, {"count": 4, "color": "info"}]
        site_file = self.path / "site.json"
        site_file.write_text(json.dumps({"proposal_color_bands": bands}))
        settings = load_config({}, site_file=site_file)
        store = Store(self.path / "bands.sqlite3")
        with contextlib.redirect_stdout(io.StringIO()):
            seed(store)
        page = (build(self.path / "site", store=store, settings=settings) / "index.html").read_text()
        cards = re.findall(r'<article class="(item-card[^"]*)"', page)
        backgrounds = [next((name for name in card.split() if name.startswith("bg-")), None) for card in cards]
        self.assertEqual(backgrounds, ["bg-primary-subtle"] * 3 + ["bg-info-subtle"] * 4 + [None] * 3)
        initial = json.loads(re.search(r'id="initial-state">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual(initial["config"]["proposal_color_bands"], bands)

    def test_invalid_proposal_color_bands_are_rejected(self):
        site_file = self.path / "site.json"
        for bands in (None, [{"count": 0, "color": "info"}], [{"count": True, "color": "info"}],
                      [{"count": 10, "color": "red"}], [{"count": 10}]):
            with self.subTest(bands=bands):
                site_file.write_text(json.dumps({"proposal_color_bands": bands}))
                with self.assertRaisesRegex(ValueError, "proposal_color_bands"):
                    load_config({}, site_file=site_file)

    def test_embedded_results_are_escaped_and_never_contain_personal_session_data(self):
        store = Store(self.path / "escaped.sqlite3")
        author = store.account("test:author", "Author <name>", "agent")
        item = store.create_item(author["id"], 'Literal </script><img src=x onerror=alert(1)>', '<script>alert("details")</script>')
        store.vote(author["id"], item, True)
        snapshot = store.snapshot(actor_id=author["id"], ranking="all", limit=10)
        snapshot.update(actor={"email": "private@example.test"}, access_token="private-token")
        site = {**self.settings()["site"], "private_setting": "private-config-value"}
        page = render_html(self.template, site, snapshot)
        self.assertNotIn('<img src=x', page)
        self.assertNotIn('<script>alert', page)
        self.assertIn('Literal &lt;/script&gt;&lt;img', page)
        for value in ("private@example.test", "private-token", "private-config-value"):
            self.assertNotIn(value, page)
        payload = re.search(r'id="initial-state">(.*?)</script>', page, re.DOTALL)[1]
        self.assertNotIn("<", payload)
        initial = json.loads(payload)
        self.assertIsNone(initial["actor"])
        self.assertEqual(initial["items"][0]["supported"], 0)
        self.assertNotIn("actor_id", initial["items"][0])

    def test_production_snapshot_build_does_not_open_a_local_store(self):
        store = Store(self.path / "production.sqlite3")
        author = store.account("test:public", "Public author")
        store.create_item(author["id"], "A production proposal.")
        snapshot = store.snapshot(ranking="all", view="top", limit=10)
        with patch("generate_site_build.create_store", side_effect=AssertionError("No local data in production")):
            page = (build(self.path / "site", snapshot=snapshot, settings=self.settings()) / "index.html").read_text()
        self.assertIn("A production proposal.", page)
