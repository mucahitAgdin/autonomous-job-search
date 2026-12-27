# Autonomous Job Search

A private Agent Skill, Python CLI and portable MCP server for discovering jobs, matching candidates, submitting permitted applications under explicit authorization, and tracking employer responses.

**v0.4.0 — execution-layer preview.** Real-browser acceptance has not passed in the development environment.

## Features

- Job discovery, matching, candidate profiles and preferences
- Revocable, bounded authorization for automatic applications
- Browser execution, personal login handoffs and isolated persistent profiles
- Submission receipts, application tracking and duplicate detection
- Configurable execution windows, daily limits and budget controls
- Read-only Gmail and Outlook monitoring
- Portable MCP tools for compatible clients

## Agent Skill and plugins

Install the `skills/autonomous-job-search` directory using your compatible client. For Claude Code:

```sh
mkdir -p ~/.claude/skills
cp -R skills/autonomous-job-search ~/.claude/skills/
```

Then invoke `/autonomous-job-search`. To include the MCP server, first install the CLI below and keep its virtual environment on the client process PATH.

**Codex CLI:**

```sh
codex plugin marketplace add "$(pwd)"
codex plugin add autonomous-job-search@ajs-local
codex plugin list
codex mcp list --json
```

**Claude Code:** `claude --plugin-dir "$(pwd)"`

Other stdio MCP clients may configure the absolute `ajs-mcp` executable and private state path. See [runtime and MCP contract](skills/autonomous-job-search/references/runtime.md). Local Codex plugin registration was verified; Claude Code installation and model-driven use were not tested. Do not expose the single-candidate server unauthenticated over HTTP.

## CLI

Requires Python 3.11+ on Linux/macOS.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install '.[mcp,browser,pdf]'
playwright install chromium
ajs capabilities
ajs onboard
ajs tick discovery
```

Keep the private DB, CV and browser profiles outside the source repository. Review and explicitly approve the application policy before enabling automatic submission. For existing profiles, preview with `ajs enable-auto --verified-employers`; add `--confirm` only after reviewing it.

Configure a daily window:

```sh
ajs schedule --start 15:00 --end 18:00 --days all --timezone Europe/Istanbul --confirm
```

Browser execution requires verified employers, permitted forms and an available browser or authorized native host. Personal login, sensitive fields and unsupported portals remain manual handoffs. A durable submission intent and real confirmation are required to record a submission. See [browser protocol](skills/autonomous-job-search/references/browser.md).

## Demo

```sh
demo="$(mktemp -d)/demo.sqlite"
ajs --state "$demo" onboard --demo
ajs --state "$demo" tick discovery
```

Uses synthetic data. No real applications are submitted.

## Documentation

- [Cloud deployment](docs/cloud.md)
- [Integrations](docs/adapters.md)
- [Compatibility](docs/compatibility.md)
- [Security](docs/security.md)
- [Validation and capability matrix](docs/validation.md)

## Limitations

Chromium installation was blocked in the development environment; actual browser submission and cross-process session reuse remain unverified. General/local job discovery requires authorized host assistance. Live email, unattended cloud deployment and real employer submissions have not been verified. Installing the skill does not provision hosting.

## Tests

```sh
PYTHONPATH=skills/autonomous-job-search/scripts python -m unittest discover -s tests -v
```

Strict controlled browser acceptance (Linux, runnable Chromium and OS dependencies required):

```sh
playwright install --with-deps chromium
AJS_TEST_REAL_BROWSER=1 AJS_REQUIRE_REAL_BROWSER=1 PYTHONPATH=skills/autonomous-job-search/scripts python -m unittest discover -s tests -v
```

The strict gate must pass before claiming validated autonomous browser execution.
