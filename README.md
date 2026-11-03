# hex-cache

A local caching proxy for [Hex](https://hex.pm), so Gleam builds stop hitting
the Hex API rate limit (100 requests per minute per IP).

Gleam has no mirror setting, but it honours `HTTPS_PROXY`. This container is a
[mitmproxy](https://mitmproxy.org) that decrypts `hex.pm` and `repo.hex.pm` only,
keeps every successful package response on disk with no expiry, and replays it
on later requests. Any other HTTPS traffic sent through it is tunnelled unread.

Full design notes, test results and gotchas:
[Local Hex caching proxy](https://claude.ai/artifact/LJtdctgo3fWCdBSARjf2CR).

## Quick start

Requires Docker Desktop.

```bash
./bin/hexcache up
```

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

## Commands

Run as `./bin/hexcache`, or put `bin/` on your `PATH`.

| Command                       | Effect                                              |
| ----------------------------- | --------------------------------------------------- |
| `hexcache up`                 | Start the proxy, print `HTTPS_PROXY` and the CA path |
| `hexcache down`               | Stop it                                             |
| `hexcache ca`                 | Print the CA path                                   |
| `hexcache logs`               | Follow the log: `MISS`, `STORE`, `HIT` per URL      |
| `hexcache stats`              | Entry counts and disk size                          |
| `hexcache purge <package>`    | Forget one package's version list and release info  |
| `hexcache purge --metadata`   | Forget every version list, keep tarballs            |
| `hexcache purge --all`        | Empty the cache                                     |

Nothing expires. The cached version list of a package does not show releases
published after it was first fetched, so `gleam deps update` and `gleam add`
miss them until you purge that package. No restart is needed after a purge.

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
compose.yaml        the proxy container (mitmproxy/mitmproxy:12.2.3)
addon/hex_cache.py  the cache, loaded by mitmdump
bin/hexcache        helper script
state/              CA and cache, created on first start, never committed
```
