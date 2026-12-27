# Autonomous Job Search 0.2.0

Portable Agent Skill and private Python CLI for job seekers. Discover opportunities, match confirmed candidate information, prepare a manual or authorized application workflow, track employer responses, and run bounded batches in candidate-selected hours.

**Status:** tested deterministic runtime and controlled provider fixtures; no production employer submission, live candidate OAuth tracker, live email account or deployed cloud VM validated. License choice pending owner approval.

## Quick start — no SDK or LLM required

From the repository root on Linux/macOS with Python 3.11+:

    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite onboard --demo
    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite tick discovery
    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite tick discovery
    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite cost
    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite export

Use a fresh DB filename if rerunning setup. This creates a fictional Canadian nurse, a synthetic window spanning current time, and three synthetic postings; first scheduled tick processes bounded work, duplicate tick is idle. No external requests, model calls or submissions. Example with a selected schedule (run when local time is inside that window):

    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite schedule --start 15:00 --end 18:00 --days all --timezone Europe/Istanbul --confirm
    python skills/autonomous-job-search/scripts/ajs_cli.py --state /tmp/ajs-v02-demo.sqlite tick discovery --force

Outside the window force/run-now is also blocked. This is intentional, even for preview.

For a normal installed CLI:

    python3 -m venv .venv
    . .venv/bin/activate
    pip install .
    ajs --help

Optional PDF: pip install '.[pdf]'. Optional candidate tracker transport: pip install '.[candidate]'. Windows via WSL or Linux VM.

## Guided real-candidate setup

    ajs --state /private/ajs.sqlite onboard
    ajs --state /private/ajs.sqlite window-status
    ajs --state /private/ajs.sqlite settings
    ajs --state /private/ajs.sqlite tick discovery

Onboarding asks identity, profile and confirmed evidence, optional CV path, countries/work authorization, roles, skills, constraints, start/end, weekdays, timezone, daily cap, batch/API limits and optional model budgets. It configures Himalayas discovery automatically (no employer board IDs); asks separate consent for optional email window and scoped auto policy. No automatic submitter is enabled by onboarding. Input stays private; do not store credentials or personal files in the repository. If using a CV, extract raw text with ajs extract-cv FILE and review claims before entering them; no invented facts. Existing profile JSON import remains supported, as does ajs edit-profile (interactive). Profile changes revoke prior automatic permission.

### Edit in natural language or flags

    ajs settings "Every day from 15:00 to 18:00, Europe/Istanbul"
    ajs settings "Every day from 15:00 to 18:00, Europe/Istanbul" --confirm
    ajs settings "daily application limit 3" --confirm
    ajs schedule --start 22:00 --end 02:00 --days mon,tue,wed,thu,fri --timezone Europe/Istanbul --confirm
    ajs schedule --email --start 08:00 --end 21:00 --days all --timezone Europe/Istanbul --confirm
    ajs limits --daily-applications 5 --batch-size 20 --daily-jobs 100 --daily-requests 30 --daily-batches 6 --confirm

Use AJS_STATE or --state consistently. Settings text accepts supported English/Turkish schedule phrases, plus explicit limit phrases (application limit, batch size, token budget, cost budget). It is a narrow deterministic parser, not a general LLM. A skill-compatible host can translate other natural-language updates into structured flags or the private interactive/profile workflow, preview and ask for confirmation.

### Schedule behavior and operating cost
- Upgrade from v0.1.0: start-only schedules and previous automatic authorization are disabled until you explicitly configure the end time and confirm a new scope. Previously submitted records are preserved.
- Work runs only in the chosen half-open window [start,end). Overnight windows use the weekday of their start. Nonexistent DST wall time moves to the first valid minute; ambiguous start uses earliest, end latest instant; one window ID across a repeated hour.
- One source page per source per batch, persistent source cursor per mode (preview/execute), pending job queue, batch/job/request/attempt usage ledger. Once done, quota exhausted or cutoff reached, no new work in that window; remaining jobs resume in a later window. Source backoff respects Retry-After (minimum one hour for 429). Local calendar date controls daily limits; overnight crossings use the new calendar day.
- Run-now never overrides window, pause, revocation, or budget. Recheck before source requests, processing, adapter validation and submission. Complete or uncertain in-flight receipts remain durable; no blind retry.
- Runtime contains no model provider and actual runtime model usage is zero. Token/cost settings reserve any future model use (0 means no model); external host-model tokens and cloud bills are not metered or guaranteed by this CLI. The code never starts an idle model loop or paid model request. ajs cost shows persisted counts and zero local model costs. Keep external model/API charges separately controlled.
- ajs serve --workflow discovery runs only due batches. ajs serve --workflow monitor is independent and uses low-frequency read-only email polling (default 60 minutes; minimum 15). Outside the windows, inexpensive local settings refresh at most every five minutes can notice schedule edits; no network or model calls.

## Discovery, applications and tracking

- [Himalayas Remote Jobs API](https://himalayas.app/docs/remote-jobs-api) supports keyword/country search; it is remote-only. Read public listings with optional free HIMALAYAS_API_KEY; respect rate limits, attribution and original applicationLink. Do not scrape protected pages, substitute a direct ATS link or infer global eligibility. Newly found opportunities are manual handoffs.
- Public ATS discovery remains implemented for Greenhouse, Lever and Ashby. A host with authorized web search can find relevant employers' *independent official career pages*, confirm their linked ATS boards, and dynamically register using ajs register-board --employer NAME --careers-url URL --board-url URL --evidence TEXT --confirm. The runtime derives board identifier; candidate does not supply IDs. Do not derive boards from Himalayas listings. Standalone uses general search plus these registered boards; it does not independently roam the Web for official board links.
- Review the report, use ajs handoff JOB_ID for original link, blockers and safe host procedure; use ajs draft JOB_ID for basic truthful cover letter. A real candidate can apply through the permitted hosted form, then ajs record-submission JOB_ID --receipt ID --evidence "confirmed employer receipt" --confirm. Never record link opening or a tracker save as submission.
- Candidate-side integration: ajs candidate-track JOB_ID is a safe dry preview of official Himalayas MCP save_job (status saved, not applied). If candidate has separately authorized MCP account and provided host-issued OAuth token AJS_HIMALAYAS_OAUTH_TOKEN, install optional candidate extra and use ajs candidate-track JOB_ID --execute --confirm inside the allowed window. The tool schema is checked at runtime; no CV/answers sent. The authenticated MCP tool get_apply_link is host-only, when the candidate decides to apply to a job obtained directly from MCP; it marks the provider tracker applied but does not submit an employer form. For API-derived jobs retain applicationLink. The skill supports the authorized host workflow and manual final submission.
- No public candidate-side direct employer-submit API was verified. Ordinary job seekers do not have employer Greenhouse credentials. The restricted employer-authorized adapter remains available only for genuine employer/partner scope; all other destinations hand off. No bypasses.

### Bounded automatic authority
If an authorized adapter is installed, configure submitter and scheduled_execute explicitly, then authorize private search policy (examples/search-policy.template.json) or single-job list. Profile/config changes revoke old permission.
Search policy is candidate-bound, expires within 90 days, sources, roles, countries, employment/work modes, independently verified employer domains (or explicit verified-employer-only consent), data fields and exact approved screening answers. A new job may proceed without a per-ID approval only when trusted evidence establishes employer, active eligibility, actual form and all material answers. A trusted adapter can inspect the current form read-only; unsupported/unknown/sensitive fields require review. Confirm a job manually with ajs confirm-job FILE --confirm when needed; approval includes listing signature and evidence. No automatic consent/attestations, legal or sensitive questions, assessments, identity verification, payments, CAPTCHA/MFA, or unconfirmed answers. Even with policy approval, request must be revalidated immediately before submission.

## Email

See docs/adapters.md for Gmail/Graph read-only tokens, optional trusted authserv verification and candidate-only SMTP. Consent separately: ajs consent email grant --confirm, ajs monitor. No email is sent by read-only monitor; SMTP notifications need additional explicit consent and credentials. Full inline text is processed transiently, attachments/quoted content are not followed. Classifications cover selected English, Turkish, Spanish, French, German phrases. Explicit ISO or supported localized day/month/year deadlines with timezone are converted to candidate timezone; ambiguous deadlines require review. Sender header alone never authenticates mail. Matched verified employer/application ID or role + authenticated transport evidence can advance lifecycle; request/reminder/deadline stored as pending action. Sender uncertainty, ambiguous matches and old messages do not regress status. Resolve reviewed actions with ajs resolve-action ID --confirm. No external email tests or mailbox credentials required for controlled fixture tests.

## Deploy and verify

See docs/cloud.md for native VM and Docker Compose. No local extension or desktop required once running on actual cloud VM. Neither installing a skill nor running a local dry test provisions hosting. ajs pause, ajs resume, ajs revoke, ajs status, ajs export, ajs delete --confirm; revoke external credentials and delete backups separately.

    PYTHONPATH=skills/autonomous-job-search/scripts python -m unittest discover -s tests -v

Read docs/validation.md and docs/compatibility.md for exact tested boundaries. Local deterministic alias groups and adjacent roles are limited, not a general semantic model; uncertain required skills wait for review. Actual OAuth, public API connectivity in production, cloud restart, and arbitrary clients must be verified by integrator before enabling real actions. No broad autonomous submission or native Grok/Gemini claims.
