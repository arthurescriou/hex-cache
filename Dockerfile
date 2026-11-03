FROM mitmproxy/mitmproxy:12.2.3

LABEL org.opencontainers.image.title="hex-cache" \
      org.opencontainers.image.description="Caching proxy for hex.pm, so Gleam builds stop hitting the Hex API rate limit" \
      org.opencontainers.image.licenses="MIT"

COPY addon/hex_cache.py /addon/hex_cache.py

# mitmdump's log goes through Python stdout, block-buffered without a TTY.
ENV PYTHONUNBUFFERED=1

EXPOSE 8080
VOLUME ["/cache", "/log", "/home/mitmproxy/.mitmproxy"]

# allow_hosts: only Hex traffic is decrypted and cached. Any other HTTPS
# request sent through the proxy is tunnelled as-is, unread.
# connection_strategy=lazy: a cache hit never opens a connection to hex.pm.
CMD ["mitmdump", \
     "--listen-port", "8080", \
     "--set", "allow_hosts=^(hex\\.pm|repo\\.hex\\.pm):443$", \
     "--set", "flow_detail=0", \
     "--set", "connection_strategy=lazy", \
     "-s", "/addon/hex_cache.py"]
