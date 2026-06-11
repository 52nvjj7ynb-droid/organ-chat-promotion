# Chat-Promotion Organ — Contract

A pure decider that plans the promotion of a `chat_sales` prospect
interview from the DataFlow Advisory marketing tenant onto the prospect's
own client tenant. Extracted from discovery-engine's
`app/services/chat_promotion.py` (`promote_chat_to_tenant` +
`_extract_prospect_email`).

## What the organ does (pure)

Given the **already-loaded** source-interview facts and the spine-resolved
target tenant / project / user / idempotency result, it:

1. Validates the promotion is allowed (in the same order as the source
   service): source present → target tenant present → not the same tenant →
   not already promoted → target project resolved → target user resolved.
2. Extracts a best-effort prospect email from the source interview.
3. Emits the full **copy plan** — the new `Interview` row spec, one
   `{question, answer}` spec per source Q/A (re-sequenced 1..N), and the
   provenance bag stamped on `metadata_json.promoted_from`.

It is deterministic, stdlib-only, makes no DB / network / clock calls, and
fails safe to `action="skip"` on malformed or empty input — it never emits a
confident `promote` it cannot justify.

## What stays in the spine (impure)

- Loading the source `Interview` (+ Questions / Answers / User) and the
  target `Tenant` from the DB.
- Resolving the target `default` project id
  (`_resolve_default_project_id`) and the attribution user id
  (`_resolve_first_admin_user_id`) — passed as `target_project_id` /
  `target_user_id` (`null` = could not resolve).
- The idempotency lookup `_find_existing_promotion` — passed as
  `existing_promotion_interview_id` (`null` = no prior promotion).
- Inserting the planned rows + commit, then running
  `fact_extractor.extract_and_persist` (best-effort, fail-open).
- Stamping the wall-clock `promoted_at` — injected via
  `context.promoted_at`; the spine fills it after the fact when absent.

## Ports

See `ports.json`. Mapped to the vendored connection-standard vocabulary in
`types.json` (the canonical `orchestrator@feat/drift-gate/types.json` was
404 at build time — see the note in that file).

### Inputs (read from `state`)

| name | type | required | meaning |
|------|------|----------|---------|
| `source_interview` | object | yes | the loaded chat_sales interview (id, tenant_id, project_id, interview_type, status, job_role, business_function, opening_idea, closing_idea, summary, started_at, completed_at, user_email, questions[]) |
| `target_tenant_id` | integer | yes | the prospect's own tenant to promote onto |
| `target_project_id` | integer | no | spine-resolved default project id; `null` → skip with error |
| `target_user_id` | integer | no | spine-resolved attribution user id; `null` → skip with error |
| `existing_promotion_interview_id` | integer | no | idempotency lookup result; non-null → skip (already promoted) |

`context.promoted_at` (string, optional) injects the provenance timestamp.
Context keys are **not** ports.

### Outputs (written under `output`)

| name | type | meaning |
|------|------|---------|
| `action` | string | `promote` or `skip` |
| `error` | string | skip reason; `null` on a `promote` |
| `new_interview` | object | the `Interview` row spec to insert; `null` on skip |
| `questions_to_copy` | array | `[{question, answer|null}, ...]` row specs; `[]` on skip |
| `provenance` | object | `{promoted_from: {...}}`; `null` on skip |
| `prospect_email` | string | best-effort extracted email; `null` if none / on skip |
| `questions_planned` | integer | `len(questions_to_copy)` |

`error`, `new_interview`, `provenance` and `prospect_email` are nullable in
practice (null on the skip paths). The connection-standard primitive set has
no first-class nullable type, so each maps to its populated JSON shape and
the nullability is documented here.

The envelope also carries `rationale` (string) and `self_metric`
(`confidence`, `decision_path`, `action`, `questions_planned`) — diagnostic,
not ports.

## Decision paths (`self_metric.decision_path`)

`empty_state`, `no_source_interview`, `no_target_tenant`, `same_tenant`,
`already_promoted`, `no_target_project`, `no_target_user`, `planned`,
`decision_error`.
