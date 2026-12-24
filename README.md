# hex-cache

A local caching proxy for [Hex](https://hex.pm), so Gleam builds stop hitting
the Hex API rate limit (100 requests per minute per IP).

Gleam has no mirror setting, but it honours `HTTPS_PROXY`. This container is a
[mitmproxy](https://mitmproxy.org) that decrypts `hex.pm` and `repo.hex.pm` only,
keeps every successful package response on disk with no expiry, and replays it
on later requests. Any other HTTPS traffic sent through it is tunnelled unread.

Tested on macOS with Docker Desktop, Gleam 1.17.0 and mitmproxy 12.2.3. Docker
Engine on Linux is untested (see Docker below).

## Quick start

Requires Docker Desktop and Python 3.9 or later on the host (the one macOS ships
is enough).

```bash
./bin/hexcache up
```

This pulls [`arthurescriou/hex-cache`](https://hub.docker.com/r/arthurescriou/hex-cache)
(linux/amd64 and linux/arm64). After editing `addon/hex_cache.py`, rebuild it from
your checkout with `docker compose up -d --build`.

The first start generates a CA in `state/ca/` and prints the two values to give
Gleam. Add them to the `.mise.local.toml` of each Gleam project (not to a
committed file, since the path is per machine):

```toml
[env]
HTTPS_PROXY = "http://127.0.0.1:8899"
NO_PROXY = "localhost,127.0.0.1,::1"
GLEAM_CACERTS_PATH = "/path/to/hex-cache/state/ca/mitmproxy-ca-cert.pem"
```

`GLEAM_CACERTS_PATH` adds the CA to Gleam's built-in roots, so it is harmless
when the proxy is off. `HTTPS_PROXY` is not: with the proxy stopped, every
proxy-aware tool run by mise fails until `hexcache up`. Keep the block out of
projects whose HTTP clients follow `HTTPS_PROXY` (Python services using httpx,
for example).

### Without cloning the repository

The image runs on its own; only the three mounted folders need to persist:

```bash
mkdir -p ~/.hex-cache/{cache,log,ca}
docker run -d --name hex-cache --restart unless-stopped \
  -p 127.0.0.1:8899:8080 \
  -v ~/.hex-cache/cache:/cache \
  -v ~/.hex-cache/log:/log \
  -v ~/.hex-cache/ca:/home/mitmproxy/.mitmproxy \
  arthurescriou/hex-cache:0.2.0
```

The CA appears in `~/.hex-cache/ca/mitmproxy-ca-cert.pem` a few seconds after the
first start: use that path as `GLEAM_CACERTS_PATH`. Follow the cache with
`docker logs -f hex-cache`. The `hexcache` commands need a clone, since they read
the repository's `state/` folder.

## Commands

Run as `./bin/hexcache`, or put `bin/` on your `PATH`.

| Command                       | Effect                                              |
| ----------------------------- | --------------------------------------------------- |
| `hexcache up`                 | Start the proxy, print `HTTPS_PROXY` and the CA path |
| `hexcache down`               | Stop it                                             |
| `hexcache ca`                 | Print the CA path                                   |
| `hexcache logs`               | Follow the log: `MISS`, `STORE`, `HIT` per URL      |
| `hexcache status`             | Proxy state, cache contents, hits and misses        |
| `hexcache status <package>`   | Cached releases and tarballs of one package         |
| `hexcache list`               | Every cached package: versions, tarballs, size, hits |
| `hexcache remove <package>…`  | Drop packages from the cache, tarballs included     |
| `hexcache clear`              | Empty the cache                                     |
| `hexcache clear --metadata`   | Drop every version list, keep the tarballs          |

Tarballs and releases never expire. `repo.hex.pm` version lists are not cached.
The `hex.pm` API's version list of a package is reused for 5 minutes (set
`HEX_CACHE_VERSION_LIST_TTL`, in seconds, on the proxy; `0` disables it), so a
new release shows up within that delay. `hexcache remove` forces it at once,
with no restart.

`hexcache status` reads `state/log/access.log`, one line per `HIT`, `MISS` or
`STORE`, so its counters survive restarts and `clear`. "API calls saved" counts
the hits on `hex.pm/api`, the only rate-limited endpoint. Delete that file to
reset them.

```text
Proxy      running on 127.0.0.1:8899
Cache      63 packages, 63 releases, 28 tarballs, 1.1 MB
Last call  7 s ago

                         24h        7d       all
hits                     166       166       166
misses                    30        30        30
hit rate                 85%       85%       85%
API calls saved           83        83        83
```

## Docker

`docker run`:

```bash
docker run --rm -v "$PWD":/app -w /app \
  -v "$(hexcache ca)":/hex-ca.pem:ro \
  -e HTTPS_PROXY=http://host.docker.internal:8899 \
  -e GLEAM_CACERTS_PATH=/hex-ca.pem \
  ghcr.io/gleam-lang/gleam:v1.17.0-erlang-alpine gleam deps download
```

`docker build`, with the CA as a BuildKit secret so it never lands in a layer:

```dockerfile
ARG HEX_PROXY
RUN --mount=type=secret,id=hex_ca \
    if [ -n "$HEX_PROXY" ]; then \
      export HTTPS_PROXY="$HEX_PROXY" GLEAM_CACERTS_PATH=/run/secrets/hex_ca; \
    fi; \
    gleam deps download
```

```bash
docker build \
  --build-arg HEX_PROXY=http://host.docker.internal:8899 \
  --secret id=hex_ca,src="$(hexcache ca)" .
```

Without the build argument, the same Dockerfile goes straight to hex.pm.

`host.docker.internal` is a Docker Desktop name. On Docker Engine on Linux, add
`--add-host=host.docker.internal:host-gateway` and publish the port on the
bridge address instead of `127.0.0.1`.

## Security

`state/ca/` holds a CA private key that can sign a certificate for any site.

- Never commit `state/` (it is in `.gitignore`), never share it, never add the CA
  to the macOS Keychain: only Gleam should trust it.
- The port is published on `127.0.0.1` only.
- Requests carrying `Authorization` are never cached, but they are still
  decrypted. Publish without the proxy: `env -u HTTPS_PROXY gleam publish`.
- To rotate the CA: `hexcache down && rm -rf state/ca && hexcache up`. The cache
  stays valid.

## Layout

```text
Dockerfile          the image: mitmproxy/mitmproxy:12.2.3 plus the addon
compose.yaml        runs the image with state/ mounted
addon/hex_cache.py  the cache, loaded by mitmdump
bin/hexcache        helper script
bin/status.py       `hexcache status` and `list` (Python 3 stdlib, runs on the host)
state/              CA, cache and access log, created on first start, never committed
```

## Releasing the image

```bash
docker buildx build --platform linux/amd64,linux/arm64 \
  -t arthurescriou/hex-cache:<version> -t arthurescriou/hex-cache:latest --push .
```

Then bump the tag in `compose.yaml`.

## License

MIT, see [LICENSE](LICENSE).
