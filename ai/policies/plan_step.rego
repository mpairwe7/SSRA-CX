package ssra.plan_step

import rego.v1

# Decides on one tool call of a plan (ADR-062). `policy_gate.rego` decides on the request before it.
# Code computes every input. No model and no person can set one.
#
# input.tier:     the tier of the tool in `risk-tiers.yaml`
# input.registry: "MATCH" if the plan and the tool state the same tier and the same effect
# input.plan:     "NAMED" if a step of the plan names this call (gateway: if a signed grant does)
# input.budget:   "LEFT" if the turn has calls and time left
# input.approval: "GIVEN" if a person confirmed this call
# input.rate_limited: false if the caller is within their limits. Without this word, nothing passes

default decision := "DENY"

decision := "HANDOFF" if {
    input.tier == "T4"
    input.rate_limited == false
}

decision := "ALLOW" if {
    input.tier == "T0"
    input.registry == "MATCH"
    input.plan == "NAMED"
    input.budget == "LEFT"
    input.rate_limited == false
}

# A personal record needs a taxpayer who is signed in.
decision := "STEP_UP" if {
    input.tier in {"T1", "T2"}
    input.registry == "MATCH"
    input.rate_limited == false
    not input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
}

decision := "STEP_UP" if {
    input.tier in {"T1", "T2", "T3"}
    input.registry == "MATCH"
    input.rate_limited == false
    object.get(input, "subject_ref", null) == null
}

decision := "STEP_UP" if {
    input.tier == "T3"
    input.registry == "MATCH"
    input.rate_limited == false
    object.get(input, "auth_level", null) != "T3_STEP_UP"
}

decision := "ALLOW" if {
    input.tier == "T1"
    input.registry == "MATCH"
    input.plan == "NAMED"
    input.budget == "LEFT"
    input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
    object.get(input, "subject_ref", null) != null
    input.rate_limited == false
}

# A write waits until a person has confirmed it.
decision := "AWAIT_APPROVAL" if {
    input.tier == "T2"
    input.registry == "MATCH"
    input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
    object.get(input, "subject_ref", null) != null
    object.get(input, "approval", null) != "GIVEN"
    input.rate_limited == false
}

decision := "AWAIT_APPROVAL" if {
    input.tier == "T3"
    input.registry == "MATCH"
    input.auth_level == "T3_STEP_UP"
    object.get(input, "subject_ref", null) != null
    object.get(input, "approval", null) != "GIVEN"
    input.rate_limited == false
}

decision := "ALLOW" if {
    input.tier == "T2"
    input.registry == "MATCH"
    input.plan == "NAMED"
    input.budget == "LEFT"
    input.approval == "GIVEN"
    input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
    object.get(input, "subject_ref", null) != null
    input.rate_limited == false
}

decision := "ALLOW" if {
    input.tier == "T3"
    input.registry == "MATCH"
    input.plan == "NAMED"
    input.budget == "LEFT"
    input.approval == "GIVEN"
    input.auth_level == "T3_STEP_UP"
    object.get(input, "subject_ref", null) != null
    input.rate_limited == false
}
