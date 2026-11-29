---
name: ship
description: Run make check, commit, push to origin, watch CI, open a PR and merge it once confirmed
disable-model-invocation: true
---
1. Run `git status`, `git diff --stat` and `git diff`. Stop if there is nothing to commit.
   Revert or flag machine-specific lines that installers appended under `assets/shell/`
   (see AGENTS.md "Critical gotchas"); ask before including untracked files.
2. Run `make check`; stop and report on failure. Note what it skipped: without `pwsh`,
   the PowerShell tests and pslint do not run, so a `.ps1` change is verified only by CI.
3. On `master`, choose the route before committing. Create a `<type>/<short-desc>` branch
   (the commit type, e.g. `fix/winget-skip-message`) when the diff touches a file in an
   install workflow's `paths` list or something step 2 could not verify; otherwise ask
   whether to push straight to `master` or branch first.
4. Stage the intended files by path (no `git add -A`) and commit following
   `.github/instructions/copilot-commit-message-instructions.md`. If the diff spans
   unrelated scopes, propose splitting it first. `git add -p` is interactive and
   unavailable: split at file boundaries, and stage part of a file by applying a trimmed
   `git diff <file>` patch with `git apply --cached`. When one line holds changes for two
   commits, stage an intermediate version of the file without touching the working tree
   (files under `assets/` are live dotfiles): write it to a temp file, then
   `git update-index --cacheinfo <mode>,$(git hash-object -w <temp-file>),<path>`, with the
   mode from `git ls-files -s <path>`. After a split, run `make check` on each new commit
   in a temporary `git worktree` before pushing.
5. `git push origin HEAD`.
6. On `master`, find runs for the pushed commit with `gh run list --commit
   "$(git rev-parse HEAD)" --json databaseId,workflowName,status`, retrying for up to
   ~30s until they appear, and watch each with `gh run watch <id> --exit-status` in the
   background (install-ubuntu can take 30 min). On failure, show
   `gh run view <id> --log-failed` and summarize the cause. Then skip to step 10.
   A branch push starts no runs; the PR does.
7. Reuse the branch's PR when `gh pr view --json number,state` finds an open one (a re-run
   after a fix); otherwise create one against `master` with `gh pr create`, listing in its
   test plan what step 2 skipped.
8. Wait for the checks in the background: right after `gh pr create` none are reported
   yet, so retry `gh pr checks <number>` until they are, then run
   `gh pr checks <number> --watch --fail-fast --interval 30 > /dev/null`. Once it exits,
   read the result from a plain `gh pr checks <number>` (exit code 0 only when every check
   passed), not from watch's redrawn output, which can keep stale rows. On failure, show
   `gh run view <id> --log-failed`, summarize the cause and stop.
9. Ask the user whether to merge the PR and delete the remote branch. Only after they
   confirm, run `gh pr merge <number> --merge --delete-branch`; if they decline, stop here.
10. Update local `master`: `git switch master` if needed, then `git fetch origin` and
    `git pull --ff-only origin master`.
