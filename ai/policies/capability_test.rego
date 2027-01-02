package ssra.capability_test

import data.ssra.capability
import rego.v1

# Run it with the files that decide:
#   opa test ai/policies/capability.rego ai/policies/capability_test.rego \
#     capabilities:ai/policies/capabilities.yaml tiers:ai/policies/risk-tiers.yaml \
#     lock:infra/gateway/mcp-tool-hashes.lock.json

call(intent, tool, arguments) := {
    "intent": intent,
    "tool": tool,
    "auth_level": "T1_TIN_BOUND",
    "calls_before": 0,
    "argument_names": [argument.name | some argument in arguments],
    "arguments": arguments,
}

summary := {"name": "summary", "origin": "person", "data_class": "CONFIDENTIAL_TAXPAYER"}

balance := call("get_balance", "ledger.get_balance", [])

test_a_question_about_the_balance_reads_the_balance if {
    capability.decision == "ALLOW" with input as balance
}

test_a_question_about_tax_reads_no_balance if {
    capability.refusals == {"TOOL_OF_THE_SKILL", "CALLS_LEFT", "TIER_OF_THE_REQUEST"} with input as call("knowledge_qa", "ledger.get_balance", [])
}

test_a_closed_tool_is_refused_for_each_intent if {
    every tool in data.capabilities.closed {
        every intent, _ in data.tiers.intent_tiers {
            capability.decision == "DENY" with input as call(intent, tool, [])
        }
    }
}

test_a_wish_that_only_an_officer_decides_gets_no_tool if {
    every tool, _ in data.tiers.tool_tiers {
        capability.decision == "DENY" with input as call("request_waiver_or_dispute_t4", tool, [])
    }
}

test_a_person_opens_a_case if {
    capability.decision == "ALLOW" with input as call("create_case", "cases.create_case", [summary])
}

test_a_case_gets_no_text_of_a_tool_a_file_or_a_model if {
    every origin in ["tool:knowledge.search_knowledge", "attachment", "model"] {
        foreign := object.union(summary, {"origin": origin})
        capability.refusals == {"ORIGIN_OF_ARGUMENTS"} with input as call("create_case", "cases.create_case", [foreign])
    }
}

# The loader refuses such a flow. If it ever stands in the file, the policy still does.
into_a_case := [{"source": "knowledge.search_knowledge", "target": "cases.create_case"}]

test_no_flow_leads_into_a_write if {
    found := object.union(summary, {"origin": "tool:knowledge.search_knowledge"})
    given := call("create_case", "cases.create_case", [found])
    every tier in ["T2", "T3"] {
        capability.refusals == {"ORIGIN_OF_ARGUMENTS"} with input as given
            with data.capabilities.skills.open_case.flows as into_a_case
            with data.tiers.tool_tiers as object.union(data.tiers.tool_tiers, {"cases.create_case": tier})
            with data.tiers.intent_tiers as object.union(data.tiers.intent_tiers, {"create_case": tier})
    }
}

keys := {"name": "keys", "origin": "tool:knowledge.search_knowledge", "data_class": "PUBLIC"}

test_only_the_named_flow_passes_a_result_on if {
    capability.decision == "ALLOW" with input as call("knowledge_qa", "tax-facts.list_tax_facts", [keys])
    capability.refusals == {"ORIGIN_OF_ARGUMENTS"} with input as call("knowledge_qa", "customs.lookup_tariff", [keys])
    every origin in ["tool:customs.lookup_tariff", "attachment", "model"] {
        other := object.union(keys, {"origin": origin})
        capability.refusals == {"ORIGIN_OF_ARGUMENTS"} with input as call("knowledge_qa", "tax-facts.list_tax_facts", [other])
    }
}

test_the_flow_of_another_skill_does_not_count if {
    given := call("knowledge_qa", "customs.lookup_tariff", [keys])
    capability.refusals == {"ORIGIN_OF_ARGUMENTS"} with input as given
        with data.capabilities.skills.check_contact.flows as [{"source": "knowledge.search_knowledge", "target": "customs.lookup_tariff"}]
}

test_a_record_does_not_go_into_a_search if {
    query := {"name": "query", "origin": "person", "data_class": "CONFIDENTIAL_TAXPAYER"}
    capability.refusals == {"CLASS_OF_ARGUMENTS"} with input as call("knowledge_qa", "knowledge.search_knowledge", [query])
}

test_a_value_may_go_to_a_tool_of_its_class_or_a_higher_one if {
    allowed := {
        "PUBLIC": {"PUBLIC"},
        "INTERNAL": {"PUBLIC", "INTERNAL"},
        "CONFIDENTIAL_TAXPAYER": {"PUBLIC", "INTERNAL", "CONFIDENTIAL_TAXPAYER"},
    }
    every class_of_the_tool, classes in allowed {
        every data_class in allowed.CONFIDENTIAL_TAXPAYER {
            given := call("create_case", "cases.create_case", [object.union(summary, {"data_class": data_class})])
            expected := {"CLASS_OF_ARGUMENTS" | not data_class in classes}
            capability.refusals == expected with input as given
                with data.lock.tools as {"cases.create_case": {"data_classification": class_of_the_tool}}
        }
    }
}

test_an_intent_of_two_skills_is_refused if {
    capability.refusals == {"ONE_SKILL"} with input as balance
        with data.capabilities.skills.decline.intents as ["get_balance"]
}

test_a_second_call_is_refused if {
    capability.refusals == {"CALLS_LEFT"} with input as object.union(balance, {"calls_before": 1})
}

test_a_count_that_is_no_whole_number_from_0_up_is_refused if {
    every wrong in [-1, 0.5, "0", true, null, [], {}] {
        capability.refusals == {"CALLS_LEFT"} with input as object.union(balance, {"calls_before": wrong})
    }
}

test_everybody_may_ask_a_public_tool if {
    given := call("knowledge_qa", "knowledge.search_knowledge", [])
    every level in ["ANONYMOUS", "OTP_PHONE", "T1_TIN_BOUND", "T3_STEP_UP", "STAFF_PASSKEY"] {
        capability.decision == "ALLOW" with input as object.union(given, {"auth_level": level})
    }
    capability.refusals == {"CALLER_OF_THE_SKILL"} with input as object.union(given, {"auth_level": "SOMEBODY"})
}

test_only_a_taxpayer_who_is_signed_in_uses_the_other_tools if {
    every given in [balance, call("create_case", "cases.create_case", [summary])] {
        every level in ["T1_TIN_BOUND", "T3_STEP_UP"] {
            capability.decision == "ALLOW" with input as object.union(given, {"auth_level": level})
        }
        every level in ["ANONYMOUS", "OTP_PHONE", "STAFF_PASSKEY"] {
            capability.refusals == {"CALLER_OF_THE_SKILL"} with input as object.union(given, {"auth_level": level})
        }
    }
}

test_a_tool_or_an_intent_that_nobody_registered_is_refused if {
    capability.refusals == {"TOOL_OF_THE_SKILL", "CALLS_LEFT", "CALLER_OF_THE_SKILL", "TIER_OF_THE_REQUEST"} with input as call("get_balance", "ledger.another_tool", [])
    capability.refusals == {"ONE_SKILL", "TOOL_OF_THE_SKILL", "CALLS_LEFT", "TIER_OF_THE_REQUEST"} with input as call("another_intent", "ledger.get_balance", [])
}

test_a_missing_fact_is_a_refusal if {
    every name, _ in balance {
        capability.decision == "DENY" with input as object.remove(balance, [name])
    }
    capability.decision == "DENY" with input as {}
}

test_each_argument_has_one_origin if {
    given := call("create_case", "cases.create_case", [summary])
    nameless := object.remove(summary, ["name"])
    every change in [
        {"arguments": []},
        {"arguments": [summary, summary]},
        {"arguments": [nameless]},
        {"argument_names": ["case_type", "summary"]},
        {"argument_names": ["summary", "summary"]},
        {"argument_names": []},
        {"argument_names": {"first": "summary"}},
    ] {
        capability.refusals == {"EACH_ARGUMENT_ONCE"} with input as object.union(given, change)
    }
}

test_arguments_that_are_no_list_prove_nothing if {
    given := call("create_case", "cases.create_case", [summary])
    refused := {"EACH_ARGUMENT_ONCE", "ORIGIN_OF_ARGUMENTS", "CLASS_OF_ARGUMENTS"}
    capability.refusals == refused with input as object.union(given, {"arguments": {"first": summary}})
}
