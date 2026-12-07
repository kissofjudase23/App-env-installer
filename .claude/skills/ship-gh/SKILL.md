---
name: ship-gh
description: Ship work from any state - review and commit it, push straight to master or open a PR, wait for CI, merge once confirmed, then update local master
argument-hint: "[low|medium|high|xhigh|none]"
disable-model-invocation: true
---
Follow "Committing and pull requests" in AGENTS.md throughout. This is the single entry for
shipping work here: the built-in `/ship` commits nothing in this public repository and never
merges. The argument sets the `/code-review` level (default `high`; `none` skips the review):
$ARGUMENTS

1. Read the state: `git fetch origin`, `git status`, `git diff HEAD --stat`, `git diff HEAD`,
   `git log --stat origin/master..HEAD`, and on a branch other than `master` its pull request
   with `gh pr view --json number,state,baseRefName,headRefOid`. Stop on a detached `HEAD` or
   if the pull request's `baseRefName` is not `master`. Then, in order:
   - Clean tree and no commits that `origin/master` lacks: go to step 7.
   - `origin/<branch>` has commits that `HEAD` lacks: stop and ask how to bring them in.
   - Clean tree and `HEAD` equals the open pull request's `headRefOid`: go to step 5.
2. Check the changes:
   1. Flag machine-specific lines under `assets/shell/` and ask about untracked files, as
      AGENTS.md describes; run `git add -N <path>` on the ones to include, so the review and
      `git diff HEAD` see them.
   2. Unless the argument is `none`, start `/code-review <level> origin/master...HEAD plus
      uncommitted changes` in the background, then run `make check` and note what it skipped.
   3. Stop and report if `make check` fails. When the review's findings arrive, verify each,
      list them and let the user choose which to fix; after fixing, run `make check` again.
3. Route and commit:
   1. On `master`: if AGENTS.md calls for a pull request, or the user chooses to branch when
      asked, run `git switch -c <type>/<short-desc>`, and if `HEAD` already had unpushed
      commits, `git branch -f master origin/master` so they live only on the new branch.
      Otherwise push straight to `master`. On any other branch, use its pull request.
   2. Commit uncommitted changes as AGENTS.md describes; fixes to commits made earlier go in a
      new commit unless the user asks to amend.
4. Push: first run `git fetch origin` again, and stop and ask if the branch you push to has
   commits on `origin` that `HEAD` lacks.
   - Straight to `master`: `git push origin HEAD`, find the runs with `gh run list --commit
     <sha>` (retry for ~30s until they appear) and watch each in the background with
     `gh run watch <id> --exit-status`. On failure go to step 6; otherwise go to step 7.
   - Pull request: `git push -u origin HEAD`. Without an open pull request, run
     `gh pr create --base master --title <title> --body-file <file in the scratchpad>`: the
     title is the commit subject (or a summary of several commits); the body has `## Summary`
     and `## Test plan` (what `make check` ran, what it skipped and which CI checks cover that),
     ending with the attribution line.
5. Wait for the pull request's checks in the background: retry a plain `gh pr checks <number>`
   for up to ~30s until checks are reported. If none appear, read `gh pr view <number> --json
   mergeable,mergeStateStatus`, then stop and report (a conflicting pull request gets no runs).
   Otherwise run `gh pr checks <number> --watch --fail-fast --interval 30 > /dev/null` and read
   the result from a plain `gh pr checks <number>`. On failure go to step 6. When every check
   passed, ask whether to merge the pull request and delete its branch; only after the user
   confirms, run `gh pr merge <number> --merge --delete-branch --match-head-commit <sha of the
   pushed HEAD>` and go to step 7. If they decline, stop, mentioning that `/steward` (typed by
   the user) watches the pull request for up to 7 days.
6. On a CI failure, show `gh run view <id> --log-failed`, summarize the cause and propose a fix.
   Once the user agrees, fix it, run `make check`, route it again with step 3 (a fix that
   touches an install workflow's `paths` goes through a pull request), commit, push, and wait
   again (step 4's watch for `master`, step 5 for a pull request); otherwise stop.
7. Update local `master`: `git switch master` if needed, then `git fetch origin` and
   `git pull --ff-only origin master`.
