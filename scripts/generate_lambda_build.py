"""Create a reproducible Lambda ZIP from an explicit runtime allowlist."""

import argparse
import hashlib
from importlib.metadata import distribution
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build(output=None, *, target="api"):
    if target not in ("api", "web"):
        raise ValueError("Unknown Lambda target")
    output = Path(output) if output else ROOT / ".code-build"
    output.mkdir(parents=True, exist_ok=True)
    source = ROOT / f"{target}-lambda"
    files = [(source / name, name) for name in ("handler.py", "app.py")]
    if target == "web":
        files.append((source / "index.html", "index.html"))
    else:
        files.append((source / "deps.py", "deps.py"))
    shared = ROOT / "shared"
    files.append((shared / "data.default.json", "shared/data.default.json"))
    for name in ("api_route_metadata", "app_config", "app_logging", "domain_models", "dynamo_access", "ip_blacklist",
                 "lambda_adapter", "notifications", "request_middleware", "shared_deps", "storage", "thread_utils",
                 "web", "web_route_metadata"):
        files.append((shared / f"{name}.py", f"shared/{name}.py"))
    # Only the pinned, pure Python ASGI packages belong in Lambda. The runtime supplies boto3.
    for requirement in (shared / "requirements.txt").read_text().splitlines():
        name, version = requirement.split("==")
        package = distribution(name)
        if package.version != version:
            raise ValueError(f"Install shared/requirements.txt before packaging {name}")
        for path in sorted(package.files):
            if path.suffix == ".py" or "licenses" in path.parts:
                if path.is_absolute() or ".." in path.parts:
                    raise ValueError("Invalid dependency path")
                files.append((Path(package.locate_file(path)), str(path)))
    # Generic defaults are always present; ignored deployment-specific site copy is optional.
    local = ROOT / "shared/data.json"
    if local.is_file():
        files.append((local, "shared/data.json"))
    for name in ("__init__", "assets", "audit", "auth", "dynamo_store", "events", "presentation"):
        files.append((shared / "memo" / f"{name}.py", f"shared/memo/{name}.py"))
    archive = output / f"{target}-function.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
        for source, destination in files:
            metadata = zipfile.ZipInfo(destination, date_time=(2026, 1, 1, 0, 0, 0))
            metadata.compress_type = zipfile.ZIP_DEFLATED
            package.writestr(metadata, source.read_bytes())
    with zipfile.ZipFile(archive) as package:
        for source, destination in files:
            if package.read(destination) != source.read_bytes():
                raise ValueError(f"Build verification failed for {destination}")
        if local.is_file() != ("shared/data.json" in package.namelist()):
            raise ValueError("Site settings changed during packaging")
    version = hashlib.sha256(archive.read_bytes()).hexdigest()[:16]
    versioned = output / f"{target}-function-{version}.zip"
    archive.replace(versioned)
    (output / f"{target}-version").write_text(version + "\n")
    return versioned


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", nargs="?", default="api", choices=("api", "web"))
    print(f"Lambda package: {build(target=parser.parse_args().target)}")
