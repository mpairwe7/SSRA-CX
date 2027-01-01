"""SSRA Assist Agent Runtime package.

`ssra_runtime.main` starts the runtime's app when it is imported, start-up check included. The
gateway uses this package too and must not start that app, so its names are loaded on first use.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from ssra_runtime.graphs import SSRAConversationRuntime
from ssra_runtime.guardrails.eq_detector import (
    build_empathetic_preamble,
    compute_affective_state,
    should_trigger_eq_escalation,
)
from ssra_runtime.memory import (
    ActiveGoalRecord,
    ConsentedUserPreferences,
    EpisodicMemoryRecord,
    HydratedCognitiveContext,
    SubjectPreferenceMemoryStore,
    strip_financial_figures_for_memory,
)
from ssra_runtime.nodes.language_state import (
    build_english_router_envelope,
    evaluate_language_state_transition,
    extract_preserved_statutory_tokens,
)
from ssra_runtime.nodes.planner import (
    ActiveWorkflowCursor,
    build_execution_plan,
    detect_compound_self_service_steps,
)
from ssra_runtime.nodes.verifier import OutcomeVerificationResult, verify_plan_outcomes
from ssra_runtime.schemas import PendingConfirmation, RuntimeTurnResponse, ToolArtifact

if TYPE_CHECKING:
    from ssra_runtime.main import AguiStreamRequest, app, create_runtime_app

_IN_MAIN = frozenset({"AguiStreamRequest", "app", "create_runtime_app"})


def __getattr__(name: str) -> Any:
    if name in _IN_MAIN:
        return getattr(import_module("ssra_runtime.main"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ActiveGoalRecord",
    "ActiveWorkflowCursor",
    "AguiStreamRequest",
    "ConsentedUserPreferences",
    "EpisodicMemoryRecord",
    "HydratedCognitiveContext",
    "OutcomeVerificationResult",
    "PendingConfirmation",
    "RuntimeTurnResponse",
    "SSRAConversationRuntime",
    "SubjectPreferenceMemoryStore",
    "ToolArtifact",
    "app",
    "build_empathetic_preamble",
    "build_english_router_envelope",
    "build_execution_plan",
    "compute_affective_state",
    "create_runtime_app",
    "detect_compound_self_service_steps",
    "evaluate_language_state_transition",
    "extract_preserved_statutory_tokens",
    "should_trigger_eq_escalation",
    "strip_financial_figures_for_memory",
    "verify_plan_outcomes",
]
