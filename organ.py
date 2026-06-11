#!/usr/bin/env python3
"""
Chat-Promotion Organ — extracted decision logic from discovery-engine.

A pure decider for promoting a ``chat_sales`` prospect interview from the
DataFlow Advisory marketing tenant onto the prospect's *own* client tenant.
Given the already-loaded source-interview facts plus the spine-resolved
target tenant / project / user, it decides whether promotion is allowed and
emits the full **copy plan**: the new Interview row spec, one
question+answer spec per source Q/A, the provenance bag, and the
best-effort prospect email.

This is the pure core of discovery-engine's
``app/services/chat_promotion.py`` (``promote_chat_to_tenant`` +
``_extract_prospect_email``). The impure parts stay the spine's job:

  * loading the source ``Interview`` (+ its Questions/Answers/User) and the
    target ``Tenant`` from the DB — the organ is *handed* the source as a
    plain dict in ``state.source_interview``, it never queries,
  * resolving the target ``default`` project id and the first admin user id
    (``_resolve_default_project_id`` / ``_resolve_first_admin_user_id``,
    both DB reads) — passed in as ``state.target_project_id`` /
    ``state.target_user_id``; ``null`` means "spine could not resolve",
    which the organ turns into a faithful skip+error,
  * the idempotency lookup (``_find_existing_promotion``, a DB scan) — the
    spine passes its result as ``state.existing_promotion_interview_id``
    (``null`` when no prior promotion exists),
  * inserting the new Interview + Question + Answer rows and committing,
    then running ``fact_extractor.extract_and_persist`` — the organ only
    *plans* the rows in ``output.new_interview`` /
    ``output.questions_to_copy``; the spine applies them,
  * stamping the wall-clock ``promoted_at`` — injected via
    ``context.promoted_at`` (clock injection, keeping decide() pure); when
    absent the spine fills it after the fact.

Contract (see CONTRACT.md):
  INPUT state: {
    "source_interview": {                # the loaded chat_sales interview
      "id": int, "tenant_id": int, "project_id": int|null,
      "interview_type": str, "status": str,
      "job_role": str|null, "business_function": str|null,
      "opening_idea": str|null, "closing_idea": str|null,
      "summary": str|null,
      "started_at": str|null, "completed_at": str|null,
      "user_email": str|null,            # source_iv.user.email
      "questions": [                      # ordered Q/A pairs to copy
        {"sequence": int, "text": str, "theme": str|null, "meta": ...,
         "qtype": str, "options": ..., "allow_other": bool,
         "answer": {"text": str|null, "choice_values": [...]|null,
                    "skipped": bool} | null},
        ...
      ]
    },
    "target_tenant_id": int,             # the prospect's own tenant
    "target_project_id": int|null,       # spine-resolved default project
    "target_user_id": int|null,          # spine-resolved attribution user
    "existing_promotion_interview_id": int|null  # idempotency lookup result
  }

  INPUT context (all optional): {
    "promoted_at": "2026-06-11T09:00:00Z"   # wall-clock for provenance
  }

  OUTPUT: {
    "output": {
      "action": "promote" | "skip",
      "error": str | null,               # the skip reason (null on promote)
      "new_interview": {...row spec...} | null,
      "questions_to_copy": [ {"question": {...}, "answer": {...}|null}, ...],
      "provenance": {"promoted_from": {...}} | null,
      "prospect_email": str | null,
      "questions_planned": int           # len(questions_to_copy)
    },
    "rationale": str,
    "self_metric": { "confidence": float, "decision_path": str,
                     "action": str, "questions_planned": int }
  }

The organ is pure: all inputs via JSON, no DB/network/clock calls,
deterministic, stdlib-only, fail-safe to ``skip`` (never a confident
"promote" on malformed / empty ``state``).
"""
from __future__ import annotations

import json
import os
import re
import sys

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")


def _extract_prospect_email(source: dict):
    """Best-effort prospect-email extraction from a chat_sales interview.

    Faithful port of ``chat_promotion.py::_extract_prospect_email`` over the
    handed-in dict shape. Looks in three places, in order:
      1. ``source_interview.user_email`` — if it's a real (non-``.internal``)
         address,
      2. any ``name_capture``-qtype answer's ``choice_values``,
      3. free text in any answer matching a basic email regex.
    Returns None if nothing plausible is found.
    """
    user_email = source.get("user_email")
    if isinstance(user_email, str) and user_email and not user_email.endswith(".internal"):
        return user_email

    for q in source.get("questions") or []:
        if not isinstance(q, dict):
            continue
        ans = q.get("answer")
        if not isinstance(ans, dict):
            continue
        if q.get("qtype") == "name_capture" and ans.get("choice_values"):
            for v in ans["choice_values"]:
                if isinstance(v, str):
                    m = _EMAIL_RE.search(v)
                    if m:
                        return m.group(0)
        text = ans.get("text")
        if isinstance(text, str) and text:
            m = _EMAIL_RE.search(text)
            if m:
                return m.group(0)
    return None


def _result(
    action,
    *,
    error=None,
    new_interview=None,
    questions_to_copy=None,
    provenance=None,
    prospect_email=None,
    confidence,
    decision_path,
    rationale,
):
    """Build the standard envelope. ``output`` always carries EXACTLY the
    seven declared output ports so the ports-conformance writes-exactly
    check holds on every path (including every skip / error path)."""
    questions_to_copy = questions_to_copy or []
    return {
        "output": {
            "action": action,
            "error": error,
            "new_interview": new_interview,
            "questions_to_copy": questions_to_copy,
            "provenance": provenance,
            "prospect_email": prospect_email,
            "questions_planned": len(questions_to_copy),
        },
        "rationale": rationale,
        "self_metric": {
            "confidence": confidence,
            "decision_path": decision_path,
            "action": action,
            "questions_planned": len(questions_to_copy),
        },
    }


def _skip(error, *, decision_path, confidence=1.0):
    """A skip verdict: no rows planned, the reason carried in ``error``."""
    return _result(
        "skip",
        error=error,
        confidence=confidence,
        decision_path=decision_path,
        rationale=error,
    )


def decide(state: dict, context: dict | None = None) -> dict:
    """Decide whether a loaded chat_sales interview may be promoted onto a
    client tenant and, if so, emit the full copy plan. Pure, deterministic,
    fail-safe to ``skip``.

    Validation order mirrors ``promote_chat_to_tenant`` exactly:
    source present -> target tenant present -> not same tenant -> not already
    promoted -> target project resolved -> target user resolved -> promote.
    """
    context = context or {}
    try:
        if not isinstance(state, dict) or not state:
            return _skip(
                "no state supplied — nothing to promote",
                decision_path="empty_state",
                confidence=0.3,
            )

        source = state.get("source_interview")
        if not isinstance(source, dict) or not source:
            return _skip(
                "source interview not found",
                decision_path="no_source_interview",
            )

        target_tenant_id = state.get("target_tenant_id")
        if target_tenant_id is None:
            return _skip(
                "target tenant not found",
                decision_path="no_target_tenant",
            )

        if source.get("tenant_id") == target_tenant_id:
            return _skip(
                "source and target tenant are the same",
                decision_path="same_tenant",
            )

        existing_id = state.get("existing_promotion_interview_id")
        if existing_id is not None:
            return _skip(
                f"already promoted (existing interview {existing_id})",
                decision_path="already_promoted",
            )

        target_project_id = state.get("target_project_id")
        if target_project_id is None:
            return _skip(
                f"target tenant {target_tenant_id} has no project (and no "
                "'default' slug project to fall back to)",
                decision_path="no_target_project",
            )

        target_user_id = state.get("target_user_id")
        if target_user_id is None:
            return _skip(
                f"target tenant {target_tenant_id} has no members; cannot "
                "attribute the promoted interview",
                decision_path="no_target_user",
            )

        # ---- Plan the promotion ---------------------------------------
        prospect_email = _extract_prospect_email(source)

        provenance = {
            "promoted_from": {
                "interview_id": source.get("id"),
                "source_tenant_id": source.get("tenant_id"),
                "source_project_id": source.get("project_id"),
                "source_interview_type": source.get("interview_type"),
                "prospect_email": prospect_email,
                # Wall-clock injected via context; spine stamps if absent.
                "promoted_at": context.get("promoted_at"),
            }
        }

        new_interview = {
            "tenant_id": target_tenant_id,
            "user_id": target_user_id,
            "project_id": target_project_id,
            "job_role": source.get("job_role") or "Prospect chat",
            "business_function": source.get("business_function") or "discovery",
            "status": "completed" if source.get("status") == "completed" else "in_progress",
            "interview_type": "user",
            "opening_idea": source.get("opening_idea"),
            "closing_idea": source.get("closing_idea"),
            "summary": source.get("summary"),
            # started_at None -> spine fills utcnow_naive() at insert time.
            "started_at": source.get("started_at"),
            "completed_at": source.get("completed_at"),
            "metadata_json": provenance,
        }

        # Copy questions + answers in original order, re-numbering sequence
        # 1..N to keep the target interview's numbering gap-free.
        source_questions = sorted(
            [q for q in (source.get("questions") or []) if isinstance(q, dict)],
            key=lambda q: q.get("sequence") or 0,
        )
        questions_to_copy = []
        for idx, src_q in enumerate(source_questions, start=1):
            q_spec = {
                "sequence": idx,
                "text": src_q.get("text"),
                "theme": src_q.get("theme"),
                "meta": src_q.get("meta"),
                "qtype": src_q.get("qtype") or "open_text",
                "options": src_q.get("options"),
                "allow_other": bool(src_q.get("allow_other")),
            }
            src_a = src_q.get("answer")
            a_spec = None
            if isinstance(src_a, dict):
                a_spec = {
                    "text": src_a.get("text") or "",
                    "choice_values": src_a.get("choice_values"),
                    "skipped": bool(src_a.get("skipped")),
                }
            questions_to_copy.append({"question": q_spec, "answer": a_spec})

        return _result(
            "promote",
            error=None,
            new_interview=new_interview,
            questions_to_copy=questions_to_copy,
            provenance=provenance,
            prospect_email=prospect_email,
            confidence=1.0,
            decision_path="planned",
            rationale=(
                f"Promote source interview {source.get('id')} (tenant "
                f"{source.get('tenant_id')}) onto tenant {target_tenant_id}, "
                f"project {target_project_id}, attributed to user "
                f"{target_user_id}: {len(questions_to_copy)} question(s) to copy."
            ),
        )
    except Exception as e:  # noqa: BLE001 — fail-safe to the conservative verdict
        return _skip(
            f"organ error ({e}) — failing safe to skip (no promotion)",
            decision_path="decision_error",
            confidence=0.0,
        )


def main() -> int:
    path = os.environ.get("ORGAN_INPUT")
    raw = open(path).read() if path else sys.stdin.read()
    try:
        payload = json.loads(raw)
        state = payload["state"]
    except Exception as e:
        print(json.dumps({"error": f"invalid input: {e}"}), file=sys.stderr)
        return 1
    print(json.dumps(decide(state, payload.get("context")), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
