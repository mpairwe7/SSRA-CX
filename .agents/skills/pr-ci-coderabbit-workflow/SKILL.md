---
name: pr-ci-coderabbit-workflow
description: "Mandatory Git branching, Pull Request, CI resolution, and CodeRabbit review workflow for all changes. Trigger before any git push, commit, or PR operation: always push changes via a feature/fix branch, open a PR against main, watch and fix any CI failures, inspect and resolve all CodeRabbit/reviewer comments, and merge only when CI is 100% green."
---

# pr-ci-coderabbit-workflow — Feature Branch -> PR -> Green CI + CodeRabbit -> Merge

Never push commits directly to `main`. Every code, configuration, knowledge-base, or documentation change must land via a reviewed Pull Request with 100% green CI and resolved CodeRabbit/review comments.

## Two repositories

The project lives in `landwind22/SSRA-CX` and `mpairwe7/SSRA-CX`. CI and CodeRabbit review run on `landwind22`. The merge then reaches `main` on both accounts.

Before every push or PR command, select the account that owns the target repository:

```bash
gh auth switch --user <landwind22|mpairwe7> && gh api user --jq .login
```

The steps use the remote names `landwind22` and `origin` (`mpairwe7`). Only `landwind22` publishes images and deploys the Space (ADR-045), so `docker-publish` starts when `main` is pushed there and skips its jobs on `mpairwe7`.

## Non-Negotiable Workflow Steps

1. **Branch from the latest `main`:**
   ```bash
   git fetch origin && git checkout -b <feat|fix|chore>/<descriptive-slug> origin/main
   ```

2. **Run local quality gates before pushing:**
   ```bash
   task gen && task lint && task test && task eval
   ```

3. **Commit and push the branch to `landwind22`.** Use Conventional Commits with bare issue references `(#N)` only, never `fixes #N`, `closes #N`, or `resolves #N` (`no-issue-autoclose`). Write no `Co-Authored-By` line.
   ```bash
   git push -u landwind22 <branch-name>
   gh pr create -R landwind22/SSRA-CX --base main --head <branch-name> --title "<type>(<scope>): <summary> (#N)" --body "<summary and test plan>"
   ```

4. **Watch CI and fix every failure at its root cause:**
   ```bash
   gh pr checks <PR> -R landwind22/SSRA-CX --watch
   gh run view <RUN_ID> -R landwind22/SSRA-CX --log-failed
   ```

5. **Resolve every CodeRabbit (`coderabbitai[bot]`) and reviewer comment.** Fix each actionable finding on the branch, or reply with the reason why it does not apply, then wait for CI and CodeRabbit again.
   ```bash
   gh api repos/landwind22/SSRA-CX/pulls/<PR>/comments
   gh api repos/landwind22/SSRA-CX/pulls/<PR>/reviews
   gh api repos/landwind22/SSRA-CX/issues/<PR>/comments
   ```

6. **Merge on `mpairwe7` only when CI on `landwind22` is 100% green.** Push the same commit, check that its SHA is the one that passed, and check that no review comment is open in either repository.
   ```bash
   git push origin <branch-name>
   gh pr create -R mpairwe7/SSRA-CX --base main --head <branch-name> --title "<same title>" --body "<same body, with a link to the CI run>"
   gh pr merge <PR> -R mpairwe7/SSRA-CX --squash --delete-branch
   ```

7. **Bring `landwind22` to the same commit:**
   ```bash
   git fetch origin && git push landwind22 origin/main:main
   ```
   Then close the `landwind22` PR with a link to the merged commit, and delete its branch.
