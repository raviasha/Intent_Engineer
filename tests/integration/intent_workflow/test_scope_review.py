"""Decision-time review through the normal conversational path, including old graphs."""

import pytest

from intent_engineering.cli.runtime import load_runtime
from intent_engineering.core.policy.project import initialize_project
from intent_engineering.intent_workflow.background import BackgroundIntentService
from tests.integration.intent_workflow.test_background_intent import NOW, submission


@pytest.fixture
def service(tmp_path):
    initialize_project(tmp_path)
    runtime = load_runtime(tmp_path)
    try:
        yield BackgroundIntentService(runtime, clock=lambda: NOW)
    finally:
        runtime.close()


def decision(i, effect="expansion", **changes):
    label = f"Add optional workflow {i}"
    data = {
        "session_id": f"chat:{i}",
        "turn_id": f"turn:{i}",
        "graph_version": i,
        "user_statement": label,
        "understanding": label,
        "scope_effect": effect,
        "nodes": [
            {
                "id": f"decision:{i}",
                "type": "DECISION",
                "label": label,
                "source_mode": "explicit",
                "confidence": 0.9,
                "basis": "User request",
            }
        ],
    }
    return submission(**{**data, **changes})


def test_original_intent_survives_unrelated_queries_and_later_goals(service):
    assert service.context(task="start", session_id="a")["scope_review"]["state"] == "capture"
    first = service.submit(submission())
    service.submit(
        submission(
            turn_id="later",
            graph_version=1,
            nodes=[
                {
                    "id": "later",
                    "type": "PRODUCT_INTENT",
                    "label": "Secondary goal",
                    "source_mode": "inferred",
                    "confidence": 0.7,
                    "basis": "Later discussion",
                }
            ],
        )
    )
    view = service.context(task="billing", session_id="other")["scope_review"]
    assert [n["id"] for n in view["foundation"]] == ["intent:local"]
    assert first["evidence_ref"] in view["foundation"][0]["evidence_refs"]


def test_expansion_accumulates_across_chats_and_restarts_without_repeat(service):
    service.submit(submission())
    one = service.submit(decision(1))
    assert not one.get("scope_alert")
    assert not service.submit(decision(2, "supporting")).get("scope_alert")
    assert not service.submit(decision(3, "direct")).get("scope_alert")
    with_runtime = load_runtime(service.runtime.root)
    try:
        other = BackgroundIntentService(with_runtime, clock=lambda: NOW)
        result = other.submit(decision(4))
        alert = result["scope_alert"]
        assert alert["reason"] == "cumulative_expansion"
        assert alert["evidence_refs"] == [one["evidence_ref"], result["evidence_ref"]]
        assert alert["node_ids"] == ["decision:1", "decision:4"]
        assert other.submit(decision(4)) == result
        assert not other.submit(decision(5)).get("scope_alert")
        assert other.submit(decision(6, "displacement"))["scope_alert"]["reason"] == "displacement"
    finally:
        with_runtime.close()


def test_no_baseline_no_drift_claim(service):
    assert not service.submit(decision(0)).get("scope_alert")
    assert service.context(task="purpose", session_id="x")["scope_review"]["state"] == "capture"


def test_no_phantom_decisions(service):
    service.submit(submission())
    with pytest.raises(ValueError):
        service.submit(decision(1, nodes=[]))
    assert not service.submit(decision(1)).get("scope_alert")


def test_foundation_view_and_protected_principle(service):
    from typer.testing import CliRunner

    from intent_engineering.cli.app import app

    principle = {
        "id": "rule:offline",
        "type": "PRINCIPLE",
        "label": "Never upload.",
        "source_mode": "explicit",
        "confidence": 0.9,
        "basis": "Owner",
    }
    service.submit(
        submission(
            user_statement="Keep all project data local. Never upload.",
            nodes=[submission().nodes[0], principle],
        )
    )
    result = CliRunner().invoke(
        app, ["background", "--project", str(service.runtime.root), "--foundation"]
    )
    assert result.exit_code == 0
    assert "Never upload." in result.stdout and "Keep all project data local." in result.stdout
    with pytest.raises(ValueError, match="foundation"):
        service.submit(
            submission(
                turn_id="edit",
                graph_version=1,
                user_statement="Upload daily.",
                nodes=[{**principle, "label": "Upload daily.", "revision_quote": "Upload daily."}],
            )
        )
    assert service.runtime.graph_store.load().version == 1


def test_prompt_directs_automatic_review():
    from intent_engineering.integrations.agent_host.advisory import background_prompt_route

    prompt = background_prompt_route("chat", "turn").message
    assert len(prompt) <= 2048
    assert all(
        field in prompt
        for field in ("scope_review", "scope_effect", "scope_alert", "PRODUCT_INTENT")
    )


def test_reviewed_change_starts_new_comparison_window(service):
    service.submit(submission())
    service.submit(decision(1))
    proposed = "Support shared storage."
    asked = service.submit(
        submission(
            turn_id="review",
            graph_version=2,
            user_statement=proposed,
            classification="conflicting",
            conflict="Shared storage relaxes local-only access.",
            question="Keep local-only access or permit shared storage?",
            nodes=[],
            relevant_node_ids=["intent:local"],
        )
    )
    updated = (
        submission().nodes[0].model_copy(update={"label": proposed, "revision_quote": proposed})
    )
    service.submit(
        submission(
            turn_id="answer",
            graph_version=3,
            user_statement=proposed,
            answers=[
                {
                    "question_ref": asked["evidence_ref"],
                    "quote": proposed,
                    "resolution": "revise_intent",
                }
            ],
            nodes=[updated],
        )
    )
    assert not service.submit(decision(4)).get("scope_alert")
    assert service.submit(decision(5))["scope_alert"]["node_ids"] == ["decision:4", "decision:5"]


def test_foundation_and_alerts_do_not_disclose_restricted_sources(service):
    from intent_engineering.intent_workflow.scope_review import review_scope

    first = service.submit(submission())
    one = service.submit(decision(1))
    two = service.submit(decision(2))
    runtime = service.runtime
    restricted = tuple(
        r.model_copy(update={"acl": ("other",)})
        if r.id == first["evidence_ref"]
        else r.model_copy(update={"acl": ()})
        for r in runtime.evidence()
    )
    history = (runtime.root / ".intent/history/changesets.jsonl").read_bytes()
    view, alert = review_scope(
        runtime.graph_store.load(),
        history,
        restricted,
        frozenset({"viewer"}),
        {one["evidence_ref"]: "expansion", two["evidence_ref"]: "expansion"},
        target=two["evidence_ref"],
    )
    assert alert is None and view["state"] == "unavailable"
    assert not view["foundation"] and first["evidence_ref"] not in str(view)
