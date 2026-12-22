"""Public files shared by the HTTP server and the static release build."""

ASSETS = {
    "/styles.css": ("static/styles.css", "text/css; charset=utf-8"),
    "/scripts.js": ("static/scripts.js", "text/javascript; charset=utf-8"),
    "/share.mjs": ("static/share.mjs", "text/javascript; charset=utf-8"),
    "/feed.mjs": ("static/feed.mjs", "text/javascript; charset=utf-8"),
    "/auth.mjs": ("static/auth.mjs", "text/javascript; charset=utf-8"),
    "/forms.mjs": ("static/forms.mjs", "text/javascript; charset=utf-8"),
}

VENDOR_FILES = (
    "bootstrap-LICENSE.txt",
    "bootstrap.bundle.min.js",
    "bootstrap.min.css",
    "fonts.css",
    "icons-LICENSE.txt",
    "icons.css",
    "icons.woff2",
    "jost-OFL.txt",
    "jost-cyrillic.woff2",
    "jost-latin-ext.woff2",
    "jost-latin.woff2",
    "source-sans-3-OFL.txt",
    "source-sans-3-cyrillic-ext.woff2",
    "source-sans-3-cyrillic.woff2",
    "source-sans-3-greek-ext.woff2",
    "source-sans-3-greek.woff2",
    "source-sans-3-latin-ext.woff2",
    "source-sans-3-latin.woff2",
    "source-sans-3-vietnamese.woff2",
)
_TYPES = {"woff2": "font/woff2", "css": "text/css", "js": "text/javascript", "txt": "text/plain"}
for filename in VENDOR_FILES:
    ASSETS["/vendor/" + filename] = ("static/vendor/" + filename, _TYPES[filename.rsplit(".", 1)[1]])


def brand_assets(site):
    brand = site.get("brand_icon", "document")
    if brand not in ("human-ai", "document"):
        raise ValueError("Unknown brand_icon")
    assets = {
        "/" + name: (f"static/branding/{brand}/{name}", "image/svg+xml" if name.endswith(".svg") else "image/png")
        for name in ("favicon.svg", "favicon-48.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "social.png")
    }
    if brand == "human-ai":
        assets["/intro.svg"] = ("static/branding/human-ai/intro.svg", "image/svg+xml")
    return assets
