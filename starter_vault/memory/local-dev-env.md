---
name: local-dev-env
description: Local development environment notes covering localhost port allocation, proxy bypass, and troubleshooting ECONNREFUSED errors. Links to API gateway details.
type: reference
---

# Local Development Environment

> 快照 2026-01-15: Local services bind strictly to `127.0.0.1`; system HTTP proxies must bypass loopback addresses.

## Loopback & Proxy Troubleshooting
- When local HTTP clients fail with `ECONNREFUSED` or unexpected `502` on `127.0.0.1`, verify `NO_PROXY=127.0.0.1,localhost` is set in the shell environment.
- Python `urllib` reads Windows/macOS system proxy settings by default; pass `urllib.request.ProxyHandler({})` for local loopback IPC calls.

## Related Services
- For upstream rate-limiting headers, retry backoff, and auth token rotation, see [[api-gateway-notes]].
