package ssra.policy_gate

import rego.v1

# `input.rate_limited` must be given. A rule that said "not input.rate_limited" would hold without it.
default decision := "DENY"

# Tier T4 is always human-only: explain process and hand off
decision := "HANDOFF" if {
    input.tier == "T4"
    input.rate_limited == false
}

decision := "HANDOFF" if {
    input.intent == "human_handoff"
    input.rate_limited == false
}

# Tier T0 public intents are allowed for all auth levels unless rate-limited or unsafe
decision := "ALLOW" if {
    input.tier == "T0"
    object.get(input, "intent", null) != "human_handoff"
    input.rate_limited == false
}

# Tier T1 and T2 require at least T1_TIN_BOUND authentication
decision := "ALLOW" if {
    input.tier in {"T1", "T2"}
    object.get(input, "intent", null) != "human_handoff"
    input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
    object.get(input, "subject_ref", null) != null
    input.rate_limited == false
}

decision := "STEP_UP" if {
    input.tier in {"T1", "T2"}
    object.get(input, "intent", null) != "human_handoff"
    input.rate_limited == false
    not input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
}

decision := "STEP_UP" if {
    input.tier in {"T1", "T2"}
    object.get(input, "intent", null) != "human_handoff"
    input.rate_limited == false
    object.get(input, "subject_ref", null) == null
}

# Tier T3 requires fresh step-up authentication
decision := "ALLOW" if {
    input.tier == "T3"
    object.get(input, "intent", null) != "human_handoff"
    input.auth_level == "T3_STEP_UP"
    object.get(input, "subject_ref", null) != null
    input.rate_limited == false
}

decision := "STEP_UP" if {
    input.tier == "T3"
    object.get(input, "intent", null) != "human_handoff"
    input.rate_limited == false
    object.get(input, "auth_level", null) != "T3_STEP_UP"
}

decision := "STEP_UP" if {
    input.tier == "T3"
    object.get(input, "intent", null) != "human_handoff"
    input.rate_limited == false
    object.get(input, "subject_ref", null) == null
}
