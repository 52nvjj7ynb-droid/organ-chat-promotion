# organ-chat-promotion

Pure decision organ for promoting a `chat_sales` prospect interview from the
DataFlow Advisory marketing tenant onto the prospect's own client tenant.

Extracted from discovery-engine `app/services/chat_promotion.py`. The organ
is the **pure core**: it validates the promotion and emits the row copy plan.
All DB loads, row inserts, the commit, and fact extraction stay in the spine
(the original service). See [`CONTRACT.md`](CONTRACT.md) for the full ports.

## Run it

```bash
# from a file
ORGAN_INPUT=samples/promote_happy_path.json python3 organ.py

# from stdin
echo '{"state": {"source_interview": {"id": 1, "tenant_id": 6, "questions": []}, "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305, "existing_promotion_interview_id": null}}' | python3 organ.py
```

## Conformance

```bash
python3 check_ports.py     # ports.json ⟷ decide() reads/writes + vocabulary
python -m pytest -v        # behaviour + ports negative tests
```

CI (`.github/workflows/conformance.yml`) shadow-runs the organ on every
sample, runs `check_ports.py`, and runs the test suite on every push / PR.

## Connection standard

`ports.json` declares the typed inputs/outputs per the orchestrator
connection standard (`CONNECTORS.md`). Types map to the vocabulary in
`types.json` — vendored here because
`Data-Flow-Advisory/orchestrator@feat/drift-gate/types.json` was unreachable
(404) at build time. Reconcile against the canonical vocabulary when it is
available.
