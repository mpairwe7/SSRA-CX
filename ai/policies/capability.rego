package ssra.capability

import rego.v1

# Decides whether a skill may make this call (ADR-067). `plan_step.rego` decides beside it, and both
# must allow.
#
# Each check says what HOLDS. A missing or broken input then proves nothing, and the call is refused.
# The other way round ("refuse if not x < y"), OPA skips the rule when x is missing, and the call passes.
#
# data.capabilities: `capabilities.yaml`
# data.tiers:        `risk-tiers.yaml`
# data.lock:         `infra/gateway/mcp-tool-hashes.lock.json`, for the class of the data of each tool
#
# input.intent, input.tool, input.auth_level
# input.calls_before:   the calls that this step of the plan has made already
# input.argument_names: the names in the call itself. The gateway reads them there.
# input.arguments:      [{"name", "origin", "data_class"}], as the code that built the call states them.
#                       origin: "person", "code", "tool:<server>.<tool>", "attachment" or "model"

default decision := "DENY"

decision := "ALLOW" if count(refusals) == 0

refusals := required - holds

required := {
    "ONE_SKILL",
    "TOOL_OF_THE_SKILL",
    "CALLS_LEFT",
    "CALLER_OF_THE_SKILL",
    "TIER_OF_THE_REQUEST",
    "EACH_ARGUMENT_ONCE",
    "ORIGIN_OF_ARGUMENTS",
    "CLASS_OF_ARGUMENTS",
}

rank := {"T0": 0, "T1": 1, "T2": 2, "T3": 3}

classes := {"PUBLIC": 0, "INTERNAL": 1, "CONFIDENTIAL_TAXPAYER": 2}

skills := {name | some name, skill in data.capabilities.skills; input.intent in skill.intents}

allowed_calls := n if {
    some name in skills
    n := data.capabilities.skills[name].tools[input.tool]
}

holds contains "ONE_SKILL" if count(skills) == 1

holds contains "TOOL_OF_THE_SKILL" if allowed_calls >= 1

holds contains "CALLS_LEFT" if {
    floor(input.calls_before) == input.calls_before
    input.calls_before >= 0
    input.calls_before < allowed_calls
}

# Everybody may use a public tool. The others serve a taxpayer who is signed in. No skill serves staff:
# they need skills of their own, with a case and a purpose (OQ-014).
holds contains "CALLER_OF_THE_SKILL" if {
    data.tiers.tool_tiers[input.tool] == "T0"
    input.auth_level in {"ANONYMOUS", "OTP_PHONE", "T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"}
}

holds contains "CALLER_OF_THE_SKILL" if {
    data.tiers.tool_tiers[input.tool] in {"T1", "T2", "T3"}
    input.auth_level in {"T1_TIN_BOUND", "T3_STEP_UP"}
}

holds contains "TIER_OF_THE_REQUEST" if {
    rank[data.tiers.tool_tiers[input.tool]] <= rank[data.tiers.intent_tiers[input.intent]]
}

# An argument without an origin is refused, and so is an origin without an argument.
holds contains "EACH_ARGUMENT_ONCE" if {
    is_array(input.argument_names)
    is_array(input.arguments)
    names := {name | some name in input.argument_names; is_string(name)}
    names == {argument.name | some argument in input.arguments}
    count(names) == count(input.argument_names)
    count(names) == count(input.arguments)
}

holds contains "ORIGIN_OF_ARGUMENTS" if {
    is_array(input.arguments)
    every argument in input.arguments { origin_is_allowed(argument.origin) }
}

holds contains "CLASS_OF_ARGUMENTS" if {
    is_array(input.arguments)
    every argument in input.arguments {
        classes[argument.data_class] <= classes[data.lock.tools[input.tool].data_classification]
    }
}

origin_is_allowed(origin) if origin in {"person", "code"}

# A write never gets a value that a tool, a file or a model gave. A confirmation does not replace this:
# people confirm what they do not read.
origin_is_allowed(origin) if {
    data.tiers.tool_tiers[input.tool] in {"T0", "T1"}
    some name in skills
    some flow in data.capabilities.skills[name].flows
    origin == concat("", ["tool:", flow.source])
    flow.target == input.tool
}
