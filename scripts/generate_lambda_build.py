"""Create a reproducible Lambda ZIP from an explicit runtime allowlist."""

import argparse
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build(output=None, *, target="api"):
    if target not in ("api", "web"):
        raise ValueError("Unknown Lambda target")
    output = Path(output) if output else ROOT / ".code-build"
    output.mkdir(parents=True, exist_ok=True)
    files = [(ROOT / f"{target}-lambda/handler.py", "handler.py"), (ROOT / "shared/app_config.py", "shared/app_config.py"), (ROOT / "shared/data.default.json", "shared/data.default.json")]
    if target == "web":
        files.append((ROOT / "web-lambda/index.html", "web-lambda/index.html"))
    # Generic defaults are always present; ignored deployment-specific site copy is optional.
    local = ROOT / "shared/data.json"
    if local.is_file():
        files.append((local, "shared/data.json"))
    for path in sorted((ROOT / "shared/memo").glob("*.py")):
        files.append((path, f"shared/memo/{path.name}"))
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
