"""Create a reproducible Lambda ZIP from an explicit runtime allowlist."""

import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build(output=None):
    output = Path(output) if output else ROOT / ".code-build"
    output.mkdir(parents=True, exist_ok=True)
    files = [(ROOT / "api-lambda/handler.py", "handler.py"), (ROOT / "shared/app_config.py", "shared/app_config.py"), (ROOT / "shared/data.default.json", "shared/data.default.json")]
    files.append((ROOT / "web-lambda/index.html", "web-lambda/index.html"))
    # Generic defaults are always present; ignored deployment-specific site copy is optional.
    local = ROOT / "shared/data.json"
    if local.is_file():
        files.append((local, "shared/data.json"))
    files.extend((path, f"shared/memo/{path.name}") for path in sorted((ROOT / "shared/memo").glob("*.py")))
    archive = output / "api-function.zip"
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
    versioned = output / f"api-function-{version}.zip"
    archive.replace(versioned)
    (output / "api-version").write_text(version + "\n")
    return versioned


if __name__ == "__main__":
    print(f"Lambda package: {build()}")
