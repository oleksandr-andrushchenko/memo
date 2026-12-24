"""Package only allowlisted browser assets; never copy local config or runtime data."""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "shared"))

from app_config import create_store, load_config
from memo.assets import ASSETS, brand_assets
from memo.presentation import generated_assets, render_html


def build(output=None, *, store=None, snapshot=None, settings=None):
    output = Path(output) if output else ROOT / ".site-build"
    output.mkdir(parents=True, exist_ok=True)
    # Only manage files owned by this generator; no unrelated recursive deletions.
    template = (ROOT / "web-lambda/index.html").read_text()
    settings = settings or load_config()
    if snapshot is None:
        store = store if store is not None else create_store(settings)
        snapshot = store.snapshot(ranking="all", view="top", limit=10)
        snapshot["auth"] = {"google_enabled": settings.get("auth_provider") == "cognito" and settings.get("google_enabled", False), "local_email": settings.get("auth_provider") == "local", "development_login": settings.get("app_stage") in ("local", "dev", "test")}
    site = settings["site"]
    if "app_stage" in settings:
        site = {**site, "mode": settings["app_stage"]}
    (output / "index.html").write_text(render_html(template, site, snapshot))
    generated = generated_assets(site)
    if "/sitemap.xml" not in generated:
        (output / "sitemap.xml").unlink(missing_ok=True)
    for path, (body, _) in generated.items():
        (output / path.lstrip("/")).write_bytes(body)
    assets = {**ASSETS, **brand_assets(site)}
    if "/intro.svg" not in assets:
        (output / "intro.svg").unlink(missing_ok=True)
    for path, (source, _) in assets.items():
        target = output / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / source, target)
    return output


if __name__ == "__main__":
    print(f"Site assets: {build()}")
