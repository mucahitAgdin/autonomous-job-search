# Deployment and bounded scheduling
Prerequisites: private persistent encrypted disk on a running Linux VM, Python 3.11+ or Docker Compose, independently authorized credentials and network access to documented sources. Use one candidate per SQLite file and one host; never expose the DB or logs. The VM can stay powered on while the desktop is off, but the agent does not perform 24/7 searching.

## Native VM
    python3 -m venv .venv
    . .venv/bin/activate
    pip install .
    umask 077
    ajs --state /private/state.sqlite onboard
    ajs --state /private/state.sqlite tick discovery
    ajs --state /private/state.sqlite serve --workflow discovery

Run independent email service only after granting email access:
    ajs --state /private/state.sqlite serve --workflow monitor

Configure OS service manager (systemd or equivalent) to keep these processes running, with restart on failure and secret-manager injection. The scheduler waits until next configured start/next email due, with cheap local settings refresh every five minutes so edits are noticed without an LLM/network polling loop. Due batches are bounded and checkpointed; independent email hours may be configured. Use ajs tick discovery --force for run-now only inside window. Do not start external work outside authorized hours. Time checks use timezone-aware UTC boundaries and current configuration.

## Docker Compose (two independent services)
    cp .env.example .env
    chmod 600 .env
    docker compose build
    docker compose run --rm discovery --state /state/demo.sqlite onboard --demo
    docker compose run --rm discovery --state /state/demo.sqlite tick discovery
    docker compose run --rm discovery --state /state/demo.sqlite cost
    docker compose run --rm discovery onboard
    docker compose up -d

Real onboarding uses separate state. Mount private resume read-only, securely inject credentials. Volume shared by non-root services (UID 10001). The built image includes deterministic runtime, optional candidate SDK/PDF extras require image customization or native install. Stop using docker compose stop (preserves volume), not down -v unless deleting intentionally.

## Acceptance and untested
This release validates native CLI inside the development Linux executor using separate processes and synthetic scheduled windows; no dedicated cloud VM, Docker daemon, account OAuth or permanent service is available here. Compose build/start, VM process persistence across host restarts and provider connectivity/credential refresh must be tested by deployer. No real applications/emails as tests. Verify next-start, stopping during end boundary, persisted queue after restart, read-only provider fixtures, consent, and candidate-only outbox delivery before enabling production. An already-started external request may finish after cutoff; durable intent prevents duplicate retries, unknown receipt requires reconciliation.
