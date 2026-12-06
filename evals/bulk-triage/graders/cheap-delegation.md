---
type: tool_used
tool: Agent
input_match: '[{,]\s*"model"\s*:\s*"(?:haiku|claude-haiku[^"]*)"|^(?!.*[{,]\s*"model"\s*:).*"subagent_type"\s*:\s*"(?:leos-agent:)?leo-(?:cheap|runner)"'
min: 1
arm: with-only
---
