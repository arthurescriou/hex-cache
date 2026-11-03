"""Print the state of the Hex cache. Called by `hexcache status` and `hexcache list`."""

# macOS ships Python 3.9, where `int | None` in a signature raises at import.
from __future__ import annotations

import collections
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / "state" / "cache"
ACCESS_LOG = ROOT / "state" / "log" / "access.log"
WINDOWS = [("24h", 86400), ("7d", 7 * 86400), ("all", None)]


def package_of(url: str) -> str:
    host, _, path = url.partition("/")
    parts = path.split("/")
    if parts[0] == "tarballs":
        # Hex package names never contain "-", so the first one ends the name.
        return parts[1].split("-", 1)[0]
    return parts[2] if host == "hex.pm" else parts[1]


def read_log() -> list[tuple[int, str, str]]:
    if not ACCESS_LOG.exists():
        return []
    events = []
    for line in ACCESS_LOG.read_text().splitlines():
        ts, event, url = line.split(" ", 2)
        events.append((int(ts), event, url))
    return events


def entries(pattern: str) -> list[pathlib.Path]:
    return [meta.parent for meta in CACHE.glob(pattern + "/meta.json")]


def disk_size() -> int:
    return sum(f.stat().st_size for f in CACHE.rglob("*") if f.is_file())


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def ago(ts: int | None) -> str:
    if ts is None:
        return "never"
    seconds = int(time.time()) - ts
    for unit, length in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= length:
            return f"{seconds // length} {unit} ago"
    return f"{seconds} s ago"


def proxy_running() -> bool:
    result = subprocess.run(
        ["docker", "compose", "--project-directory", str(ROOT), "ps", "--status", "running", "-q"],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0 and bool(result.stdout.strip())


def counts(events, since: int | None) -> collections.Counter:
    return collections.Counter(
        event for ts, event, _ in events if since is None or ts >= since
    )


def summary(events) -> None:
    now = int(time.time())
    state = "running on 127.0.0.1:8899" if proxy_running() else "STOPPED"
    print(f"Proxy      {state}")
    packages = {p.name for p in entries("hex.pm/api/packages/*")} | {
        p.name for p in entries("repo.hex.pm/packages/*")
    }
    releases = entries("hex.pm/api/packages/*/releases/*")
    tarballs = entries("repo.hex.pm/tarballs/*")
    print(
        f"Cache      {len(packages)} packages, {len(releases)} releases, "
        f"{len(tarballs)} tarballs, {human_size(disk_size())}"
    )
    print(f"Last call  {ago(events[-1][0] if events else None)}")
    print()
    print(f"{'':<18}" + "".join(f"{name:>10}" for name, _ in WINDOWS))
    windows = [counts(events, None if span is None else now - span) for _, span in WINDOWS]
    api_hits = [
        sum(
            1
            for ts, event, url in events
            if event == "HIT" and url.startswith("hex.pm/api/") and (span is None or ts >= now - span)
        )
        for _, span in WINDOWS
    ]
    rows = [
        ("hits", [c["HIT"] for c in windows]),
        ("misses", [c["MISS"] for c in windows]),
        ("hit rate", [f"{c['HIT'] / (c['HIT'] + c['MISS']):.0%}" if c["HIT"] + c["MISS"] else "-" for c in windows]),
        ("API calls saved", api_hits),
    ]
    for label, values in rows:
        print(f"{label:<18}" + "".join(f"{value:>10}" for value in values))
    top = collections.Counter(package_of(url) for _, event, url in events if event == "HIT")
    if top:
        print()
        print("Most served packages (all time)")
        for name, hits in top.most_common(10):
            print(f"  {name:<28}{hits:>6} hits")


def cached_packages() -> list[str]:
    names = {p.name for p in entries("hex.pm/api/packages/*")}
    names |= {p.name for p in entries("repo.hex.pm/packages/*")}
    names |= {package_of("repo.hex.pm/tarballs/" + p.name) for p in entries("repo.hex.pm/tarballs/*")}
    return sorted(names)


def package_files(name: str) -> list[pathlib.Path]:
    roots = [
        CACHE / "hex.pm" / "api" / "packages" / name,
        CACHE / "repo.hex.pm" / "packages" / name,
        *CACHE.glob(f"repo.hex.pm/tarballs/{name}-*"),
    ]
    return [f for root in roots for f in ([root] if root.is_file() else root.rglob("*")) if f.is_file()]


def listing(events) -> None:
    names = cached_packages()
    if not names:
        print("Cache is empty")
        return
    hits = collections.Counter(package_of(url) for _, event, url in events if event == "HIT")
    last = {package_of(url): ts for ts, _, url in events}
    rows = []
    for name in names:
        versions = sorted(p.name for p in entries(f"hex.pm/api/packages/{name}/releases/*"))
        tarballs = entries(f"repo.hex.pm/tarballs/{name}-*")
        size = sum(f.stat().st_size for f in package_files(name))
        rows.append((name, ", ".join(versions) or "-", str(len(tarballs)), human_size(size), str(hits[name]), ago(last.get(name))))
    header = ("PACKAGE", "VERSIONS", "TARBALLS", "SIZE", "HITS", "LAST CALL")
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(len(header))]
    for row in [header, *rows]:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    print(f"\n{len(names)} packages")


def package_detail(name: str, events) -> None:
    releases = sorted(p.name for p in entries(f"hex.pm/api/packages/{name}/releases/*"))
    tarballs = sorted(
        p.name.removeprefix(f"{name}-").removesuffix(".tar")
        for p in entries(f"repo.hex.pm/tarballs/{name}-*")
    )
    registry = (CACHE / "repo.hex.pm" / "packages" / name / "meta.json").exists()
    mine = [(ts, event) for ts, event, url in events if package_of(url) == name]
    hits = sum(1 for _, event in mine if event == "HIT")
    misses = sum(1 for _, event in mine if event == "MISS")
    print(f"Package    {name}")
    print(f"Registry   {'cached' if registry else 'not cached'}")
    print(f"Releases   {', '.join(releases) or '-'}")
    print(f"Tarballs   {', '.join(tarballs) or '-'}")
    print(f"Traffic    {hits} hits, {misses} misses, last call {ago(mine[-1][0] if mine else None)}")


def main() -> None:
    events = read_log()
    if sys.argv[1:] == ["--list"]:
        listing(events)
    elif len(sys.argv) > 1:
        package_detail(sys.argv[1], events)
    else:
        summary(events)


if __name__ == "__main__":
    main()
