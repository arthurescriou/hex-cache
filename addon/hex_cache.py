"""mitmproxy addon: never-expiring disk cache for Hex package traffic.

Serves a cached copy of every successful GET to the Hex API and repository,
so a tarball or release is fetched from hex.pm at most once until it is
purged. Version lists change with every release: the API's expire and the
repository's are never cached.
"""

import json
import logging
import os
import pathlib
import re
import shutil
import tempfile
import time

from mitmproxy import http

CACHE_DIR = pathlib.Path(os.environ.get("HEX_CACHE_DIR", "/cache"))
# One line per cache event, read by `hexcache status`. Outlives container
# restarts, unlike the container log.
ACCESS_LOG = pathlib.Path(os.environ.get("HEX_CACHE_LOG", "/log/access.log"))

# Only package data is cached. Everything else on these hosts (OAuth, keys,
# publishing) is passed through untouched.
CACHEABLE = {
    "hex.pm": re.compile(r"^/api/packages/[a-z0-9_]+(/releases/[A-Za-z0-9.+-]+)?$"),
    # Not version lists (/packages/<name>): they change with every release.
    "repo.hex.pm": re.compile(r"^/tarballs/[a-z0-9_]+-[A-Za-z0-9.+-]+\.tar$"),
}

# A package's version list grows with every release, so it is reused only for
# this many seconds (0: never reused). Tarballs and single releases never
# change and are kept until purged.
VERSION_LIST_TTL = int(os.environ.get("HEX_CACHE_VERSION_LIST_TTL", "300"))
VERSION_LISTS = {"hex.pm": re.compile(r"^/api/packages/[a-z0-9_]+$")}

# Recomputed from the body on replay; hop-by-hop headers must not be replayed.
DROPPED_HEADERS = {"content-length", "transfer-encoding", "connection", "date", "age"}


def _entry(flow: http.HTTPFlow) -> pathlib.Path | None:
    request = flow.request
    pattern = CACHEABLE.get(request.pretty_host)
    if request.method != "GET" or pattern is None:
        return None
    # An authenticated request may return private data: never share it.
    if "authorization" in request.headers or request.query:
        return None
    if not pattern.match(request.path):
        return None
    return CACHE_DIR / request.pretty_host / request.path.lstrip("/")


def _is_stale(flow: http.HTTPFlow, meta_file: pathlib.Path) -> bool:
    request = flow.request
    pattern = VERSION_LISTS.get(request.pretty_host)
    if not pattern or not pattern.match(request.path):
        return False
    return time.time() - meta_file.stat().st_mtime >= VERSION_LIST_TTL


def _record(event: str, flow: http.HTTPFlow) -> None:
    url = flow.request.pretty_host + flow.request.path
    logging.info("hex-cache %-5s %s", event, url)
    ACCESS_LOG.parent.mkdir(parents=True, exist_ok=True)
    with ACCESS_LOG.open("a") as log:
        log.write(f"{int(time.time())} {event} {url}\n")


def request(flow: http.HTTPFlow) -> None:
    entry = _entry(flow)
    if entry is None:
        return
    meta_file = entry / "meta.json"
    if not meta_file.exists():
        _record("MISS", flow)
        return
    if _is_stale(flow, meta_file):
        flow.metadata["hex_cache_refresh"] = True
        _record("MISS", flow)
        return
    meta = json.loads(meta_file.read_text())
    headers = http.Headers(
        [(name.encode(), value.encode()) for name, value in meta["headers"]]
    )
    response = http.Response.make(meta["status"], b"", headers)
    response.raw_content = (entry / "body").read_bytes()
    response.headers["content-length"] = str(len(response.raw_content))
    response.headers["x-hex-cache"] = "hit"
    flow.response = response
    flow.metadata["hex_cache_hit"] = True
    _record("HIT", flow)


def response(flow: http.HTTPFlow) -> None:
    entry = _entry(flow)
    if entry is None or flow.metadata.get("hex_cache_hit"):
        return
    # Only 200s are kept: a package or release missing today (404) may be
    # published tomorrow, and a 429 must never be replayed.
    if flow.response is None or flow.response.status_code != 200:
        return
    headers = [
        (name, value)
        for name, value in flow.response.headers.items(multi=True)
        if name.lower() not in DROPPED_HEADERS
    ]
    # Staged in a sibling temp dir then moved in, so a concurrent reader never
    # sees a half-written entry.
    entry.parent.mkdir(parents=True, exist_ok=True)
    staging = pathlib.Path(tempfile.mkdtemp(dir=entry.parent, prefix=".tmp-"))
    (staging / "body").write_bytes(flow.response.raw_content or b"")
    (staging / "meta.json").write_text(
        json.dumps({"status": 200, "headers": headers})
    )
    if (entry / "meta.json").exists() and not flow.metadata.get("hex_cache_refresh"):
        shutil.rmtree(staging)
        return
    # The entry dir may already hold child entries (a package's releases), so
    # files are moved one by one. meta.json goes last: it marks the entry as
    # complete.
    entry.mkdir(exist_ok=True)
    for name in ("body", "meta.json"):
        os.replace(staging / name, entry / name)
    staging.rmdir()
    _record("STORE", flow)
