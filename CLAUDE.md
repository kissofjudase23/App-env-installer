@AGENTS.md
@.github/instructions/copilot-commit-message-instructions.md

## Claude Code notes

- Shared project instructions live in AGENTS.md; put project facts there, not here.
- Run `make check` before reporting work as done; never run `install.sh`, `install.ps1`, `make install`, `make upgrade`, `make go_upgrade` or `make cloud_upgrade`.
- Shipping work: `/ship-gh` ([.claude/skills/ship-gh](.claude/skills/ship-gh/SKILL.md)), typed by the user, is the single entry. From the current state it reviews and commits the work, pushes straight to `master` or opens a pull request, waits for CI, merges once the user confirms, and updates local `master`, following "Committing and pull requests" in AGENTS.md. The built-in `/ship` commits nothing in this public repository and never merges; `/steward` (typed by the user) watches a pull request for up to 7 days.
