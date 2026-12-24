"""Project-wide scope signals derived from existing, access-checked graph history."""

from typing import Any

from intent_engineering.core.models import ChangeSet, EvidenceRecord, Graph, Node, NodeType
from intent_engineering.core.policy.access import evidence_allowed


def foundation_nodes(graph: Graph, changes: list[ChangeSet]) -> tuple[list[Node], int]:
    """Pin the first purpose batch plus enduring principles, even after revisions."""
    added = {n.id for change in changes for n in change.nodes_added}
    imported = [n for n in graph.nodes if n.id not in added]
    batches = [tuple(imported), *(c.nodes_added for c in changes)]
    for index, batch in enumerate(batches):
        goals = [n for n in batch if n.type == NodeType.PRODUCT_INTENT]
        if goals:
            if index == 0:
                first = min(n.created_at for n in goals)
                goals = [n for n in goals if n.created_at == first]
            bounds = [n for n in batch if n.type in {NodeType.CONSTRAINT, NodeType.DESIRED_OUTCOME}]
            break
    else:
        index = len(changes)
        goals, bounds = [], []
    principles = [n for group in batches for n in group if n.type == NodeType.PRINCIPLE]
    return [*goals, *principles, *bounds], index


def read_changes(history: bytes) -> list[ChangeSet]:
    return [ChangeSet.model_validate_json(line) for line in history.splitlines() if line.strip()]


def review_scope(
    graph: Graph,
    history: bytes,
    evidence: tuple[EvidenceRecord, ...],
    principals: frozenset[str],
    effects: dict[str, str],
    *,
    target: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Count each new decision batch once. Replaying a turn returns its original signal."""
    readable = {r.id for r in evidence if evidence_allowed(r, principals)}
    current = {n.id: n for n in graph.nodes}
    records = {r.id: r for r in evidence}
    changes = read_changes(history)
    roots, start = foundation_nodes(graph, changes)

    def visible(n: Node) -> bool:
        return (
            n.id in current
            and bool(n.evidence_refs)
            and readable.issuperset(n.evidence_refs)
            and readable.issuperset(current[n.id].evidence_refs)
        )

    def describe(n: Node) -> dict[str, Any]:
        latest = current[n.id]
        sources = [
            {
                "provider": r.connector_type.removeprefix("background:"),
                "locator": r.source_locator,
                "version": r.external_version,
            }
            for ref in latest.evidence_refs
            if (r := records[ref]).connector_type != "conversation"
        ]
        return {
            "id": n.id,
            "type": n.type,
            "label": n.label,
            "current_label": latest.label,
            "status": latest.status,
            "source_mode": n.source_mode,
            "current_source_mode": latest.source_mode,
            "sources": sources[:1] + sources[-1:] if len(sources) > 1 else sources,
            "evidence_refs": list(n.evidence_refs[:8]),
            "current_evidence_ref": latest.evidence_refs[-1] if latest.evidence_refs else None,
        }

    recent: list[dict[str, Any]] = []
    pending: list[tuple[str, str]] = []
    alert = None
    root_ids = {n.id for n in roots}
    for change in changes[start:]:
        # A reviewed direction change starts a new comparison window. Keep old
        # evidence and replay signals intact for turns before that revision.
        if any(update.node_id in root_ids for update in change.nodes_updated):
            pending.clear()
            recent.clear()
        if not change.evidence_refs:
            continue
        ref = change.evidence_refs[0]
        decisions = [
            n
            for n in change.nodes_added
            if n.type == NodeType.DECISION and visible(n) and current[n.id].status == "active"
        ]
        if not decisions:
            continue
        effect = effects.get(ref) if change.id.startswith("changeset:background:") else None
        recent.extend({**describe(n), "scope_effect": effect} for n in decisions)
        recent = recent[-6:]
        if effect not in {"expansion", "displacement"} or ref not in decisions[0].evidence_refs:
            continue
        pending.append((ref, decisions[0].id))
        if effect == "displacement" or len(pending) >= 2:
            if ref == target:
                alert = {
                    "reason": "displacement"
                    if effect == "displacement"
                    else "cumulative_expansion",
                    "evidence_refs": [r for r, _ in pending],
                    "node_ids": [i for _, i in pending],
                }
            pending.clear()
    foundation = [describe(n) for n in roots if visible(n)]
    state = "capture"
    if any(n.type == NodeType.PRODUCT_INTENT for n in roots):
        state = "ready" if len(foundation) == len(roots) else "unavailable"
    return {
        "state": state,
        "foundation": foundation,
        "recent_decisions": recent,
        "pending_expansion": [describe(current[i]) for _, i in pending] if state == "ready" else [],
    }, alert if state == "ready" else None
