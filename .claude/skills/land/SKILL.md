---
name: land
description: Land work on master, by pushing straight to master or by merging the branch's PR once confirmed, then update local master
disable-model-invocation: true
---
Follow "Committing and pull requests" in AGENTS.md throughout. Claude Code's built-in `/ship`
opens, reviews and watches pull requests but never merges them; `/land` covers the rest.

1. On `master` (push straight to master):
   1. Run `git fetch origin`, `git status`, `git diff HEAD --stat`, `git diff HEAD` and
      `git log --stat origin/master..HEAD` (unpushed commits). If there is nothing to commit
      or push, go to step 3 (update local `master`).
   2. Run `make check`; stop and report on failure.
   3. If AGENTS.md calls for a pull request (a file in an install workflow's `paths` list, or
      something `make check` could not verify), create a `<type>/<short-desc>` branch and
      stop, suggesting `/ship`. Otherwise ask whether to push straight to `master` or branch
      first, and for a branch do the same.
   4. Commit any uncommitted changes as AGENTS.md describes, then `git push origin HEAD`.
   5. Find the runs for the pushed commit and watch each in the background with
      `gh run watch <id> --exit-status`. On failure, show the failed log and summarize the
      cause. Then go to step 3 (update local `master`).
2. On another branch (merge its pull request):
   1. Read the branch's pull request with `gh pr view --json
      number,state,title,baseRefName,headRefOid`. Stop, suggesting `/ship`, if the working
      tree has uncommitted changes, if the branch has no open pull request, or if its
      `headRefOid` differs from `git rev-parse HEAD`. Stop if its `baseRefName` is not `master`.
   2. Wait for the checks in the background: retry a plain `gh pr checks <number>` for up to
      ~30s until checks are reported (a fresh push has none yet), then run `gh pr checks
      <number> --watch --fail-fast --interval 30 > /dev/null` and read the result from a plain
      `gh pr checks <number>`. On failure, show the failed log, summarize the cause and stop.
   3. Ask the user whether to merge the pull request and delete the remote branch. Only after
      they confirm, run `gh pr merge <number> --merge --delete-branch --match-head-commit
      <headRefOid>`; if they decline, stop.
3. Update local `master`: `git switch master` if needed, then `git fetch origin` and
   `git pull --ff-only origin master`.
