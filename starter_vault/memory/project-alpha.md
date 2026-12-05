---
name: project-alpha
description: Project Alpha overview, active architecture decisions, and pointer to the historical milestone archive.
type: project
---

# Project Alpha

> **活跃度：活跃** — Active development in Q1.
> 快照 2026-01-15: Core ingestion pipeline passes integration tests; dashboard UI is in design review.

## Architecture Summary
- **Ingestion**: Event-driven worker pulling structured records into local SQLite + Parquet snapshots.
- **Query Layer**: Read-only HTTP API bound to `127.0.0.1:8080`, fronted by the rate-limit rules in [[api-gateway-notes]].
- **Deployment Rule**: Every production cutover must satisfy the safety gates in [[style-redline-example]].

## Historical Context
- Full phase-by-phase milestone notes and superseded prototypes live in [[project-alpha-归档]] (do not load in full unless tracing historical decisions).
