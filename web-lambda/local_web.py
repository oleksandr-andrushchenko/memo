"""Local equivalents of CloudFront's homepage aliases and allowlisted S3 assets."""

from importlib import import_module
from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response

from domain_models import Problem
from memo.assets import ASSETS, brand_assets
from memo.presentation import generated_assets
from request_middleware import register_request_middleware
from web import Application

web = import_module("web-lambda.app")
app = Application(routes=web.app.routes)
register_request_middleware(app)
ROOT = Path(__file__).resolve().parents[1]

app.get("/", name="index")(web.homepage)
app.get("/index.html", name="index-html")(web.homepage)


@app.get("/{filename:path}", name="local-file")
def local_file(request, filename):
    path = "/" + filename
    if path.startswith("/api/"):
        raise HTTPException(404)
    site = request.state.site
    file = ASSETS.get(path) or brand_assets(site).get(path)
    if file:
        source, content_type = file
        return Response((ROOT / source).read_bytes(), media_type=content_type)
    generated = generated_assets(site).get(path)
    if generated:
        body, content_type = generated
        return Response(body, media_type=content_type)
    raise Problem("Not found", 404)
