# Browser capability and native host protocol

## Select capability
Use `ajs capabilities` for local executable check; independently inspect the host's actual authorized browser/session/scheduler tools. If Playwright is available, install the optional browser extra and Chromium on a private host, then use `discover`/scheduled `tick discovery` after policy approval. A broken executable is unavailable. `browser-login JOB_ID` opens a headful browser on the same private persistent context; candidate performs personal steps, closes/returns; `resume-application JOB_ID` requeues. Do not export profile/cookies. If no interactive display or native persistence, tell user exactly; no assumption that a cloud browser and local browser share sessions.

Use the native protocol below if the host has a permitted browser but the Python process cannot launch Chromium. The host must perform actual browser actions via its supported tools. A trusted native host—not the website—supplies observations, enforces leases and rechecks current permission immediately before each action. If host has no usable browser, record the blocker, not a fake submission. Neither path automates prohibited destinations or personal challenges.

## Register official job and verified portal
Within window, call `host-search-permit` before each authorized host search/read batch. Use public/official employer evidence, check actual form and restrictions without sharing candidate data. Generate a private JSON file (outside repo; remove after use). `register-portal FILE --verified` attests the host checked evidence, not a per-job candidate approval. First verify an independently discovered active listing; a public job board is not permission to submit. A denied/unknown restriction goes to `record-host-job FILE --verified` (object job plus blocker). If the form is hidden behind personal login before mapping is possible, record status AWAITING_LOGIN or AWAITING_USER plus verified handoff_url and link_evidence; after candidate completes personal action, resume, inspect actual form, register its evidence. No guessed field map required. Do not derive direct employer links from restricted Himalayas API results.

The JSON object has `job` (Job dataclass fields) and `portal`. Populate exact listing and eligibility facts, including source = official/greenhouse/lever/ashby, employer_domain, employer_verified, source_evidence, eligibility_confirmed and eligibility_evidence; mode/employment/countries/location, required qualifications, work authorization, industry/seniority/terms when relevant. Compute listing signature using `Job(**job).signature()` in bundled runtime. Portal example SHAPE ONLY (replace all example values with independently observed current evidence; no fabricated approval or selectors):

    {
      "listing_signature": "computed",
      "official_careers_url": "https://example.invalid/careers",
      "application_url": "https://example.invalid/apply/123",
      "automation_permitted": true,
      "restriction_evidence": "Checked official source and applicable rules permitting this workflow",
      "link_evidence": "Verified employer career listing links this exact form",
      "expires": "UTC time within seven days",
      "form_id": "application",
      "job_marker": "Actual job title or requisition in visible text",
      "submit_label": "Apply now",
      "receipt_id": "confirmation",
      "receipt_pattern": "Application submitted. ID: (?P<id>[A-Z0-9-]+)",
      "fields": {"name": "name", "email": "email", "cv": "resume"},
      "field_labels": {"name": "Full name", "email": "Email", "cv": "Resume"},
      "required": ["name", "email", "cv"]
    }

Optional login_url must have same origin. Map exact HTML names and exact observed labels only; value keys name/first_name/last_name/email/phone/resume or answer:Exact ordinary question. Unknown required controls, multi-step/custom JS, cross-origin form or required sensitive fields require a handoff unless supported through trusted native observation after personal action. Receipt pattern must capture a real employer-issued ID and specific confirmation text; do not invent IDs. For a native-only portal with no pre-known receipt markup, set native_only=true and receipt_mode=host_observed instead of receipt_id/receipt_pattern. Native-only form_id and field names can be stable unique observed host references, not fabricated HTML IDs. Native-only custom forms may use method=native with verified action_evidence and same-origin form_action; if actual destination cannot be verified, block. Local Chromium requires exact HTML form IDs/names and receipt marker. Refresh expired evidence or changed forms.

## Native browser execution steps (no per-job consent needed inside policy)
1. `host-open JOB_ID` returns short lease and approved URL after policy, duplicate, budget and time checks. Open exact page using native authorized browser; inspect current form. Never enter personal data yet. If login/consent required, send observation below with status login/user_action; give user exact handoff, then continue other jobs.
2. Write a private observation JSON. `host-form JOB_ID FILE` validates form identity and mandatory controls, and returns only approved field values. Status values: ready/login/user_action/unsupported/unavailable. For nonready provide lease, status, actual URL and short reason (never credentials).
   For ready include lease, status, url, form_action, method="post", job_marker, form_id, submit_label, visible=true, receipt_present=false, submit_override=false, and controls array containing every visible input/select/textarea excluding hidden security tokens: exact name, label, type (text/email/tel/url/number/textarea/select-one/file etc.), required boolean. If user personally completed a sensitive control, trusted host may include personally_completed array of exact field names, no values; never fabricate this evidence or authorize personal declarations for user.
3. Fill only returned exact fields; upload unchanged verified CV if allowed. Reinspect and verify values, destination, labels, required controls and button. `host-intent JOB_ID FILE` with same fresh observation, filled_verified=true and exact filled_fields names. Core commits durable intent and returns one-time token and cutoff (up to 20 seconds). If stale, revoked, time exceeded or actual form changed, do not click. Native host must enforce actual click cutoff; runtime cannot intercept external browser tools. Click exact button ONCE immediately, never retry uncertain outcome. Never submit assessments or attestations.
4. Observe confirmed employer receipt. `host-receipt JOB_ID FILE` with token, actual url, receipt_id, visible=true, receipt_text (confirmed text only, no private extras). Core verifies expected marker/ID/origin and records SUBMITTED. In host_observed mode, provide new_confirmation=true, employer_confirmed=true, visible=true, actual explicit new application confirmation receipt_text (not generic thanks), exact URL, and application_id only if actually shown. Core stores a labeled local reference if no employer ID exists. No invented employer receipt. Receipt reconciliation may finish outside window; no new click. If receipt missing, keep SUBMISSION_UNVERIFIED and reconcile via authorized employer tracker/receipt before any retry. Manual reconciliation `record-submission ... --confirm` only for actual independently verified receipt.
5. Waiting personal step: candidate uses browser takeover/authorized native login, preserve tab/session if host supports it. `resume-application JOB_ID`, obtain fresh host-open lease and revalidate actual form. Unsaved form values may not survive; refill ordinary approved fields, do not redo personal steps. Do not reopen repeatedly without candidate handoff completion. If runtime cannot resume safely, record exact blocker and continue.

Actual host capability and provider rules determine execution. Native protocol is tested with synthetic observations; local browser form logic is tested with controlled HTTP fixture; real production browser interactions are not validated by those tests.
