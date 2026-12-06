@AGENTS.md
@.github/instructions/copilot-commit-message-instructions.md

## Claude Code notes

- Shared project instructions live in AGENTS.md; put project facts there, not here.
- Run `make check` before reporting work as done; never run `install.sh`, `install.ps1`, `make install` or `make upgrade`.
- Shipping work: the built-in `/ship` commits, pushes, opens, reviews and watches a pull request but never merges it; `/land` ([.claude/skills/land](.claude/skills/land/SKILL.md)) pushes straight to `master`, or merges the branch's pull request once you confirm, then updates local `master`. Both follow "Committing and pull requests" in AGENTS.md.
