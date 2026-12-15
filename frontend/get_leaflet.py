"""Download Leaflet and Leaflet.draw into frontend/vendor/ and check they haven't been tampered with.

We serve these libraries from our own container instead of a public CDN, so the page
only runs code we have checked. Each package is downloaded from the npm registry and its
SHA-512 checksum is compared with the one npm publishes; a mismatch stops the script.

    python frontend/get_leaflet.py
"""
import base64
import hashlib
import io
import tarfile
from pathlib import Path

import requests

PACKAGES = [("leaflet", "1.9.4", "leaflet"), ("leaflet-draw", "1.0.4", "leaflet-draw")]
VENDOR = Path(__file__).resolve().parent / "vendor"


def fetch(package: str, version: str, folder: str) -> int:
    meta = requests.get(f"https://registry.npmjs.org/{package}/{version}", timeout=30).json()
    archive = requests.get(meta["dist"]["tarball"], timeout=60).content

    # Integrity check: compare the download with npm's published checksum
    algorithm, expected = meta["dist"]["integrity"].split("-", 1)
    actual = base64.b64encode(hashlib.new(algorithm, archive).digest()).decode()
    if actual != expected:
        raise RuntimeError(f"{package} {version}: checksum mismatch, download rejected")

    # Extract only package/dist/ and never write outside the vendor folder
    dest = VENDOR / folder
    count = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile() or not member.name.startswith("package/dist/"):
                continue
            rel = Path(member.name[len("package/dist/"):])
            if rel.is_absolute() or ".." in rel.parts:
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tar.extractfile(member).read())
            count += 1
    return count


if __name__ == "__main__":
    for package, version, folder in PACKAGES:
        n = fetch(package, version, folder)
        print(f"{package} {version}: checksum OK, {n} files -> frontend/vendor/{folder}/")
