# App-env-installer – Agent Instructions

Dotfiles + dev-environment bootstrapper for **macOS**, **Ubuntu** and **Windows** (native PowerShell 7; WSL2 is plain Ubuntu and uses `install.sh`).

## Architecture

Two-stage install:

1. [install.sh](install.sh) (macOS/Ubuntu) or [install.ps1](install.ps1) (Windows) – then `install.py`.
   - `install.ps1` (Windows PowerShell 5.1 compatible, `Set-StrictMode` + `$ErrorActionPreference = 'Stop'`, native commands through `Invoke-Native`): `winget import` of [packages/winget-packages.json](packages/winget-packages.json) with `--no-upgrade`, in two steps: first `$GoToolchainIds` (Go and uv; `Install-WingetPackage -Only`, then `Sync-SessionPath`), so `Install-GoTool` can run `uv python install --default`, `uv sync --locked --no-dev --inexact` and start `uv run --locked --no-dev install.py -t -y` in the background (`Start-Process`, output in temp files, process in `$script:GoToolBuild`), then the rest (`-Except`) while the Go tools compile; `-Upgrade` instead imports the file's packages that `Get-WingetUpgradeSkip` names (given that file's IDs, so `-Cloud` prints no skip message twice) with `--no-upgrade` (install only) and the rest without it (install + upgrade), one pass each (`Invoke-WingetImport` imports the IDs it is given, writing a subset file unless that is the whole file). Skipped: `GitHub.Copilot`, whose portable exe updates itself so winget refuses to remove the "modified" package; `Microsoft.PowerShell` while any pwsh runs, since its MSI cannot replace a running pwsh; `Microsoft.WindowsTerminal` while it runs, since its MSIX upgrade would close the terminal the installer runs in. `-Cloud` imports [packages/winget-cloud-packages.json](packages/winget-cloud-packages.json) the same way (`Install-WingetPackage -File`), reloads `PATH` from the registry, installs the PSScriptAnalyzer + PSFzf modules via pwsh, runs `uv run --locked --no-dev install.py -d -f -g -y` (`Invoke-InstallPy`), then `Wait-GoTool` prints the build's output and fails on its exit code (`Main`'s `finally` runs `taskkill /T` on a build that a failed step left running). `-Upgrade` adds `--upgrade` to both install.py runs; runtime deps only, `--inexact` keeps the dev group that arrives with the first `uv run` of a make target. Neovim comes from winget (no vim on Windows). `Get-InstallStep` builds the step list (its actions read `$Upgrade` from `Main`). Runs `Main` only when executed, so tests can dot-source it.
   - `install.sh` (bash, `set -Eeuo pipefail`) – detects OS (Ubuntu 24.04+; `detect_os` refuses older releases), then installs system packages. Without `--upgrade` it only installs what is missing (`brew bundle install --no-upgrade`, `apt-get install --no-upgrade`, like winget's `--no-upgrade`); `--upgrade` runs `brew update` and upgrades them. macOS: installs Homebrew if missing, bundles the `go` and `uv` lines of `packages/Brewfile` first (`install_brew_go_uv_for_darwin`; `--upgrade` runs `brew update` before), then `brew bundle` of the whole `packages/Brewfile`. Ubuntu: adds the gh apt repo, installs the apt packages (`DEBIAN_FRONTEND=noninteractive` through `sudo env`) and uv (its installer runs with `UV_NO_MODIFY_PATH=1`, so it never edits rc files; `--upgrade` runs `uv self update`), links `fdfind`/`batcat` as `fd`/`bat`, bootstraps Go (go.dev tarball → `/usr/local/go` when missing or older than 1.21), and installs fzf (when missing or older than 0.63, which fzf.vim needs), eza, delta, starship (when missing from `RELEASE_BIN_DIR`, `/usr/local/bin`, which wins over apt's older copies on PATH) and Neovim (when missing or older than 0.11 → `/opt/nvim`) from GitHub releases (`--upgrade` reinstalls each unless `release_is_latest` finds that its `--version` already reports the latest release tag). `--cloud` (opt-in) adds aws, az, gcloud and terraform: macOS appends `packages/Brewfile.cloud` to the same `brew bundle --file=-` (one batch, whose downloads run concurrently); Ubuntu adds the Microsoft, Google and HashiCorp apt repos before the one `apt-get update` (`add_cloud_apt_repos`, `add_apt_repo`; `apt_suite` falls back to `noble` while a vendor lacks the running codename), installs `packages/apt-cloud-packages.txt` (`apt_install`), and runs AWS's official installer (`/usr/local/aws-cli`, linked in `RELEASE_BIN_DIR`; HTTPS only, AWS publishes no checksum). `plan_steps` builds the step list. As soon as Go and uv exist (macOS: after the go/uv bundle; Ubuntu: after the Go bootstrap), `start_go_tools` installs Python (version from [.python-version](.python-version)) via `uv`, runs `uv sync --locked --no-dev --inexact` once (so the two install.py runs never sync `.venv` together; runtime deps only, `--inexact` keeps the dev group) and starts `uv run --locked --no-dev install.py -t -y` in the background (`GO_TOOLS_PID`, output in `GO_TOOLS_LOG`), so the Go tools compile while the remaining package steps run. Near the end `run_install_py` runs `install.py -d -f -g -y` and `wait_go_tools` waits for the build, prints its output and fails with its exit code; the `EXIT` trap (`stop_go_tools`) kills a build that a failed step or Ctrl-C left running. Both install.py runs get `--upgrade` with `--upgrade`. Last, `sudo chsh` to zsh when `login_shell` (dscl/getent, not the stale `$SHELL`) differs.
2. [install.py](install.py) (click CLI) – reads [config.yaml](config.yaml) (validated on load: unknown top-level or entry keys, missing dotfile `src`, `dst` outside its base, bad `os`/`base`/`stub`/`depth`, the same `(base, dst)` for overlapping `os`, or a `go_tools` entry without `@version` → `InstallerError`) and, for entries whose `os` includes the current system:
   - `link_dotfiles` – symlinks `assets/*` into `$HOME` (macOS/Linux); entries with `stub` (Windows) get a small file that includes the repo file (`STUBS`: gitconfig `[include]`, PowerShell dot-source, Vimscript `source`), so no symlink privilege is needed. Skips correct links/stubs and replaces other symlinks; backs up anything else (including an outdated stub) to `<dst>.bak.<YYYYmmddHHMMSS>`, which `--dry-run` reports too. `base: documents` resolves the Windows Documents known folder (`windows_documents`, follows OneDrive redirection); `base: local_app_data` is `%LOCALAPPDATA%`.
   - `ensure_gitconfig_local` – creates a commented placeholder `~/.gitconfig.local` (never overwrites).
   - `install_fonts` – `nerd_fonts` archives from the latest ryanoasis/nerd-fonts release (sha256 digest checked, `.ttf` only; the archives download side by side, then install in config order). Linux: `~/.local/share/fonts/NerdFonts/<name>`, then `fc-cache` (skipped on WSL). Windows: `%LOCALAPPDATA%\Microsoft\Windows\Fonts\NerdFonts\<name>`, registered under HKCU (`register_windows_font`; values of files a newer release dropped are removed). macOS fonts come from `packages/Brewfile`. Installed fonts are skipped; with `--upgrade`, a font is replaced only when its `.release` file (`FONT_RELEASE_FILE`) differs from the latest release tag.
   - `clone_git_repos` – skips when `dst/.git` exists; `depth: N` (git_repos only) clones shallow with `--depth N --shallow-submodules`.
   - `install_go_tools` – `go install` (side by side through `run_parallel`, one per CPU, printing each one's output only if it fails) each `go_tools` entry whose binary (`go_tool_binary`) is missing from the Go bin dir (`go_bin_dir`: `go env GOBIN GOPATH`, which also sees `go env -w`; environment variables when `go` is missing); with `--upgrade` also every installed one that is outdated (`_check_go_tools`: `go version -m` of the binary against one `go list -m` call for the non-exact versions such as `@latest`, or built by an older Go than `go env GOVERSION`; unreadable builds are rebuilt, a failed lookup rebuilds all; a dry run checks nothing and lists them all); skips with a warning if `go` is missing.
   - Flags: `-d` (default), `-g`, `-f`, `-t`, `-a`, `-y`, `--upgrade` (affects only `-f`/`-t`; warns without `-f`, `-t` or `-a`), `--dry-run`. Every side effect must honor `dry_run`.
   - All paths resolve from `ROOT = Path(__file__).resolve().parent`; never rely on cwd.

Progress output: `install.sh` (`run_steps "func|Title" ...`), `install.ps1` (`Invoke-Step @{ Title; Action }`) and `install.py` (`run_steps` in `cli`) each build one step list, print it as the plan, then run each step under a `[i/N] Title` heading and name the step on failure. A new step goes into that list, never as a bare call, and the step functions themselves print no headings, only what they do or skip.

For any new GitHub-hosted binary on Ubuntu, reuse `github_release_asset` / `install_github_binary` in `install.sh` (they verify the sha256 digest from the GitHub API); call them directly, not inside `$(...)`, check for the binary in `RELEASE_BIN_DIR` (not `command -v`, which also finds apt's older copies), and guard them with `keep_release` (`keep_installed`, or with `--upgrade` `release_is_latest`) so `--upgrade` works and skips a copy that is already the latest. curl calls take `"${CURL_RETRY[@]}"`, except `curl | sh`, where a retry could append to what the shell already read. GitHub API calls go through `github_api` (shell; `github_latest_release` asks for each repo's latest release once per run) / `fetch` (Python), which add `GITHUB_TOKEN`/`GH_TOKEN` for `api.github.com` only (`uv self update` gets it as `UV_GITHUB_TOKEN`); never print or log the token. `fetch` retries timeouts, network errors and 408/429/5xx like `CURL_RETRY`, but not 403/404. `install.sh` runs `main` only when executed, so tests can `source` it.

## Where things live

| Change | Edit |
|---|---|
| macOS packages / casks / fonts | [packages/Brewfile](packages/Brewfile) |
| Ubuntu packages | [packages/apt-packages.txt](packages/apt-packages.txt) (`#` comments allowed) |
| Windows packages | [packages/winget-packages.json](packages/winget-packages.json) (`winget import` format; check IDs with `winget show --id <id> --exact`) |
| Opt-in cloud CLIs (`--cloud` / `-Cloud` / `CLOUD=1`) | [packages/Brewfile.cloud](packages/Brewfile.cloud), [packages/apt-cloud-packages.txt](packages/apt-cloud-packages.txt) (+ the apt repos and AWS installer in `install.sh`), [packages/winget-cloud-packages.json](packages/winget-cloud-packages.json); docs in [docs/configuration.md](docs/configuration.md#optional-cloud-clis) |
| Dotfile links/stubs, git repos to clone, Linux/Windows Nerd Fonts | [config.yaml](config.yaml) (`src` relative to repo, `dst` relative to `base`; optional `os`, `base`, `stub`) |
| `install.py` tests | [tests/](tests/) (pytest; `Installer` takes `home`/`base_dirs`/`ConfigMgr` so tests use `tmp_path`, never the real `$HOME`; symlink tests skip where symlinks need privileges) |
| Shell tests | [tests/test_shell.py](tests/test_shell.py) (dotfile smoke tests in clean `bash --norc` (also `-i`) / `zsh -f` with a temp `$HOME`, plus unit tests of the `source`d `install.sh` functions; skipped when the shell is missing and on Windows) |
| PowerShell tests | [tests/test_powershell.py](tests/test_powershell.py) (`profile.ps1` smoke tests with `pwsh -NoProfile` and a temp `USERPROFILE`, plus unit tests of the dot-sourced `install.ps1`; skipped without `pwsh`, so `make check` on a machine without it does not run them; on macOS pinned to one xdist worker by the scheduler in [tests/conftest.py](tests/conftest.py) (pytest 9.2 broke xdist's `xdist_group` mark) because concurrent pwsh startups crash there, and `run_pwsh` retries a pwsh that still dies from a signal; outside Windows `run_pwsh` shares one module analysis cache per worker instead of rebuilding it under each test's `HOME`, and it opts out of pwsh telemetry) |
| Config file parse checks | [tests/test_assets.py](tests/test_assets.py) (`gitconfig` via `git config --list`, `starship.toml` via `tomllib`, `tmux.conf` via `tmux source-file -n`, `vimrc.vim` loaded by vim and nvim with a stub vim-plug; skipped when the tool is missing) |
| PowerShell lint rules | [PSScriptAnalyzerSettings.psd1](PSScriptAnalyzerSettings.psd1) |
| Line endings | [.gitattributes](.gitattributes) (LF everywhere) |
| Python deps (including the shellcheck, shfmt and actionlint dev tools the Makefile runs), ruff config | [pyproject.toml](pyproject.toml) (`uv` project, `package = false`) |
| Python interpreter version | [.python-version](.python-version) – single source of truth; `install.sh` and `install.ps1` call `uv python install --default`, CI a bare `uv python install`, all without a version. Bump `requires-python` in [pyproject.toml](pyproject.toml) only if the floor changes. |
| Go version | Go's official toolchain (`GOTOOLCHAIN=auto`, per-project `go.mod` `go`/`toolchain` lines). Only a bootstrap `go` is installed; no gvm/goenv. |
| Go tools (`go install`) | `go_tools` in [config.yaml](config.yaml) |
| CLI tool usage docs | [docs/cli-tools.md](docs/cli-tools.md) – update when tool integrations in `common.sh`, `bashrc.sh`, `zshrc.zsh` or `profile.ps1` change |
| User docs | [README.md](README.md) is only the entry page; per-OS guides [docs/macos.md](docs/macos.md), [docs/ubuntu.md](docs/ubuntu.md), [docs/windows.md](docs/windows.md); shared [docs/configuration.md](docs/configuration.md), [docs/shell.md](docs/shell.md), [docs/development.md](docs/development.md), [docs/troubleshooting.md](docs/troubleshooting.md); the make target table in development.md must list every `.PHONY` target in order (a test compares them) |
| What a plain re-run and `--upgrade` update | The Updating table in [docs/configuration.md](docs/configuration.md#updating) is the only user-facing list; other docs, `make help` and `install.sh --help` link there instead of repeating it (the Architecture section above covers the mechanism) |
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

Untracked, per-machine files (never commit their contents): `~/.shell_local` / `~/.shell_local.ps1` on Windows (e.g. `USE_CORP_PROXY=1`, `CORP_PROXY_URL`, `CORP_NO_PROXY`), `~/.gitconfig.local` (git `[user]`).

## Critical gotchas

- `~/.assets` is a symlink to this repo's `assets/`, and most dotfiles in `$HOME` are symlinks into it. **Editing or deleting files under `assets/` immediately affects the user's live shell/git/vim.** Never leave them missing or broken. Installers (e.g. Docker Desktop) may append machine-specific lines to `~/.bash_profile`/`~/.zshrc` through these symlinks; never commit them (revert, or move them to `~/.shell_local`).
- `common.sh` is sourced by **both bash and zsh**: keep it POSIX-ish/bash+zsh compatible and **never print output** (it breaks scp and the prompt). It also runs for non-interactive shells (`scp`, `ssh host cmd`), so keep it cheap. `profile.ps1` must not print either, and guards optional tools with `Test-Command`.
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

Never run `install.sh`, `install.ps1`, `make install` or `make upgrade` for testing (they use sudo, brew/apt/winget, and chsh).

## Conventions

- Docs and code comments in English; comments only for non-obvious intent, one line.
- Python ≥ 3.14 (Dependabot supports up to 3.14), ruff rules `E,F,I,B,UP,SIM`, line length 100.
- Bash dotfiles (`*.sh`) start with a `# shellcheck shell=bash` directive (shellcheck does not read zsh, so `zshrc.zsh` is not linted).
- New `install.py` behavior gets a test in [tests/test_install.py](tests/test_install.py); side effects must be covered by `test_dry_run_changes_nothing`.
- CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)) runs ruff, pytest, and the dry run on ubuntu + macos + windows; shellcheck, shfmt and actionlint run on ubuntu only, PSScriptAnalyzer on windows only. [install-ubuntu.yml](.github/workflows/install-ubuntu.yml) runs the real `install.sh --cloud` (+ `--upgrade --cloud`, then `make check`) in Ubuntu 24.04 and 26.04 containers on x64 and arm64 runners and [install-windows.yml](.github/workflows/install-windows.yml) the real `install.ps1 -Cloud` (+ `-Upgrade -Cloud`, then `make check`) on a Windows runner, and [install-macos.yml](.github/workflows/install-macos.yml) the real `install.sh --cloud` (+ `--upgrade --cloud`) on a macOS runner – the only places they are executed; all run weekly, and on push to `master` / PRs only when their `paths` filters match, so keep each workflow's `paths: &paths` list (reused by `pull_request` through the anchor) in sync with files that affect installation or its Verify step; files that only affect tests or linting stay out, since ci.yml checks them on every push. `cancel-in-progress` applies to pull requests only, so a push to `master` never cancels the weekly run. Actions are pinned by commit SHA with a version comment.
- Commit messages (all agents): follow [.github/instructions/copilot-commit-message-instructions.md](.github/instructions/copilot-commit-message-instructions.md).

## Committing and pull requests

For every agent that commits, pushes or opens a pull request here:

1. Check `git status` and the diff first. Revert or flag machine-specific lines that installers appended under `assets/shell/` (see Critical gotchas), and ask before including untracked files.
2. Run `make check` and note what it skipped: without `pwsh`, the PowerShell tests and pslint do not run, so a `.ps1` change is verified only by CI.
3. Route: use a branch and a pull request when the diff touches a file in an install workflow's `paths` list, or something `make check` could not verify; otherwise ask whether to push straight to `master` or branch first. Name branches `<type>/<short-desc>` after the commit type, e.g. `fix/winget-skip-message`.
4. Stage the intended files by path (no `git add -A`) and commit following the commit message instructions. Propose splitting a diff that spans unrelated scopes. `git add -p` is interactive and unavailable: split at file boundaries, and stage part of a file by applying a trimmed `git diff <file>` patch with `git apply --cached`. When one line holds changes for two commits, stage an intermediate version without touching the working tree (files under `assets/` are live dotfiles): write it to a temp file, then `git update-index --cacheinfo <mode>,$(git hash-object -w <temp-file>),<path>`, with the mode from `git ls-files -s <path>`. After a split, run `make check` on each new commit in a temporary `git worktree` before pushing.
5. A pull request's test plan lists what step 2 skipped.
6. A branch push starts no workflow runs; the pull request does (`pull_request`), and so does a push to `master` (ci.yml always, the install workflows when their `paths` match; install-ubuntu can take 30 min). Find a `master` push's runs with `gh run list --commit <sha>`, and a pull request's checks with a plain `gh pr checks <number>`, retrying for ~30s until they appear (a fresh push has none yet). After `gh pr checks <number> --watch`, read the result from a plain `gh pr checks <number>`, whose exit code is 0 only when every check passed; watch's redrawn output can keep stale rows. On failure, show `gh run view <id> --log-failed`.
7. Merge only after the user confirms, with a merge commit pinned to the head whose checks passed: `gh pr merge <number> --merge --delete-branch --match-head-commit <sha>`.
