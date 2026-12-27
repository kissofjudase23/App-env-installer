# App-env-installer – Agent Instructions

Dotfiles + dev-environment bootstrapper for **macOS**, **Ubuntu** and **Windows** (native PowerShell 7; WSL2 is plain Ubuntu and uses `install.sh`).

## Architecture

Two-stage install: [install.sh](install.sh) (macOS/Ubuntu) or [install.ps1](install.ps1) (Windows) installs the system packages, then runs [install.py](install.py) (dotfiles, fonts, git repos, Go tools).

**Read [docs/architecture.md](docs/architecture.md) before changing any of the three**, and update it when their behavior changes. It explains how each works and lists the rules they share, such as: every step goes in the step list, every side effect of `install.py` honors `dry_run`, GitHub downloads are checked by sha256, and tokens are never printed.

## Where things live

| Change | Edit |
|---|---|
| macOS packages / casks / fonts | [packages/Brewfile](packages/Brewfile) |
| Ubuntu packages | [packages/apt-packages.txt](packages/apt-packages.txt) (`#` comments allowed) |
| Windows packages | [packages/winget-packages.json](packages/winget-packages.json) (`winget import` format; check IDs with `winget show --id <id> --exact`) |
| What each package is for (printed before an install and by `--list` / `-List`) and its group (`--with` / `--skip` / `--only`) | [packages/catalog.txt](packages/catalog.txt): update it with every change to a package list, `go_tools`, `nerd_fonts` or `git_repos` in `config.yaml`, or a tool the installers fetch themselves ([tests/test_catalog.py](tests/test_catalog.py) fails otherwise); ASCII only. The PowerShell modules (`pwsh:`) are listed only there |
| Opt-in cloud CLIs (`--cloud` / `-Cloud` / `CLOUD=1`) | [packages/Brewfile.cloud](packages/Brewfile.cloud), [packages/apt-cloud-packages.txt](packages/apt-cloud-packages.txt) (+ the apt repos and AWS installer in `install.sh`, and the key AWS signs it with, [packages/aws-cli.asc](packages/aws-cli.asc)), [packages/winget-cloud-packages.json](packages/winget-cloud-packages.json); docs in [docs/configuration.md](docs/configuration.md#optional-cloud-clis) |
| Other opt-in groups (`--with` / `-With`; so far only on macOS: `apps`, `pwsh`) | [packages/Brewfile.optional](packages/Brewfile.optional), and `optional` after the group's title in `catalog.txt`; docs in [docs/macos.md](docs/macos.md#optional-groups) |
| Dotfile links/stubs, git repos to clone, Linux/Windows Nerd Fonts | [config.yaml](config.yaml) (`src` relative to repo, `dst` relative to `base`; optional `os`, `base`, `stub`) |
| `install.py` tests | [tests/](tests/) (pytest; `Installer` takes `home`/`base_dirs`/`ConfigMgr` so tests use `tmp_path`, never the real `$HOME`; symlink tests skip where symlinks need privileges) |
| Shell tests | [tests/test_shell.py](tests/test_shell.py) (dotfile smoke tests in clean `bash --norc` (also `-i`) / `zsh -f` with a temp `$HOME`, plus unit tests of the `source`d `install.sh` functions; skipped when the shell is missing and on Windows) |
| PowerShell tests | [tests/test_powershell.py](tests/test_powershell.py) (`profile.ps1` smoke tests with `pwsh -NoProfile` and a temp `USERPROFILE`, plus unit tests of the dot-sourced `install.ps1`; skipped without `pwsh`, so `make check` on a machine without it does not run them; on macOS pinned to one xdist worker by the scheduler in [tests/conftest.py](tests/conftest.py) (pytest 9.2 broke xdist's `xdist_group` mark) because concurrent pwsh startups crash there, and `run_pwsh` retries a pwsh that still dies from a signal; `run_pwsh` shares one module analysis cache per worker instead of rebuilding it under each test's home, and it opts out of pwsh telemetry) |
| Package catalog tests | [tests/test_catalog.py](tests/test_catalog.py) (every installed package is described exactly once, and fits 80 columns; the core group has what the installers need) |
| Config file parse checks | [tests/test_assets.py](tests/test_assets.py) (`gitconfig` via `git config --list`, `starship.toml` via `tomllib`, `tmux.conf` via `tmux source-file -n`, `vimrc.vim` loaded by vim and nvim with a stub vim-plug; skipped when the tool is missing) |
| PowerShell lint rules | [PSScriptAnalyzerSettings.psd1](PSScriptAnalyzerSettings.psd1) |
| Line endings | [.gitattributes](.gitattributes) (LF everywhere) |
| Python deps (including the shellcheck, shfmt and actionlint dev tools the Makefile runs), ruff config | [pyproject.toml](pyproject.toml) (`uv` project, `package = false`) |
| Python interpreter version | [.python-version](.python-version) – single source of truth; `install.sh` and `install.ps1` call `uv python install --default`, CI a bare `uv python install`, all without a version. Bump `requires-python` in [pyproject.toml](pyproject.toml) only if the floor changes. |
| Go version | Go's official toolchain (`GOTOOLCHAIN=auto`, per-project `go.mod` `go`/`toolchain` lines). Only a bootstrap `go` is installed; no gvm/goenv. |
| Go tools (`go install`) | `go_tools` in [config.yaml](config.yaml) |
| CLI tool usage docs | [docs/cli-tools.md](docs/cli-tools.md) – update when tool integrations in `common.sh`, `bashrc.sh`, `zshrc.zsh` or `profile.ps1` change |
| User docs | [README.md](README.md) is only the entry page; per-OS guides [docs/macos.md](docs/macos.md), [docs/ubuntu.md](docs/ubuntu.md), [docs/windows.md](docs/windows.md); shared [docs/configuration.md](docs/configuration.md), [docs/shell.md](docs/shell.md), [docs/development.md](docs/development.md), [docs/architecture.md](docs/architecture.md), [docs/troubleshooting.md](docs/troubleshooting.md); the make target table in development.md must list every `.PHONY` target in order (a test compares them) |
| What a plain re-run and `--upgrade` update | The Updating table in [docs/configuration.md](docs/configuration.md#updating) is the only user-facing list; other docs, `make help` and `install.sh --help` link there instead of repeating it ([docs/architecture.md](docs/architecture.md) covers the mechanism) |
| Shell formatting style | [.editorconfig](.editorconfig) (read by shfmt) |
| Shared bash+zsh env | [assets/shell/common.sh](assets/shell/common.sh) |
| PowerShell 7 env (Windows) | [assets/shell/profile.ps1](assets/shell/profile.ps1) – mirror `common.sh` changes here when they apply to Windows |
| Prompt (zsh + bash) | [assets/starship/starship.toml](assets/starship/starship.toml) |
| bash / zsh specific | [bashrc.sh](assets/shell/bashrc.sh), [bash_profile.sh](assets/shell/bash_profile.sh), [zshrc.zsh](assets/shell/zshrc.zsh) |
| vim + nvim (shared config, vim-plug) | [assets/editor/vimrc.vim](assets/editor/vimrc.vim) |
| git | [assets/git/gitconfig](assets/git/gitconfig) |
| tmux (must work on tmux 3.4, Ubuntu 24.04) | [assets/tmux/tmux.conf](assets/tmux/tmux.conf) |
| Agent instructions (all tools) | this file, [AGENTS.md](AGENTS.md) |
| Tool-specific agent config | [CLAUDE.md](CLAUDE.md) + [.claude/settings.json](.claude/settings.json) + [.claude/skills/](.claude/skills/) (Claude Code), [.vscode/settings.json](.vscode/settings.json) (Copilot in VS Code) |

Untracked, per-machine files (never commit their contents): `~/.shell_local` / `~/.shell_local.ps1` on Windows (e.g. `USE_CORP_PROXY=1`, `CORP_PROXY_URL`, `CORP_NO_PROXY`), `~/.gitconfig.local` (git `[user]`), `~/.config/app-env-installer/groups` (the package groups chosen in the installer's menu).

## Critical gotchas

- `~/.assets` is a symlink to this repo's `assets/`, and most dotfiles in `$HOME` are symlinks into it. **Editing or deleting files under `assets/` immediately affects the user's live shell/git/vim.** Never leave them missing or broken. Installers (e.g. Docker Desktop) may append machine-specific lines to `~/.bash_profile`/`~/.zshrc` through these symlinks; never commit them (revert, or move them to `~/.shell_local`).
- `common.sh` is sourced by **both bash and zsh**: keep it POSIX-ish/bash+zsh compatible and **never print output** (it breaks scp and the prompt). It also runs for non-interactive shells (`scp`, `ssh host cmd`), so keep it cheap. `profile.ps1` must not print either, and guards optional tools with `Test-Command`.
- Every new PowerShell window waits for `profile.ps1`. Keep `Get-Command`, `Get-Module -ListAvailable` and `Import-Module` out of what runs at load time (each costs up to 0.4 s): `Test-Command` is a plain file lookup, PSReadLine is already loaded in an interactive session, and PSFzf loads on the first `Ctrl-T` / `Ctrl-R`.
- `~/.shell_local` (`~/.shell_local.ps1`) is sourced first, so it can only provide inputs such as the proxy flags, not override what `common.sh` (`profile.ps1`) sets later.
- `common.sh` leaves `alias_setting` defined on purpose: `bashrc.sh` unsets it, `zshrc.zsh` re-runs it after oh-my-zsh and then unsets it (a test checks).
- On Windows, dotfiles are stubs pointing at absolute repo paths (no `~/.assets`); moving the repo means re-running `install.py`. Never add a Windows dotfile entry without `stub` – symlinks need Developer Mode or admin.
- `install.ps1` must stay ASCII and Windows PowerShell 5.1 compatible (5.1 reads BOM-less files as ANSI; no `??`, ternaries or `&&`).
- Shell integrations for optional tools (eza, fd, bat, delta, zsh plugins, oh-my-zsh itself) must be guarded (`command -v` in bash/`common.sh`, `$+commands` or a file test in zsh, `Test-Command` in PowerShell) so a missing tool never errors or prints.
- Never set `core.pager` / `interactive.diffFilter` to delta in `gitconfig`; `common.sh` sets `GIT_PAGER` only when delta exists.
- Use `${HOMEBREW_PREFIX}` (set by `brew_env`) instead of hardcoded `/usr/local` or `/opt/homebrew`.
- Do not hardcode user names, home paths, emails, or proxy addresses.
- When adding a dotfile, update both `config.yaml` and the "Dotfiles Linked" table in [docs/configuration.md](docs/configuration.md) (including its OS column; a test compares them).

## Commands

```bash
make list        # packages and what each is for (install.sh --list); installs nothing
make sync        # uv sync
make lint        # ruff check + ruff format --check
make format      # ruff check --fix + ruff format
make test        # pytest (tests/, parallel via pytest-xdist): install.py on a temp $HOME with subprocess/network blocked; shell dotfiles in clean bash/zsh (syntax, no output); install.sh / install.ps1 functions
make shellcheck  # shellcheck (dev dependency in uv.lock)
make shfmt       # shfmt -d (dev dependency in uv.lock, style from .editorconfig); make format-shell to fix
make actionlint  # actionlint on .github/workflows (dev dependency in uv.lock)
make pslint      # PSScriptAnalyzer on install.ps1 + profile.ps1 (needs pwsh + module)
make check       # lint + test + shellcheck + shfmt + actionlint + install.py -a -y --dry-run (Windows: + pslint)
```

On Windows the Makefile runs recipes in `pwsh` (`ifeq ($(OS),Windows_NT)`); target descriptions use `##` (all), `##u` (Unix only) or `##w` (Windows only) so `make help` lists each target once.

Safe testing of `install.py` without touching the real home:

```bash
T=$(mktemp -d) && HOME=$T uv run install.py -d -y && ls -la $T; rm -rf $T
```

Never run `install.sh`, `install.ps1`, `make install`, `make upgrade`, `make go_upgrade` or `make cloud_upgrade` for testing (they use sudo, brew/apt/winget, and chsh).

## Conventions

- Docs and code comments in English; comments only for non-obvious intent, kept as short as the reason allows.
- Python ≥ 3.14 (Dependabot supports up to 3.14), ruff rules `E,F,I,B,UP,SIM`, line length 100.
- Bash dotfiles (`*.sh`) start with a `# shellcheck shell=bash` directive (shellcheck does not read zsh, so `zshrc.zsh` is not linted).
- New `install.py` behavior gets a test in [tests/test_install.py](tests/test_install.py); side effects must be covered by `test_dry_run_changes_nothing`.
- CI:
  - [ci.yml](.github/workflows/ci.yml) runs ruff, pytest and the dry run on ubuntu + macos + windows; shellcheck, shfmt and actionlint on ubuntu only, PSScriptAnalyzer on windows only.
  - The real installs run only in [install-ubuntu.yml](.github/workflows/install-ubuntu.yml), [install-macos.yml](.github/workflows/install-macos.yml) and [install-windows.yml](.github/workflows/install-windows.yml):
    - All three start with a dry run and write a log of the upgrade run.
    - install-ubuntu: `install.sh --cloud`, then `--upgrade --cloud`, `make go_upgrade cloud_upgrade` and `make check`, in Ubuntu 24.04 and 26.04 containers on x64 and arm64 runners.
    - install-macos: `install.sh --with cloud,apps,pwsh`, then the same with `--upgrade` and `make go_upgrade cloud_upgrade`, on a macOS runner.
    - install-windows: `install.ps1 -Cloud`, then `-Upgrade -Cloud`, `make go_upgrade cloud_upgrade` (with an older gcloud put back first, which it must upgrade) and `make check`, on a Windows runner.
  - They run weekly, and on push to `master` / PRs only when their `paths` filters match. Keep each workflow's `paths: &paths` list (reused by `pull_request` through the anchor) in sync with the files that affect installation or its Verify step; files that only affect tests or linting stay out, since ci.yml checks them on every push.
  - Their `cancel-in-progress` applies to pull requests only, so a push to `master` never cancels the weekly run. ci.yml cancels any older run of the same ref, `workflow_dispatch` ones too.
  - Actions are pinned by commit SHA with a version comment.
- Commit messages (all agents): follow [.github/instructions/copilot-commit-message-instructions.md](.github/instructions/copilot-commit-message-instructions.md).

## Committing and pull requests

For every agent that commits, pushes or opens a pull request here:

1. Check `git status` and the diff first. Revert or flag machine-specific lines that installers appended under `assets/shell/` (see Critical gotchas), and ask before including untracked files.
2. Run `make check` and note what it skipped: without `pwsh`, the PowerShell tests and pslint do not run, so a `.ps1` change is verified only by CI.
3. Route: use a branch and a pull request when the diff touches a file in an install workflow's `paths` list, or something `make check` could not verify; otherwise ask whether to push straight to `master` or branch first. Name branches `<type>/<short-desc>` after the commit type, e.g. `fix/winget-skip-message`.
4. Stage the intended files by path (no `git add -A`) and commit following the commit message instructions. Propose splitting a diff that spans unrelated scopes. `git add -p` is interactive and unavailable: split at file boundaries, and stage part of a file by applying a trimmed `git diff <file>` patch with `git apply --cached`. When one line holds changes for two commits, stage an intermediate version without touching the working tree (files under `assets/` are live dotfiles): write it to a temp file, then `git update-index --cacheinfo <mode>,$(git hash-object -w <temp-file>),<path>`, with the mode from `git ls-files -s <path>`. After a split, run `make check` on each new commit in a temporary `git worktree` before pushing.
5. A pull request's test plan lists what step 2 skipped.
6. A branch push starts no workflow runs; the pull request does (`pull_request`), and so does a push to `master` (ci.yml always, the install workflows when their `paths` match; install-ubuntu can take 30 min). Find a `master` push's runs with `gh run list --commit <sha>`, and a pull request's checks with a plain `gh pr checks <number>`, retrying for ~30s until they appear (a fresh push has none yet). After `gh pr checks <number> --watch`, read the result from a plain `gh pr checks <number>`; watch's redrawn output can keep stale rows. Read every row, not just the exit code: a cancelled check (e.g. GitHub had no runner for it) is listed as `fail`, but the exit code is still 0. On failure, show `gh run view <id> --log-failed`.
7. Merge only after the user confirms, with a merge commit pinned to the head whose checks passed: `gh pr merge <number> --merge --delete-branch --match-head-commit <sha>`.
