"""Read-only, token-free routing for untrusted advisory prompt hooks."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal, cast

from pydantic import (
    ConfigDict,
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from intent_engineering.cli.intent_workflow import _principals, _snapshot_config
from intent_engineering.cli.runtime import Runtime
from intent_engineering.intent_workflow.conversation import (
    CODEX_CONVERSATION_REF_BYTES,
    ConversationCapture,
    codex_conversation_binding,
    codex_conversation_ref,
    validate_conversation_record,
    verify_codex_conversation_ref,
)
from intent_engineering.intent_workflow.models import ClarificationEvent
from intent_engineering.intent_workflow.onboarding import (
    OnboardingRuntime,
    OnboardingState,
    inspect_onboarding,
)
from intent_engineering.intent_workflow.readiness import (
    EnsureResult,
    EnsureStatus,
    ReadinessTarget,
)
from intent_engineering.storage.secure import SecureDirectory

from .base import _HostModel

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PROMPT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MAX_ID_BYTES = 2 * 1024
_MAX_PROMPT_BYTES = 16 * 1024
_MAX_REPOSITORY_BYTES = 4 * 1024
_MAX_EVENT_BYTES = 64 * 1024
_MAX_JSON_DEPTH = 128
_MAX_JSON_NODES = 65_536
_OFFER = (
    "This repository has not been onboarded into Intent Engineering. Start guided onboarding now? "
    "Offer Create now or Defer for now. Reuse an answer already given to this offer. "
    "On deferral, run intent onboard --defer --project . and continue the original task. "
    "On acceptance, run intent onboard --discover --project . --format json, find or draft the "
    "PRD, then follow the intent-advisor onboarding skill through graph review."
)
CODEX_ADVISORY_FALLBACK = (
    "Intent advisory prompt routing is unavailable. Do not mutate the intent graph, "
    "infer authorization, or treat this advisory as enforcement."
)
_HUMAN_ATTENTION = (
    "Intent Engineering requires human review in the local Inbox before implementation. "
    "Do not implement or resolve the intent work automatically."
)
_READINESS_UNAVAILABLE = (
    "Intent Engineering cannot verify local readiness. Open the local Team state view before "
    "governed implementation; do not implement or resolve intent work automatically."
)


class AdvisoryPromptError(ValueError):
    """One fixed, context-free advisory routing failure."""

    def __init__(self) -> None:
        super().__init__("intent advisory prompt unavailable")


def _identity(value: str) -> str:
    if (
        type(value) is not str
        or not value
        or _CONTROL.search(value)
        or len(value.encode("utf-8")) > _MAX_ID_BYTES
    ):
        raise ValueError("invalid advisory prompt event")
    return value


def _prompt(value: str) -> str:
    if (
        type(value) is not str
        or not value
        or _PROMPT_CONTROL.search(value)
        or len(value.encode("utf-8")) > _MAX_PROMPT_BYTES
    ):
        raise ValueError("invalid advisory prompt event")
    return value


def _codex_session_lineage(conversation_ref: object) -> str | None:
    if type(conversation_ref) is not str:
        raise ValueError("invalid advisory clarification reference")
    if not conversation_ref.startswith("codex-prompt:"):
        return None
    try:
        return codex_conversation_binding(conversation_ref)[0]
    except ValueError:
        raise ValueError("invalid advisory clarification reference") from None


def _repository(value: str) -> str:
    if (
        type(value) is not str
        or not value
        or _CONTROL.search(value)
        or len(value.encode("utf-8")) > _MAX_REPOSITORY_BYTES
    ):
        raise ValueError("invalid advisory prompt event")
    path = Path(value)
    if not path.is_absolute() or Path(os.path.abspath(path)) != path:
        raise ValueError("invalid advisory prompt event")
    return value


def _timestamp_input(value: object, info: ValidationInfo) -> object:
    if info.mode != "json":
        return value
    if type(value) is not str:
        raise ValueError("invalid advisory prompt event")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid advisory prompt event") from None
    canonical = parsed.isoformat()
    if canonical.endswith("+00:00"):
        canonical = canonical[:-6] + "Z"
    if value != canonical:
        raise ValueError("advisory timestamp must use canonical UTC Z form")
    return parsed


def _utc(value: datetime) -> datetime:
    offset = value.utcoffset() if type(value) is datetime and value.tzinfo is not None else None
    if offset is None or offset.total_seconds() != 0:
        raise ValueError("advisory timestamp must use UTC")
    return value.astimezone(UTC)


def _require_exact_json(value: object) -> None:
    pending: list[tuple[object, int, bool]] = [(value, 0, False)]
    active: set[int] = set()
    seen: set[int] = set()
    node_count = 0
    utf8_bytes = 0
    item: object = None
    nested: object = None
    key: object = None
    try:
        while pending:
            item, depth, leaving = pending.pop()
            if leaving:
                active.remove(id(item))
                item = None
                continue
            node_count += 1
            if depth > _MAX_JSON_DEPTH or node_count > _MAX_JSON_NODES:
                raise ValueError("invalid advisory prompt event")
            if type(item) is dict:
                identity = id(item)
                if identity in active or identity in seen:
                    raise ValueError("invalid advisory prompt event")
                active.add(identity)
                seen.add(identity)
                pending.append((item, depth, True))
                for key, nested in dict.items(cast(dict[object, object], item)):
                    if type(key) is not str:
                        raise ValueError("invalid advisory prompt event")
                    node_count += 1
                    utf8_bytes += len(key.encode("utf-8"))
                    if node_count > _MAX_JSON_NODES or utf8_bytes > _MAX_EVENT_BYTES:
                        raise ValueError("invalid advisory prompt event")
                    pending.append((nested, depth + 1, False))
            elif type(item) is list:
                identity = id(item)
                if identity in active or identity in seen:
                    raise ValueError("invalid advisory prompt event")
                active.add(identity)
                seen.add(identity)
                pending.append((item, depth, True))
                pending.extend(
                    (nested, depth + 1, False) for nested in list.__iter__(cast(list[object], item))
                )
            elif type(item) is str:
                utf8_bytes += len(item.encode("utf-8"))
                if utf8_bytes > _MAX_EVENT_BYTES:
                    raise ValueError("invalid advisory prompt event")
            elif item is not None and type(item) not in {bool, int, float}:
                raise ValueError("invalid advisory prompt event")
    finally:
        value = item = nested = key = None
        pending.clear()
        active.clear()
        seen.clear()


def _freeze_json(value: object) -> object:
    if type(value) is dict:
        return MappingProxyType(
            {key: _freeze_json(item) for key, item in dict.items(cast(dict[str, object], value))}
        )
    if type(value) is list:
        return tuple(_freeze_json(item) for item in list.__iter__(cast(list[object], value)))
    return value


def _thaw_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if type(value) is tuple:
        return [_thaw_json(item) for item in value]
    return value


class PromptEvent(_HostModel):
    """One exact untrusted prompt event received from an advisory host hook."""

    schema_version: Literal[1] = 1
    session_id: str
    turn_id: str
    repository: str
    actor: str
    prompt: str
    created_at: datetime

    @field_validator("session_id", "turn_id", "actor")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        return _identity(value)

    @field_validator("repository")
    @classmethod
    def validate_repository(cls, value: str) -> str:
        return _repository(value)

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        return _prompt(value)

    @field_validator("created_at", mode="before")
    @classmethod
    def parse_json_timestamp(cls, value: object, info: ValidationInfo) -> object:
        return _timestamp_input(value, info)

    @field_validator("created_at")
    @classmethod
    def validate_utc(cls, value: datetime) -> datetime:
        return _utc(value)


class CodexUserPromptSubmitEvent(_HostModel):
    """The exact documented Codex ``UserPromptSubmit`` command-hook input."""

    session_id: str
    transcript_path: str | None
    cwd: str
    hook_event_name: Literal["UserPromptSubmit"]
    model: str
    turn_id: str
    permission_mode: Literal["default", "acceptEdits", "plan", "dontAsk", "bypassPermissions"]
    prompt: str
    agent_id: str | None = None
    agent_type: str | None = None

    @field_validator("session_id", "turn_id", "model")
    @classmethod
    def validate_identity(cls, value: str) -> str:
        return _identity(value)

    @field_validator("cwd")
    @classmethod
    def validate_cwd(cls, value: str) -> str:
        return _repository(value)

    @field_validator("transcript_path")
    @classmethod
    def validate_transcript_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _repository(value)

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        return _prompt(value)

    @field_validator("agent_id", "agent_type")
    @classmethod
    def validate_optional_host_identity(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _identity(value)

    @model_validator(mode="after")
    def reject_explicit_null_host_identity(self) -> CodexUserPromptSubmitEvent:
        if any(
            field in self.model_fields_set and getattr(self, field) is None
            for field in ("agent_id", "agent_type")
        ):
            raise ValueError("invalid advisory prompt event")
        return self


class PromptRoute(_HostModel):
    """Detached advisory instruction containing no authorization capability."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, validate_default=True)

    schema_version: Literal[1] = 1
    action: Literal[
        "offer_onboarding",
        "start_onboarding",
        "classify",
        "human_attention_required",
        "human_confirmation_required",
        "review_clarification_proposal",
        "continue",
        "background_check",
        "offer_background_onboarding",
    ]
    message: Annotated[str, Field(min_length=1, max_length=2048)]
    mcp_tool: str | None
    arguments: Mapping[str, object]
    advisory: Literal[True] = True
    authorization_issued: Literal[False] = False

    @field_validator("arguments", mode="before")
    @classmethod
    def copy_arguments(cls, value: object) -> object:
        _require_exact_json(value)
        if type(value) is not dict:
            raise ValueError("invalid advisory prompt route")
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        return json.loads(encoded)

    @field_validator("arguments")
    @classmethod
    def freeze_arguments(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return cast(Mapping[str, object], _freeze_json(dict(value)))

    @field_serializer("arguments")
    def serialize_arguments(self, value: Mapping[str, object]) -> dict[str, object]:
        return cast(dict[str, object], _thaw_json(value))

    @model_validator(mode="after")
    def validate_route(self) -> PromptRoute:
        expected_tool = {
            "offer_onboarding": None,
            "start_onboarding": None,
            "classify": "intent_advisory_preflight",
            "human_attention_required": None,
            "human_confirmation_required": None,
            "review_clarification_proposal": "intent_clarification_show",
            "continue": None,
            "background_check": "intent_background_context",
            "offer_background_onboarding": None,
        }[self.action]
        if self.mcp_tool != expected_tool:
            raise ValueError("invalid advisory prompt route")
        return self


def readiness_prompt_route(result: EnsureResult) -> PromptRoute:
    """Map a non-ready snapshot to fixed advisory guidance without exposing state IDs."""
    if result.status is EnsureStatus.ONBOARDING_REQUIRED:
        return PromptRoute(
            action="offer_onboarding",
            message=readiness_context(result),
            mcp_tool=None,
            arguments={},
        )
    if result.status is not EnsureStatus.READY:
        return PromptRoute(
            action="human_attention_required",
            message=readiness_context(result),
            mcp_tool=None,
            arguments={},
        )
    return readiness_unavailable_prompt_route()


def readiness_context(result: EnsureResult) -> str:
    """Render fixed prompt guidance for one strict readiness result."""
    if type(result) is not EnsureResult:
        raise ValueError("invalid readiness result")
    if result.status is EnsureStatus.ONBOARDING_REQUIRED:
        return _OFFER
    if result.status is EnsureStatus.HUMAN_ATTENTION_REQUIRED:
        if result.attention_route is ReadinessTarget.INBOX:
            return _HUMAN_ATTENTION
        view = {
            ReadinessTarget.HOME: "Home",
            ReadinessTarget.ONBOARDING: "Onboarding",
            ReadinessTarget.PROPOSAL: "Proposal review",
            ReadinessTarget.TEAM_STATE: "Team state",
        }[result.attention_route]
        return (
            f"Intent Engineering requires human review in the local {view} view before "
            "implementation. Do not implement or resolve the intent work automatically."
        )
    if result.status is EnsureStatus.OFFLINE_STALE:
        return (
            "Intent Engineering is using a stale verified local baseline while shared state is "
            "offline. Open the local Team state view before governed implementation; do not "
            "publish or resolve intent state automatically."
        )
    return _READINESS_UNAVAILABLE


def readiness_unavailable_prompt_route() -> PromptRoute:
    """Return fixed implementation-blocking guidance when readiness cannot be proven."""
    return PromptRoute(
        action="human_attention_required",
        message=_READINESS_UNAVAILABLE,
        mcp_tool=None,
        arguments={},
    )


def parse_prompt_event(value: object) -> PromptEvent:
    """Parse one bounded exact JSON tree without retaining its raw representation."""
    encoded: bytes | None = None
    event: PromptEvent | None = None
    failed = False
    try:
        _require_exact_json(value)
        if type(value) is not dict:
            raise ValueError("invalid advisory prompt event")
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(encoded) > _MAX_EVENT_BYTES:
            raise ValueError("invalid advisory prompt event")
        event = PromptEvent.model_validate_json(encoded)
    except (TypeError, ValueError):
        failed = True
    finally:
        value = None
        encoded = None
    if failed or event is None:
        raise ValueError("invalid advisory prompt event") from None
    return event


def parse_codex_prompt_event(value: object) -> CodexUserPromptSubmitEvent:
    """Parse one bounded, exact Codex prompt-hook object."""
    encoded: bytes | None = None
    event: CodexUserPromptSubmitEvent | None = None
    failed = False
    try:
        _require_exact_json(value)
        if type(value) is not dict:
            raise ValueError("invalid Codex prompt event")
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(encoded) > _MAX_EVENT_BYTES:
            raise ValueError("invalid Codex prompt event")
        event = CodexUserPromptSubmitEvent.model_validate_json(encoded)
    except (TypeError, ValueError):
        failed = True
    finally:
        value = None
        encoded = None
    if failed or event is None:
        raise ValueError("invalid Codex prompt event") from None
    return event


def codex_prompt_context(route: PromptRoute) -> str:
    """Render a bounded prompt-free instruction for the Codex hook response."""
    if route.action in {"background_check", "offer_background_onboarding"}:
        return route.message
    if route.action == "offer_onboarding":
        return _OFFER
    if route.action == "start_onboarding":
        return f"action=start_onboarding. {route.message}"
    if route.action == "classify":
        conversation_ref = route.arguments.get("conversation_ref")
        request_evidence_ref = route.arguments.get("request_evidence_ref")
        if type(conversation_ref) is not str or type(request_evidence_ref) is not str:
            raise ValueError("invalid advisory prompt route")
        encoded_ref = json.dumps(conversation_ref, ensure_ascii=False, separators=(",", ":"))
        encoded_evidence = json.dumps(
            request_evidence_ref,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return (
            "action=classify. Use public read-only Intent tools as needed for bounded repository "
            "context and form a classification draft from the current prompt locally. Then call "
            f"public MCP tool intent_advisory_preflight with conversation_ref={encoded_ref}, "
            f"request_evidence_ref={encoded_evidence}, and that draft. Never send the raw hook "
            "prompt through MCP. The hook submission is agent-contextual evidence, not human "
            "authority. Ask returned questions and follow only the persisted clarification "
            "workflow before implementation."
        )
    if route.action == "human_attention_required":
        return f"action=human_attention_required. {route.message}"
    if route.action == "human_confirmation_required":
        return (
            "action=human_confirmation_required. This advisory hook cannot authenticate a local "
            "human answer or approval. Keep the clarification pending until an independently "
            "authenticated non-MCP local human workflow records it."
        )
    if route.action == "review_clarification_proposal":
        proposal_id = route.arguments.get("proposal_id")
        if type(proposal_id) is not str:
            raise ValueError("invalid advisory prompt route")
        encoded_id = json.dumps(proposal_id, ensure_ascii=False, separators=(",", ":"))
        return (
            "action=review_clarification_proposal. First call public MCP tool "
            f"intent_clarification_show with proposal_id={encoded_id}. Present that persisted "
            "preview without inventing fields. Do not call a public MCP confirmation tool. An "
            "independently authenticated non-MCP local human workflow must confirm the exact "
            "proposal_digest and selected node IDs; decline, no, or mismatch leaves it unapplied."
        )
    return route.message


def background_prompt_route(session_id: str, turn_id: str) -> PromptRoute:
    """Small prompt-free route: no global readiness gate, service startup or graph export."""
    # Opaque bounded identifiers prevent hook context injection and expose no raw host IDs.
    from hashlib import sha256

    session = "chat:" + sha256(session_id.encode()).hexdigest()
    turn = "turn:" + sha256(turn_id.encode()).hexdigest()
    return PromptRoute(
        action="background_check",
        mcp_tool="intent_background_context",
        arguments={"session_id": session, "turn_id": turn},
        message=(
            f"Background Intent Engineering: session_id={session}, turn_id={turn}. "
            "Read intent-advisor and references/conversation-capture.md. After accepted setup, "
            "automatically capture supported intent from feature brainstorming, planning and replies "
            "in this chat before responding, even with no code request or matching connected source. "
            "Use intent_background_context; persist the clear portion with intent_background_submit "
            "now, then persist and ask any consequential gap in this same chat at the new graph version. "
            "Check scope_review each turn. Capture the founding PRODUCT_INTENT and principles upfront. "
            "Compare decisions with them and prior additions, submit scope_effect and raise scope_alert "
            "while discussing the choice. Review conflicts with the user before changing commitments. "
            "Do not wait for a capture request or hourly monitoring. Keep the session; derive distinct "
            "submission IDs from turn_id (:capture:1, :question:1, :refresh:1); exact retries reuse IDs. "
            "Reuse questions/answers; ambiguous replies stay unresolved. User words are evidence; "
            "agent suggestions are not user decisions. Label inferences and preserve source conflicts. "
            "For dependent development follow source-refresh.md using intent_background_refresh "
            "with task/session_id/task turn_id; validated cached checks avoid duplicate provider reads "
            "but never replace task alignment or conversation capture. Missing source access is not "
            "proof of absent intent. CLI: intent background --submission <relative-json>; --submission-schema "
            "shows fields. Verify successful writes. Keep routine checks/capture silent; no graph "
            "approval, WebAuthn, dashboard or export. Preserve legacy proposals and disagreements. "
            "Initial reconciliation traces requirements/code; ongoing code review is on demand."
        ),
    )


def codex_prompt_output(context: str) -> dict[str, object]:
    """Build the documented Codex prompt-hook output wrapper."""
    if type(context) is not str or not context or len(context) > 2048 or _CONTROL.search(context):
        raise ValueError("invalid Codex prompt context")
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    }


def repository_matches(directory: SecureDirectory, repository: str) -> bool:
    """Compare an event repository with one already-held project descriptor."""
    selected: SecureDirectory | None = None
    try:
        selected = SecureDirectory.open(Path(repository))
        return selected.identity == directory.identity
    except Exception:  # noqa: BLE001 - unsafe and missing paths are the same denial
        return False
    finally:
        repository = ""
        if selected is not None:
            selected.close()


def unavailable_prompt_route() -> PromptRoute:
    """Return the one stable fail-closed advisory fallback."""
    return PromptRoute(
        action="continue",
        message="Intent advisory prompt routing is unavailable.",
        mcp_tool=None,
        arguments={},
    )


class AdvisoryPromptRouter:
    """Read held onboarding/session state and select one public MCP next action."""

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    def _capture_prompt(
        self,
        event: PromptEvent,
        conversation_ref: str,
        principals: frozenset[str],
    ) -> str:
        binding = codex_conversation_binding(conversation_ref)
        ledger = tuple(self._runtime.evidence_store.ledger("conversation:codex"))
        exact = []
        for item in ledger:
            if (
                item.evidence.payload.get("role") != "agent"
                or type(item.evidence.payload.get("content")) is not str
                or item.predecessor_id is not None
            ):
                continue
            try:
                existing = codex_conversation_binding(item.evidence.external_object_id)
            except ValueError:
                continue
            if existing[:2] == binding[:2] and item.evidence.external_object_id != conversation_ref:
                raise ValueError("advisory host turn changed")
            if item.evidence.external_object_id == conversation_ref:
                exact.append(item)
        if len(exact) > 1:
            raise ValueError("ambiguous advisory host turn")
        acl = tuple(sorted(principals))
        if exact:
            ingestion = exact[0]
            content = validate_conversation_record(
                ingestion.evidence,
                conversation_ref=conversation_ref,
                role="agent",
                author="agent:codex",
                acl=acl,
            )
            if (
                type(content) is not str
                or content != event.prompt
                or ingestion.predecessor_id is not None
            ):
                raise ValueError("advisory host turn changed")
            verify_codex_conversation_ref(conversation_ref, content)
            return ingestion.evidence.id
        captured = ConversationCapture(
            self._runtime.evidence_store,
            connector_id="conversation:codex",
        ).record_turn(
            conversation_ref=conversation_ref,
            role="agent",
            author="agent:codex",
            content=event.prompt,
            captured_at=event.created_at,
            acl=acl,
        )
        verify_codex_conversation_ref(conversation_ref, event.prompt)
        return captured.id

    def _ready_route(
        self,
        checked: PromptEvent,
        conversation_ref: str,
        prompt_evidence_ref: str,
    ) -> PromptRoute:

        events = self._runtime.intent_proposals.clarification_events()
        latest: dict[str, ClarificationEvent] = {}
        for item in events:
            latest[item.session.id] = item
        lineage = _codex_session_lineage(conversation_ref)
        active_codex: list[tuple[ClarificationEvent, str]] = []
        for item in latest.values():
            session = item.session
            if session.status not in {"open", "proposed"}:
                continue
            session_lineage = _codex_session_lineage(session.conversation_ref)
            if session_lineage is not None:
                active_codex.append((item, session_lineage))
        active = tuple(item for item, item_lineage in active_codex if item_lineage == lineage)
        if len(active) > 1:
            raise ValueError("ambiguous advisory clarification")
        if not active and active_codex:
            raise ValueError("cross-session advisory clarification")
        if active:
            current = active[0]
            session = current.session
            if session.opened_by != "agent:codex":
                raise ValueError("advisory clarification actor mismatch")
            if session.conversation_ref == conversation_ref:
                return PromptRoute(
                    action="classify",
                    message="Classify this prompt through Intent Engineering before implementation.",
                    mcp_tool="intent_advisory_preflight",
                    arguments={
                        "conversation_ref": conversation_ref,
                        "request_evidence_ref": prompt_evidence_ref,
                    },
                )
            if session.status == "proposed":
                if current.event_type != "proposed" or current.proposal_id is None:
                    raise ValueError("advisory clarification proposal unavailable")
                return PromptRoute(
                    action="review_clarification_proposal",
                    message="Review the exact persisted clarification proposal.",
                    mcp_tool="intent_clarification_show",
                    arguments={"proposal_id": current.proposal_id},
                )
            answered = {item.question_id for item in session.answers}
            question = next(
                (item for item in session.questions if item.id not in answered),
                None,
            )
            if question is None:
                return PromptRoute(
                    action="continue",
                    message="Clarification answers are complete; continue the governed proposal flow.",
                    mcp_tool=None,
                    arguments={},
                )
            return PromptRoute(
                action="human_confirmation_required",
                message=(
                    "An independently authenticated local human answer is required; this "
                    "advisory hook cannot submit it."
                ),
                mcp_tool=None,
                arguments={},
            )
        return PromptRoute(
            action="classify",
            message="Classify this prompt through Intent Engineering before implementation.",
            mcp_tool="intent_advisory_preflight",
            arguments={
                "conversation_ref": conversation_ref,
                "request_evidence_ref": prompt_evidence_ref,
            },
        )

    def _route(self, event: PromptEvent) -> PromptRoute:
        if type(event) is not PromptEvent:
            raise ValueError("invalid advisory prompt event")
        checked = PromptEvent.model_validate_json(event.model_dump_json())
        if not repository_matches(self._runtime.project_directory, checked.repository):
            raise ValueError("advisory repository mismatch")
        config, config_bytes = _snapshot_config(self._runtime)
        if checked.actor != config.local_actor:
            raise ValueError("advisory actor mismatch")
        onboarding = inspect_onboarding(cast(OnboardingRuntime, self._runtime))
        if onboarding.state is not OnboardingState.READY:
            return PromptRoute(
                action="offer_onboarding",
                message=_OFFER,
                mcp_tool=None,
                arguments={},
            )
        conversation_ref = codex_conversation_ref(
            checked.session_id,
            checked.turn_id,
            checked.prompt,
        )
        principals = _principals(self._runtime, config)
        config_file = self._runtime.workspace_directory.file("config.yaml")
        try:
            with self._runtime.transactions.transaction(
                rollback_base_exceptions=True,
                extras={"advisory_config": config_file},
            ) as transaction:
                if (
                    transaction.read("advisory_config") != config_bytes
                    or _principals(self._runtime, config) != principals
                    or inspect_onboarding(cast(OnboardingRuntime, self._runtime)).state
                    is not OnboardingState.READY
                ):
                    raise ValueError("advisory prompt authority changed")
                prompt_evidence_ref = self._capture_prompt(
                    checked,
                    conversation_ref,
                    principals,
                )
                route = self._ready_route(checked, conversation_ref, prompt_evidence_ref)
                if (
                    transaction.read("advisory_config") != config_bytes
                    or _principals(self._runtime, config) != principals
                ):
                    raise ValueError("advisory prompt authority changed")
                return route
        finally:
            config_file.close()

    def route(self, event: PromptEvent) -> PromptRoute:
        result: PromptRoute | None = None
        signal: BaseException | None = None
        failed = False
        try:
            result = self._route(event)
        except Exception:  # noqa: BLE001 - fixed context-free advisory boundary
            failed = True
        except BaseException as caught:  # noqa: BLE001 - preserve cancellation identity
            caught.__traceback__ = None
            caught.__cause__ = None
            caught.__context__ = None
            signal = caught
        finally:
            event = cast(PromptEvent, None)
            self = cast(AdvisoryPromptRouter, None)  # noqa: PLW0642 - scrub traceback state
        if signal is not None:
            detached_signal = signal
            signal = None
            raise detached_signal.with_traceback(None)
        if failed or result is None:
            raise AdvisoryPromptError() from None
        return result


__all__ = [
    "CODEX_ADVISORY_FALLBACK",
    "CODEX_CONVERSATION_REF_BYTES",
    "AdvisoryPromptError",
    "AdvisoryPromptRouter",
    "CodexUserPromptSubmitEvent",
    "PromptEvent",
    "PromptRoute",
    "codex_conversation_ref",
    "codex_prompt_context",
    "codex_prompt_output",
    "parse_codex_prompt_event",
    "parse_prompt_event",
    "readiness_context",
    "readiness_prompt_route",
    "readiness_unavailable_prompt_route",
    "repository_matches",
    "unavailable_prompt_route",
]
