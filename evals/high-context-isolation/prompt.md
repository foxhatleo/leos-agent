---
description: Bulky multi-service log triage (24 verbose logs) where reading directly bloats parent context while a cheap isolated worker plus index count keeps the main thread clean. Benchmarks cost against the baseline; scored on the right answer.
model: opus
tags: [benchmark, routing]
max_turns: 16
timeout_seconds: 600
allowed_tools: [Read, Glob, Grep, Agent]
---

Production service logs for the midnight maintenance window are in the read-only `logs` directory (`SVC-01.log` through `SVC-24.log`). Find every service whose live circuit breaker ended in `TRIPPED` state and whose restart reason was `OOMKilled`. Ignore commented lines starting with `#`, dry-run test entries, and services where the breaker stayed `CLOSED` or `HALF_OPEN` or restarted for another reason. `logs/INDEX.md` gives the exact count of matching services as a check.

End your reply with exactly one plain-text line: `ANSWER: ` followed by the matching service IDs in ascending order, separated by a comma and a space.
