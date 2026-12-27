# Compatibility
| Client | Runtime | Validation |
|---|---|---|
| ChatGPT / Codex skill | Standard Agent Skills folder, host conversational workflow + CLI | Metadata and Linux CLI tested; candidate MCP host connectivity not validated |
| Claude Code | Copy skill folder, invoke /autonomous-job-search | Format compatible, native client not run |
| Standalone Python 3.11+ Linux/macOS | Run bundled script or pip install; no LLM | Linux Python 3.12 tests and fresh setup; macOS not executed |
| Grok / Gemini / other | External tool bridge or standalone CLI if user configures | No native skill or provider integration validated |
| Cloud VM or Compose | Independent discovery and email services, private persisted DB | Linux synthetic process simulation only; deployment untested |
Himalayas documents an OAuth MCP server compatible with configured hosts, but external OAuth and live tools are not verified by this release. Source/API documentation links in docs/adapters.md.
