# organ-chat-promotion

Pure decision organ for promoting a `chat_sales` prospect interview from the
DataFlow Advisory marketing tenant onto the prospect's own client tenant.

Extracted from discovery-engine `app/services/chat_promotion.py`. The organ
is the **pure core**: given the already-loaded source-interview facts and the
spine-resolved target tenant / project / user, it validates the promotion and
emits the row copy plan (new `Interview` spec + `{question, answer}` specs +
provenance + best-effort prospect email). All DB loads, row inserts, the
commit, and fact extraction stay in the spine (the original service).

`decide(state, context)` is deterministic, stdlib-only, makes no
DB/network/clock calls, and fails safe to `action="skip"`.

## Run it

```bash
ORGAN_INPUT=samples/promote_happy_path.json python3 organ.py
python -m pytest -v
```

CI (`.github/workflows/conformance.yml`) shadow-runs the organ on every
sample and runs the test suite on every push / PR.
