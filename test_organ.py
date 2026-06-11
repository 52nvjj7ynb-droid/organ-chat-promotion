"""Tests for the chat-promotion organ (base behaviour)."""
import json
import os
import subprocess
import sys

import organ

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_sample(name):
    with open(os.path.join(HERE, "samples", name)) as f:
        return json.load(f)


HAPPY = _load_sample("promote_happy_path.json")


def _assert_envelope(result):
    assert set(result) == {"output", "rationale", "self_metric"}
    out = result["output"]
    assert set(out) == {
        "action", "error", "new_interview", "questions_to_copy",
        "provenance", "prospect_email", "questions_planned",
    }
    assert out["action"] in ("promote", "skip")
    assert isinstance(out["questions_to_copy"], list)
    assert out["questions_planned"] == len(out["questions_to_copy"])
    assert isinstance(result["rationale"], str) and result["rationale"]
    sm = result["self_metric"]
    assert 0.0 <= sm["confidence"] <= 1.0
    assert sm["action"] == out["action"]


def test_envelope_on_every_path():
    states = [
        None, {},
        {"source_interview": {}},
        {"source_interview": {"tenant_id": 1}},
        {"source_interview": {"tenant_id": 1}, "target_tenant_id": 1},
        HAPPY["state"],
    ]
    for state in states:
        _assert_envelope(organ.decide(state))


def test_promote_emits_full_plan():
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    out = r["output"]
    assert out["action"] == "promote"
    assert out["error"] is None
    assert r["self_metric"]["decision_path"] == "planned"
    ni = out["new_interview"]
    assert ni["tenant_id"] == 12
    assert ni["user_id"] == 305
    assert ni["project_id"] == 88
    assert ni["interview_type"] == "user"
    assert ni["status"] == "completed"
    assert ni["metadata_json"] == out["provenance"]


def test_promote_copies_and_resequences_questions():
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    out = r["output"]
    assert out["questions_planned"] == 2
    assert [q["question"]["sequence"] for q in out["questions_to_copy"]] == [1, 2]
    assert out["questions_to_copy"][1]["answer"]["choice_values"] == ["4"]


def test_provenance_and_clock_injection():
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    prom = r["output"]["provenance"]["promoted_from"]
    assert prom["interview_id"] == 901
    assert prom["source_interview_type"] == "chat_sales"
    assert prom["promoted_at"] == "2026-06-11T09:00:00Z"
    r2 = organ.decide(HAPPY["state"])
    assert r2["output"]["provenance"]["promoted_from"]["promoted_at"] is None


def test_email_scraped_from_answer_text():
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    assert r["output"]["prospect_email"] == "ops@gliderol.com"


def test_real_user_email_preferred():
    state = {
        "source_interview": {"id": 1, "tenant_id": 6, "status": "completed",
                             "user_email": "real@acme.com", "questions": []},
        "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305,
        "existing_promotion_interview_id": None,
    }
    assert organ.decide(state)["output"]["prospect_email"] == "real@acme.com"


def test_skip_same_tenant():
    r = organ.decide(_load_sample("skip_same_tenant.json")["state"])
    assert r["output"]["action"] == "skip"
    assert r["self_metric"]["decision_path"] == "same_tenant"
    assert r["output"]["new_interview"] is None


def test_skip_already_promoted():
    r = organ.decide(_load_sample("skip_already_promoted.json")["state"])
    assert r["self_metric"]["decision_path"] == "already_promoted"
    assert "1234" in r["output"]["error"]


def test_skip_no_source_target_project_user():
    assert organ.decide({"target_tenant_id": 12})["self_metric"]["decision_path"] == "no_source_interview"
    assert organ.decide({"source_interview": {"id": 1, "tenant_id": 6}})["self_metric"]["decision_path"] == "no_target_tenant"
    no_proj = {"source_interview": {"id": 1, "tenant_id": 6}, "target_tenant_id": 12,
               "target_project_id": None, "target_user_id": 305, "existing_promotion_interview_id": None}
    assert organ.decide(no_proj)["self_metric"]["decision_path"] == "no_target_project"
    no_user = {"source_interview": {"id": 1, "tenant_id": 6}, "target_tenant_id": 12,
               "target_project_id": 88, "target_user_id": None, "existing_promotion_interview_id": None}
    assert organ.decide(no_user)["self_metric"]["decision_path"] == "no_target_user"


def test_empty_state_fail_safe():
    r = organ.decide({})
    assert r["output"]["action"] == "skip"
    assert r["self_metric"]["decision_path"] == "empty_state"


def test_malformed_questions_skipped_not_crashed():
    state = {
        "source_interview": {"id": 1, "tenant_id": 6, "status": "completed",
                             "questions": ["x", 42, {"sequence": 1, "qtype": "open_text", "answer": None}]},
        "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305,
        "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["output"]["action"] == "promote"
    assert r["output"]["questions_planned"] == 1


def test_deterministic():
    assert organ.decide(HAPPY["state"], HAPPY["context"]) == organ.decide(HAPPY["state"], HAPPY["context"])


def test_main_via_stdin():
    proc = subprocess.run([sys.executable, os.path.join(HERE, "organ.py")],
                          input=json.dumps(HAPPY), capture_output=True, text=True)
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["output"]["action"] == "promote"


def test_main_invalid_input_nonzero():
    proc = subprocess.run([sys.executable, os.path.join(HERE, "organ.py")],
                          input="not json", capture_output=True, text=True)
    assert proc.returncode == 1


def test_samples_run_clean():
    sample_dir = os.path.join(HERE, "samples")
    for s in os.listdir(sample_dir):
        if s.endswith(".json"):
            with open(os.path.join(sample_dir, s)) as f:
                payload = json.load(f)
            _assert_envelope(organ.decide(payload["state"], payload.get("context")))
