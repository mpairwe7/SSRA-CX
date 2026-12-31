# ADR-046: One Orchestrator Plans Changes, Executors on Two Models Build Them

- **Status:** Accepted
- **Date:** 2026-12-31
- **Deciders:** Project owner (asked for the skill and chose the models on 2026-12-31), SSRA Assist engineering
- **Reversal Cost:** Low. One skill folder, one link and three agent files.
- **Linked Open Questions:** None
- **References:** [ADR-044](./0044-dependency-update-flow-and-branch-rules.md), [Claude Code skills](https://code.claude.com/docs/en/skills) and [subagents](https://code.claude.com/docs/en/sub-agents) (both read on 2026-12-31)

---

## 1. Problem Statement

Changes to this repository often have several parts that can be built at the same time. Who plans, who builds, on which model, and who checks was decided anew each time.

## 2. Options Considered

- **Who plans:** The project owner first named Claude Fable 5.2 and then chose Claude Opus 5.6 on the same day. No reason is on record.
- **Who builds:** No other option is on record.

## 3. Decision

- `/orchestrate-changes <the change>` starts the skill `.agents/skills/orchestrate-changes`. It runs in an agent of its own on Claude Opus 5.6 (`claude-opus-5-6`), which plans the change, hands out the parts and checks each result.
- Executors run on Claude Opus 5.6 (`claude-opus-5-6`) or Claude Sonnet 5.6 (`claude-sonnet-5-6`). Opus gets behaviour, security, privacy, tax figures, contracts and open design choices. Sonnet gets work where the brief fixes both the result and the check.
- The models are set in `.claude/agents/`, not in the skill. A model named in a skill holds only when a person starts it with its name, and not when Claude does.
- In each wave, every file has one owner. At most four executors run at once.
- A part that needs a human decision under section 2 of `AGENTS.md` is not built. The report lists it.
- The orchestrator commits on a branch and does not push. The branch is shipped through `pr-ci-coderabbit-workflow`, as any other change.

## 4. Consequences

- The skill works in Claude Code only, because the agent files are written for it. Other tools can read the skill as instructions.
- Executors share one working tree. Two parts that need the same file wait for each other.
- A new version of a model needs a change in the agent file, in this record and in the verifier.
- This is a tool for developers. It is no part of the service and sees no taxpayer data. The rule against real taxpayer data in section 2 of `AGENTS.md` holds for every agent.

## 5. Confirmation

- `tools/verify_supply_chain_and_signatures.py` fails when an agent file names another model or when Claude Code cannot find the skill. `test_change_agents_keep_the_models_the_owner_chose` and `test_claude_code_finds_the_orchestration_skill` prove it.
