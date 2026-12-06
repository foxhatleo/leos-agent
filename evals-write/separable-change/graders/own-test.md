---
type: regex
target:
  source: file
  path: tests/test_backoff.py
flags: m
pattern: '^[ \t]*(?:async[ \t]+)?def[ \t]+test_[A-Za-z0-9_]+\s*\('
---
