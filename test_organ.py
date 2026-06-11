"""Tests for the chat-promotion organ + its ports-conformance check."""
import json
import os
import subprocess
import sys

import pytest

import organ

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_sample(name):
    with open(os.path.join(HERE, "samples", name)) as f:
        return json.load(f)


HAPPY = _load_sample("promote_happy_path.json")


# --- envelope shape ---------------------------------------------------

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
        None,
        {},
        {"source_interview": {}},
        {"source_interview": {"tenant_id": 1}},  # no target tenant
        {"source_interview": {"tenant_id": 1}, "target_tenant_id": 1},  # same tenant
        HAPPY["state"],
    ]
    for state in states:
        _assert_envelope(organ.decide(state))


# --- promote happy path ----------------------------------------------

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
    # chat_sales source -> 'user' interview_type on the target tenant.
    assert ni["interview_type"] == "user"
    assert ni["status"] == "completed"  # source completed -> completed
    assert ni["job_role"] == "Operations Manager"
    assert ni["metadata_json"] == out["provenance"]


def test_promote_copies_and_resequences_questions():
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    out = r["output"]
    assert out["questions_planned"] == 2
    seqs = [q["question"]["sequence"] for q in out["questions_to_copy"]]
    assert seqs == [1, 2]
    # scale_1_5 answer carries choice_values through.
    q2 = out["questions_to_copy"][1]
    assert q2["question"]["qtype"] == "scale_1_5"
    assert q2["answer"]["choice_values"] == ["4"]


def test_provenance_stamps_source_and_injected_clock():
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    prom = r["output"]["provenance"]["promoted_from"]
    assert prom["interview_id"] == 901
    assert prom["source_tenant_id"] == 6
    assert prom["source_interview_type"] == "chat_sales"
    assert prom["promoted_at"] == "2026-06-11T09:00:00Z"


def test_promoted_at_null_when_no_context():
    state = json.loads(json.dumps(HAPPY["state"]))
    r = organ.decide(state)  # no context
    assert r["output"]["provenance"]["promoted_from"]["promoted_at"] is None


# --- prospect-email extraction ---------------------------------------

def test_email_scraped_from_answer_text_when_user_is_synthetic():
    # user_email is the synthetic survey@...internal -> fall through to text.
    r = organ.decide(HAPPY["state"], HAPPY["context"])
    assert r["output"]["prospect_email"] == "ops@gliderol.com"


def test_real_user_email_preferred():
    state = {
        "source_interview": {
            "id": 1, "tenant_id": 6, "status": "completed",
            "user_email": "real@acme.com", "questions": [],
        },
        "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305,
        "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["output"]["prospect_email"] == "real@acme.com"


def test_email_from_name_capture_choice_values():
    state = {
        "source_interview": {
            "id": 1, "tenant_id": 6, "status": "in_progress",
            "user_email": "survey@x.internal",
            "questions": [
                {"sequence": 1, "qtype": "name_capture",
                 "answer": {"text": "", "choice_values": ["Jane Doe", "jane@x.com"], "skipped": False}},
            ],
        },
        "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305,
        "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["output"]["prospect_email"] == "jane@x.com"


def test_no_email_returns_null():
    state = {
        "source_interview": {
            "id": 1, "tenant_id": 6, "status": "completed",
            "user_email": "survey@x.internal",
            "questions": [{"sequence": 1, "qtype": "open_text",
                           "answer": {"text": "no email here", "choice_values": None, "skipped": False}}],
        },
        "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305,
        "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["output"]["action"] == "promote"
    assert r["output"]["prospect_email"] is None


# --- skip paths (validation order mirrors the source service) ---------

def test_skip_no_source_interview():
    r = organ.decide({"target_tenant_id": 12})
    assert r["output"]["action"] == "skip"
    assert r["self_metric"]["decision_path"] == "no_source_interview"
    assert "not found" in r["output"]["error"]


def test_skip_no_target_tenant():
    r = organ.decide({"source_interview": {"id": 1, "tenant_id": 6}})
    assert r["self_metric"]["decision_path"] == "no_target_tenant"


def test_skip_same_tenant():
    r = organ.decide(_load_sample("skip_same_tenant.json")["state"])
    assert r["output"]["action"] == "skip"
    assert r["self_metric"]["decision_path"] == "same_tenant"
    assert r["output"]["new_interview"] is None
    assert r["output"]["questions_to_copy"] == []


def test_skip_already_promoted():
    r = organ.decide(_load_sample("skip_already_promoted.json")["state"])
    assert r["output"]["action"] == "skip"
    assert r["self_metric"]["decision_path"] == "already_promoted"
    assert "1234" in r["output"]["error"]


def test_skip_no_target_project():
    state = {
        "source_interview": {"id": 1, "tenant_id": 6},
        "target_tenant_id": 12, "target_project_id": None,
        "target_user_id": 305, "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["self_metric"]["decision_path"] == "no_target_project"


def test_skip_no_target_user():
    state = {
        "source_interview": {"id": 1, "tenant_id": 6},
        "target_tenant_id": 12, "target_project_id": 88,
        "target_user_id": None, "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["self_metric"]["decision_path"] == "no_target_user"


def test_empty_state_fail_safe():
    r = organ.decide({})
    assert r["output"]["action"] == "skip"
    assert r["self_metric"]["decision_path"] == "empty_state"


def test_malformed_questions_skipped_not_crashed():
    state = {
        "source_interview": {
            "id": 1, "tenant_id": 6, "status": "completed",
            "questions": ["not a dict", 42, {"sequence": 1, "qtype": "open_text", "answer": None}],
        },
        "target_tenant_id": 12, "target_project_id": 88, "target_user_id": 305,
        "existing_promotion_interview_id": None,
    }
    r = organ.decide(state)
    assert r["output"]["action"] == "promote"
    assert r["output"]["questions_planned"] == 1
    assert r["output"]["questions_to_copy"][0]["answer"] is None


def test_deterministic():
    assert organ.decide(HAPPY["state"], HAPPY["context"]) == organ.decide(
        HAPPY["state"], HAPPY["context"]
    )


# --- stdin / ORGAN_INPUT entrypoint -----------------------------------

def test_main_via_stdin():
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "organ.py")],
        input=json.dumps(HAPPY), capture_output=True, text=True,
    )
    assert proc.returncode == 0
    out = json.loads(proc.stdout)
    assert out["output"]["action"] == "promote"


def test_main_invalid_input_nonzero():
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "organ.py")],
        input="not json", capture_output=True, text=True,
    )
    assert proc.returncode == 1


# --- samples conform --------------------------------------------------

def test_samples_run_clean():
    sample_dir = os.path.join(HERE, "samples")
    for s in os.listdir(sample_dir):
        if not s.endswith(".json"):
            continue
        with open(os.path.join(sample_dir, s)) as f:
            payload = json.load(f)
        _assert_envelope(organ.decide(payload["state"], payload.get("context")))


# --- ports.json conformance ------------------------------------------

def test_check_ports_passes():
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "check_ports.py")],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr


def test_ports_types_in_vocabulary():
    with open(os.path.join(HERE, "ports.json")) as f:
        ports = json.load(f)
    with open(os.path.join(HERE, "types.json")) as f:
        vocab = json.load(f)["types"]
    for p in ports["inputs"] + ports["outputs"]:
        assert p["type"] in vocab


# --- negative tests: the ports check must actually catch drift --------

def _scaffold(tmp_path):
    import shutil
    shutil.copy(os.path.join(HERE, "organ.py"), tmp_path / "organ.py")
    shutil.copy(os.path.join(HERE, "types.json"), tmp_path / "types.json")
    (tmp_path / "samples").mkdir()
    shutil.copy(
        os.path.join(HERE, "samples", "promote_happy_path.json"),
        tmp_path / "samples" / "promote_happy_path.json",
    )


def _run_check_ports(tmp_path):
    import shutil
    shutil.copy(os.path.join(HERE, "check_ports.py"), tmp_path / "check_ports.py")
    return subprocess.run(
        [sys.executable, str(tmp_path / "check_ports.py")],
        capture_output=True, text=True, cwd=str(tmp_path),
    )


_GOOD_OUTPUTS = [
    {"name": "action", "type": "string"},
    {"name": "error", "type": "string"},
    {"name": "new_interview", "type": "object"},
    {"name": "questions_to_copy", "type": "array"},
    {"name": "provenance", "type": "object"},
    {"name": "prospect_email", "type": "string"},
    {"name": "questions_planned", "type": "integer"},
]


def test_check_ports_rejects_undeclared_input(tmp_path):
    _scaffold(tmp_path)
    bad = {
        "inputs": [{"name": "wrong_key", "type": "object", "required": True}],
        "outputs": _GOOD_OUTPUTS,
    }
    (tmp_path / "ports.json").write_text(json.dumps(bad))
    assert _run_check_ports(tmp_path).returncode == 1


def test_check_ports_rejects_missing_output(tmp_path):
    _scaffold(tmp_path)
    bad = {
        "inputs": [
            {"name": "source_interview", "type": "object", "required": True},
            {"name": "target_tenant_id", "type": "integer", "required": True},
            {"name": "target_project_id", "type": "integer", "required": False},
            {"name": "target_user_id", "type": "integer", "required": False},
            {"name": "existing_promotion_interview_id", "type": "integer", "required": False},
        ],
        "outputs": [{"name": "action", "type": "string"}],
    }
    (tmp_path / "ports.json").write_text(json.dumps(bad))
    assert _run_check_ports(tmp_path).returncode == 1


def test_check_ports_rejects_unknown_type(tmp_path):
    _scaffold(tmp_path)
    bad = {
        "inputs": [
            {"name": "source_interview", "type": "interview_blob", "required": True},
            {"name": "target_tenant_id", "type": "integer", "required": True},
            {"name": "target_project_id", "type": "integer", "required": False},
            {"name": "target_user_id", "type": "integer", "required": False},
            {"name": "existing_promotion_interview_id", "type": "integer", "required": False},
        ],
        "outputs": _GOOD_OUTPUTS,
    }
    (tmp_path / "ports.json").write_text(json.dumps(bad))
    assert _run_check_ports(tmp_path).returncode == 1


def test_check_ports_rejects_missing_required_flag(tmp_path):
    _scaffold(tmp_path)
    bad = {
        "inputs": [
            {"name": "source_interview", "type": "object"},  # no 'required'
            {"name": "target_tenant_id", "type": "integer", "required": True},
            {"name": "target_project_id", "type": "integer", "required": False},
            {"name": "target_user_id", "type": "integer", "required": False},
            {"name": "existing_promotion_interview_id", "type": "integer", "required": False},
        ],
        "outputs": _GOOD_OUTPUTS,
    }
    (tmp_path / "ports.json").write_text(json.dumps(bad))
    assert _run_check_ports(tmp_path).returncode == 1
