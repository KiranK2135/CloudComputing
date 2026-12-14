"""Write the two files that depend on where the backend is deployed.

    python frontend/configure.py https://ug21-backend-xxxx.a.run.app

config.js   tells app.js the backend's address.
nginx.conf  web server settings, including the security headers. Its Content Security
            Policy only lets the page talk to our backend and load map tiles from the
            three tile services we use, so injected scripts or data leaks are blocked.
"""
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent

# Map tile services the page is allowed to load images from
TILE_HOSTS = [
    "https://server.arcgisonline.com",       # satellite basemap
    "https://tile.openstreetmap.org",        # street basemap
    "https://earthengine.googleapis.com",    # our classified maps
]

NGINX_TEMPLATE = """\
server {{
    listen 8080;
    server_name _;
    root /usr/share/nginx/html;
    index index.html;
    server_tokens off;

    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;

    # Security headers
    add_header Content-Security-Policy "{csp}" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header X-Frame-Options "DENY" always;
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;
    add_header Permissions-Policy "geolocation=(), camera=(), microphone=()" always;
    add_header Strict-Transport-Security "max-age=31536000" always;

    location / {{
        try_files $uri $uri/ =404;
    }}
}}
"""


def origin(url: str) -> str:
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SystemExit(f"Not a valid backend URL: {url!r}")
    return f"{parts.scheme}://{parts.netloc}"


def main(api_url: str) -> None:
    api = origin(api_url)
    csp = "; ".join([
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",          # Leaflet positions map tiles with inline styles
        "img-src 'self' data: " + " ".join(TILE_HOSTS),
        f"connect-src 'self' {api}",                 # the page may only call our backend
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])
    (HERE / "config.js").write_text(
        "// Written by configure.py: where the backend is deployed\n"
        f"window.UG21_CONFIG = {json.dumps({'API_URL': api})};\n")
    (HERE / "nginx.conf").write_text(NGINX_TEMPLATE.format(csp=csp))
    print("Backend address:", api)
    print("Wrote frontend/config.js and frontend/nginx.conf")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python frontend/configure.py <backend URL>")
    main(sys.argv[1])
