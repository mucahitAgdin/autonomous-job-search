# Deployment and bounded scheduling
Prerequisites: private persistent encrypted disk on a running Linux VM, Python 3.11+ or Docker Compose, independently authorized credentials, optional runnable Chromium/browser capability, and network access to documented sources. Use one candidate per SQLite file and one host; never expose the DB or logs. The VM can stay powered on while the desktop is off, but the agent does not perform 24/7 searching.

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

Configure OS service manager (systemd or equivalent) to keep these processes running, with restart on failure and secret-manager injection. The scheduler waits until next configured start/next email due, with cheap local settings refresh every five minutes so edits are noticed without an LLM/network polling loop. Due batches are bounded and checkpointed; independent email hours may be configured. Use ajs tick discovery --force inside the normal window or ajs run-once --minutes N --confirm for an explicitly approved bounded immediate batch. Native host may open a separate bounded window with --native-host; it must actually provide and schedule the browser workflow. No skill installation creates a job or persistent session. Do not start external work outside authorized hours. Time checks use timezone-aware UTC boundaries and current configuration.

## Docker Compose (two independent services)
    cp .env.example .env
    chmod 600 .env
    docker compose build
    docker compose run --rm discovery --state /state/demo.sqlite onboard --demo
    docker compose run --rm discovery --state /state/demo.sqlite tick discovery
    docker compose run --rm discovery --state /state/demo.sqlite cost
    docker compose run --rm discovery onboard
    docker compose up -d

Real onboarding uses separate state. Mount private resume read-only, securely inject credentials. Volume shared by non-root services (UID 10001). The built image includes deterministic runtime, optional browser/Chromium, candidate SDK/PDF extras require image customization or native install. Stop using docker compose stop (preserves volume), not down -v unless deleting intentionally.

## Acceptance and untested
This release validates native CLI inside the development Linux executor using separate processes and synthetic scheduled windows; no dedicated cloud VM, Docker daemon, account OAuth or permanent service is available here. Compose build/start, VM process persistence across host restarts and provider connectivity/credential refresh must be tested by deployer. No real applications/emails as tests. Verify next-start, stopping during end boundary, persisted queue after restart, read-only provider fixtures, consent, and candidate-only outbox delivery before enabling production. An already-started external request may finish after cutoff; durable intent prevents duplicate retries, unknown receipt requires reconciliation.

## Private MCP on an always-available VM (v0.4)
Provision a dedicated Linux VM under the candidate's control, encrypted persistent disk, a non-root user, SSH public-key authentication, firewall/egress policy (block internal/private network destinations), and a secure interactive display/remote desktop for personal sign-in. No public HTTP MCP endpoint is included. Do not expose remote debugging, cookies, private sessions or the DB. Restrict access to the candidate's OS account. Install from extracted package as that user:

    python3 -m venv ~/.local/share/ajs/venv
    . ~/.local/share/ajs/venv/bin/activate
    pip install '.[mcp,browser,pdf]'
    playwright install chromium
    # If required, administrator installs system dependencies first:
    # playwright install --with-deps chromium
    ajs capabilities
    ajs onboard
    mkdir -p ~/.config/systemd/user
    cp deploy/ajs-*.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now ajs-discovery.service
    # Only after explicit read-only mailbox consent and secure credentials:
    systemctl --user enable --now ajs-monitor.service

Enable lingering for the dedicated user through the VM's administrator if required by the Linux distribution, so user services survive logout. Set optional email provider environment through a private secret manager or permission-0600 ~/.config/ajs/email.env; use separate read-only scopes. Inspect service status/logs without exposing candidate data. To connect a desktop MCP-compatible client to this VM, use stdio over SSH, with a pinned SSH host key and no agent forwarding: command `ssh`, args `["-T","candidate@YOUR_VM","/home/candidate/.local/share/ajs/venv/bin/ajs-mcp","--state","/home/candidate/.local/state/ajs/state.sqlite"]`. Replace placeholders with actual provisioned host/path. Do not configure both the local and remote server for the same candidate. Use the same VM's interactive desktop for `ajs browser-login JOB_ID` and complete personal checks directly; never transfer a profile/cookie between hosts. A site that needs an unavailable display or SSO unsupported by restricted form mode remains waiting. Site revocation deletes the corresponding local profile; separately revoke server sessions and backups as appropriate.

The scheduler can run known public feeds and queued verified portals autonomously within windows; new general/local web discovery and permission/field mapping still require an available trusted host search/verification workflow. This service is not a universal independent job-board crawler or always-on model. The SSH/service setup, on-host secured display, email credentials and production site access were not deployed or tested here. Validate strict controlled browser tests on the VM before enabling real automatic submissions.
