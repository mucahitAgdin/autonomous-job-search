# Autonomous Job Search

An Agent Skill and Python CLI for discovering jobs, preparing applications, and tracking employer responses.

## Features

- Job discovery and matching
- Candidate profiles and preferences
- Application tracking and duplicate detection
- Configurable execution windows and daily limits
- Gmail and Outlook monitoring

## Agent Skill

Install the skills/autonomous-job-search directory using your compatible client.

For Claude Code:

```sh
mkdir -p ~/.claude/skills
cp -R skills/autonomous-job-search ~/.claude/skills/
```

Then invoke /autonomous-job-search.

## CLI

Requires Python 3.11+.

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install .
ajs onboard
ajs tick discovery
```

Configure a daily window:

```sh
ajs schedule --start 15:00 --end 18:00 --days all --timezone Europe/Istanbul --confirm
```

## Demo

```sh
ajs --state /tmp/ajs-demo.sqlite onboard --demo
ajs --state /tmp/ajs-demo.sqlite tick discovery
```

Uses synthetic data. No real applications are submitted.

## Documentation

- [Cloud deployment](docs/cloud.md)
- [Integrations](docs/adapters.md)
- [Compatibility](docs/compatibility.md)
- [Security](docs/security.md)

## Limitations

Direct submissions require an authorized integration. Other applications are handed off for manual submission. Live email and unattended cloud deployment have not yet been verified.

## Tests

```sh
PYTHONPATH=skills/autonomous-job-search/scripts python -m unittest discover -s tests -v
```
