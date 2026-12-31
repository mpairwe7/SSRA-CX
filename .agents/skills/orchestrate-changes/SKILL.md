---
name: orchestrate-changes
description: Use when a change to this repository has two or more parts that can be built separately, when a plan or a list of review findings has to be carried out, or when the user asks for an orchestrator, a planner, executors or several agents. It cannot see the conversation, so pass the whole change in the arguments.
argument-hint: "[the change, with its goal and limits]"
context: fork
agent: change-orchestrator
---

# Orchestrate a change

**The change:** $ARGUMENTS

You plan the change, hand every part to an executor, and check what comes back. You edit only the files that step 2 gives to you. If no change is written above, stop and ask the caller to start this skill again with the change as its argument.

## 1. Prepare

1. Read `AGENTS.md`. Sections 1 and 2 bind you and every executor.
2. Work on a `feat/`, `fix/` or `chore/` branch that starts at the latest `main`. If the current folder has changes that you did not make, leave them alone and work in a new one:
   ```bash
   git worktree add ../ssra-cx-<slug> -b feat/<slug> <main>
   cd ../ssra-cx-<slug> && uv sync --frozen && pnpm install --frozen-lockfile
   ```
   The next command starts in the old folder again. Begin every later command with `cd <absolute path of the new folder> &&`, also the checks and the commit.
3. Compare the change with "Stop and Ask a Human Before" in `AGENTS.md`. Keep a part that needs a decision out of the plan, together with whatever depends on it. It goes into the report. Carry on with the rest.

## 2. Plan

Read the code until you can name the files. Then write this table before you start the first executor:

| Task | Result that a user or test can see | Files it owns | Needs | Executor | Check |
|---|---|---|---|---|---|

- Executors share one working tree. In each wave, every file has one owner. Two tasks that need the same file are one task, or the second waits for the next wave.
- You own what every change touches: `docs/PROGRESS.md`, `CHANGELOG.md`, `docs/adr/README.md`, and everything that `task gen` writes.
- Start at most four executors at once.

| Executor | Model | Give it |
|---|---|---|
| `change-executor-opus` | Opus 5.6 | Anything in `services/`, `libs/ssra_security`, `ai/`, `infra/`, `packages/contracts` or CI. Anything about security, privacy, tax figures or concurrency. A bug without a known cause, or a brief that leaves a choice open. |
| `change-executor-sonnet` | Sonnet 5.6 | Work where the brief fixes both the result and the check: docs, runbooks, tests for behaviour that exists, interface texts, small tools, renames. |

In doubt, take Opus. Start executors with `subagent_type` alone. A `model` argument would replace the version that the agent file sets.

## 3. Brief

An executor sees only its brief. Fill in every line:

```
Goal: <why, in one sentence>
Tree: <absolute path>, branch <name>
Files you own: <list>
Facts: <what you found, with file:line, and what you ruled out>
Result: <what must be true afterwards, with an example input and output>
Rules: <the AGENTS.md invariants that apply, by number>
Check: <the test to write first, and the command that runs only it>
```

Start all executors of a wave in one message.

## 4. Check each result

1. Read the diff of the task's files, not only the report.
2. Run `git status --short`. Every changed file must have an owner.
3. Run the task's check yourself.
4. Send a fault to a new executor, with the first brief and what went wrong. After two failed attempts, the plan is wrong. Change it.

When a task touched a file on the Opus list, start one more `change-executor-opus` as a reviewer, after all waves. Give it the goal, the results and the diff range, and tell it to edit nothing. Confirm each finding with a test before you have it fixed.

## 5. Finish

1. Update the files that you own, following `.agents/skills/living-docs-adr-runbooks-traceability/SKILL.md`.
2. Run `task gen`, `task lint`, `task test` and `task eval` once on the whole change.
3. Commit on the branch, without a `Co-Authored-By` line. Do not push. The caller ships the branch with `.agents/skills/pr-ci-coderabbit-workflow/SKILL.md`.

Report in this form:

```
Result: <what works now, in one or two sentences>
Branch: <name> at <commit>, in <path>
Tasks: <task · executor · files · check and its outcome>, one line each
Review: <findings and what happened to them, or "not needed" and why>
Needs a decision: <question · why it needs a human · what waits for it>, or "nothing"
Not done or not verified: <list>, or "nothing"
```
