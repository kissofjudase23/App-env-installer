# Development

[← README](../README.md)

This project uses `uv` for Python dependency management.

Run `make` (or `make help`) to list all targets with descriptions. On Windows, `make` (installed by `install.ps1`) runs its recipes in PowerShell 7, and `help`/`list`/`install`/`upgrade`/`go_upgrade`/`cloud_upgrade`/`pslint`/`check` use the Windows variants.

| Target              | Description                                                                                                  |
| ------------------- | ------------------------------------------------------------------------------------------------------------ |
| `make help`         | Default target. Lists all targets and their descriptions.                                                    |
| `make list`         | Shows every package and what it is for, without installing anything ([details](configuration.md#package-list)). `CLOUD=1` adds the cloud CLIs. |
| `make install`      | Full bootstrap via `install.sh` (Windows: `install.ps1`): OS packages, Python (from `.python-version`), `install.py -a -y`, `chsh` to zsh. Uses `sudo` and modifies `$HOME`. On a terminal it first asks [which groups](configuration.md#choosing-groups) to install. `CLOUD=1` adds the [cloud CLIs](configuration.md#optional-cloud-clis) (`--cloud`; Windows: `-Cloud`). |
| `make upgrade`      | Like `install`, plus `--upgrade` (Windows: `-Upgrade`): also upgrades what is already installed ([details](configuration.md#updating)). `CLOUD=1` includes the cloud CLIs. |
| `make go_upgrade`   | Upgrades only Go, then the Go tools ([details](configuration.md#upgrading-only-go-or-only-the-cloud-clis)). |
| `make cloud_upgrade` | Upgrades only the cloud CLIs, and installs missing ones ([details](configuration.md#upgrading-only-go-or-only-the-cloud-clis)). |
| `make sync`         | Creates/updates `.venv` with the Python deps pinned in `uv.lock` (`uv sync`).                                |
| `make lint`         | `ruff check` + `ruff format --check`; reports issues without modifying files (same as CI).                   |
| `make format`       | `ruff check --fix` + `ruff format`; fixes lint issues and reformats Python code in place.                    |
| `make test`         | Runs `pytest` (in parallel via pytest-xdist) against a temporary `$HOME`: `install.py` unit tests; shell smoke tests (syntax; `common.sh`, non-interactive and interactive bash and `zshrc.zsh` must print nothing) and `install.sh` function tests, skipped on Windows; PowerShell smoke tests (`profile.ps1` must print nothing) and `install.ps1` function tests, skipped without `pwsh` (on a Mac: the [`pwsh` group](macos.md#optional-groups)); parse checks of the live `gitconfig`, `starship.toml` and `tmux.conf`, and a load of `vimrc.vim` in vim and nvim with a stub vim-plug (each skipped without its tool). |
| `make shellcheck`   | Runs `shellcheck` on `install.sh`, `common.sh`, `bashrc.sh`, `bash_profile.sh` (a dev dependency pinned in `uv.lock`). |
| `make shfmt`        | Checks shell formatting with `shfmt` (a dev dependency pinned in `uv.lock`; style in `.editorconfig`).      |
| `make format-shell` | Rewrites the shell scripts in place with `shfmt`.                                                            |
| `make actionlint`   | Lints `.github/workflows/*` with [actionlint](https://github.com/rhysd/actionlint) (a dev dependency pinned in `uv.lock`, so no separate install). |
| `make pslint`       | Runs PSScriptAnalyzer on `install.ps1` and `profile.ps1` (settings in `PSScriptAnalyzerSettings.psd1`).      |
| `make check`        | Pre-commit gate: `lint` + `test` + `shellcheck` + `shfmt` + `actionlint` + `install.py -a -y --dry-run` (Windows: plus `pslint`). Makes no changes. |

> Running `make` with no arguments only shows help; use `make install` explicitly to bootstrap.

AI coding agents (Claude Code, GitHub Copilot): project instructions live in [AGENTS.md](../AGENTS.md).

`make shellcheck`, `make shfmt` and `make actionlint` run the versions pinned in `uv.lock`, the same ones CI runs. The `shellcheck` and `shfmt` that the OS packages install are for your editor (e.g. ALE in Vim) and may be older or newer.

To test `install.py` without touching your real home directory:

```bash
T=$(mktemp -d) && HOME=$T uv run install.py -d -y && ls -la $T; rm -rf $T
```

To see which lines of `install.py` the tests miss (pytest-cov is fetched for this run only; it is not a project dependency):

```bash
uv run --with pytest-cov pytest tests/test_install.py --cov=install --cov-branch --cov-report=term-missing
```

Python deps and tool config live in [pyproject.toml](../pyproject.toml); `uv.lock` pins versions.

## Measuring performance

**Installers**: every step prints how long it took (`[3/10] took 1m5s`), and a summary at the end lists them all, also in the logs of the install workflows. The Go tools build in the background until the step *Wait for the Go tools build*; as long as that step has to wait, speeding up the steps before it does not shorten the install. On Windows, `winget --logs` opens the folder with winget's logs, whose timestamps show the time per package.

**Shell startup** on macOS and Linux, as the total of 10 starts (also for `bash`):

```bash
time (for _ in {1..10}; do zsh -i -c exit; done)
```

In PowerShell 7, as the average of 10 starts in ms, first without a profile and then with this repo's (`-Command` does not load PSReadLine, which every interactive window does):

```powershell
foreach ($load in '', ". '$PWD\assets\shell\profile.ps1'") {
    (1..10 | ForEach-Object {
        (Measure-Command { pwsh -NoProfile -NonInteractive -Command "Import-Module PSReadLine; $load" }).TotalMilliseconds
    } | Measure-Object -Average).Average
}
```

## CI

| Workflow | Runs on | Triggers | What it does |
| --- | --- | --- | --- |
| [ci.yml](../.github/workflows/ci.yml) | Ubuntu, macOS, Windows | every push to `master` and PR | ruff, pytest and an `install.py` dry run; shellcheck, shfmt and actionlint on Ubuntu; PSScriptAnalyzer on Windows |
| [install-ubuntu.yml](../.github/workflows/install-ubuntu.yml) | Ubuntu 24.04 and 26.04 containers, on x64 and arm64 runners | weekly, pushes / PRs touching the install path, manual | real `install.sh --cloud`, then `install.sh --upgrade --cloud`, then `make go_upgrade cloud_upgrade`, then checks tools, the login shell, silent dotfiles and an unchanged repo, and runs `make check` |
| [install-macos.yml](../.github/workflows/install-macos.yml) | macOS runner | weekly, pushes / PRs touching the install path, manual | real `install.sh --with cloud,apps,pwsh` (Homebrew and all three Brewfiles), then the same with `--upgrade`, then `make go_upgrade cloud_upgrade`, then checks tools, the login shell, silent dotfiles, an unchanged repo and that an app not installed by brew is left alone (no `make check`) |
| [install-windows.yml](../.github/workflows/install-windows.yml) | Windows runner | weekly, pushes / PRs touching the install path, manual | real `install.ps1 -Cloud` from Windows PowerShell 5.1, then `-Upgrade -Cloud`, then `make go_upgrade cloud_upgrade`, then tool, stub and Neovim plugin checks and `make check` |

Each install workflow lists the files that affect installation once, under `push.paths`, and reuses them for `pull_request` through a YAML anchor. Run one by hand from Actions → *workflow name* → Run workflow.

Actions are pinned by commit SHA with the version in a comment. [Dependabot](../.github/dependabot.yml) bumps those pins and `uv.lock` monthly.
