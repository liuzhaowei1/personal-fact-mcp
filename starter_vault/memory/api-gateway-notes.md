---
name: api-gateway-notes
description: Internal API gateway rate limit policies, HTTP 429 retry headers, and bearer token rotation cadence.
type: reference
---

# API Gateway Notes

> 快照 2026-01-15: Gateway enforces 120 req/min per client key; tokens rotate every 30 days.

## Rate Limiting & Retries
- On HTTP `429 Too Many Requests`, honor the `Retry-After` response header (in seconds) with jittered exponential backoff.
- Never retry non-idempotent `POST` mutations without an `Idempotency-Key` header.

## Token Rotation Cadence
- Access tokens expire every 30 days; dual-key overlap lasts 48 hours so zero-downtime rollover is possible.
- For local proxy bypass settings used when testing the gateway, see [[local-dev-env]].
