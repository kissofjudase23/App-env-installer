# App-env-installer

[![CI](https://github.com/kissofjudase23/App-env-installer/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/ci.yml)
[![Install (Ubuntu)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/install-ubuntu.yml/badge.svg?branch=master)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/install-ubuntu.yml)
[![Install (macOS)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/install-macos.yml/badge.svg?branch=master)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/install-macos.yml)
[![Install (Windows)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/install-windows.yml/badge.svg?branch=master)](https://github.com/kissofjudase23/App-env-installer/actions/workflows/install-windows.yml)

Automated development environment setup for **macOS**, **Ubuntu** and **Windows** (native PowerShell, or Ubuntu on WSL2). Installs CLI tools, links dotfiles, clones supporting git repos (oh-my-zsh), and configures shell/editor/terminal.

## Pick your OS

| OS | Guide | Installer | Packages |
| --- | --- | --- | --- |
| macOS | [docs/macos.md](docs/macos.md) | `bash install.sh` | [packages/Brewfile](packages/Brewfile) |
| Ubuntu 24.04 / 26.04, WSL2 | [docs/ubuntu.md](docs/ubuntu.md) | `bash install.sh` | [packages/apt-packages.txt](packages/apt-packages.txt) |
| Windows 10 / 11 | [docs/windows.md](docs/windows.md) | `install.ps1` | [packages/winget-packages.json](packages/winget-packages.json) |

## Quick start

macOS / Ubuntu / WSL2:

```bash
git clone https://github.com/kissofjudase23/App-env-installer.git
cd App-env-installer
bash install.sh
```

Windows:

```powershell
git clone https://github.com/kissofjudase23/App-env-installer.git
cd App-env-installer
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

It first asks which groups of packages to install; press Enter for the default ones. `--skip ai,fonts` and `--only git,search` choose them on the command line, and `-y` (`-Yes`) skips the question ([details](docs/configuration.md#choosing-groups)). To see every package and what it is for without installing anything, run `bash install.sh --list` (Windows: `install.ps1 -List`); `--dry-run` (`-DryRun`) also shows the steps ([details](docs/configuration.md#dry-run-and-log)).

## How it works

1. **`install.sh`** (macOS/Ubuntu) or **`install.ps1`** (Windows) installs the OS packages from [packages/](packages), including Go (on Ubuntu, `install.sh` bootstraps Go from [go.dev](https://go.dev/dl/) instead), installs Python (version from [.python-version](.python-version)) and dependencies with [`uv`](https://github.com/astral-sh/uv), then runs `install.py`. Go and uv install first, so `install.py` can link the dotfiles and build the Go tools in the background while the other packages install. On macOS/Ubuntu it also switches the default shell to `zsh`.
2. **`install.py`** reads [config.yaml](config.yaml) and:
   - links dotfiles from [assets/](assets) into `$HOME` (symlinks on macOS/Linux, stub files on Windows); anything already there is backed up as `<file>.bak.<timestamp>`,
   - creates `~/.gitconfig.local` if missing,
   - installs the Meslo and Mononoki Nerd Fonts from the official release, sha256-verified (Linux and Windows; macOS gets them from the Brewfile),
   - clones oh-my-zsh (macOS, Linux),
   - installs the Go tools with `go install`, side by side (tools already in the Go bin directory, by default `~/go/bin`, are skipped).

Opt-in: the `aws`, `az`, `gcloud` and `terraform` CLIs with `--cloud` (`-Cloud` on Windows) ([details](docs/configuration.md#optional-cloud-clis)), and on macOS iTerm2, Docker Desktop and PowerShell 7 with `--with apps,pwsh` ([details](docs/macos.md#optional-groups)).

Both stages are idempotent and can be re-run safely: a re-run only installs what is missing, and `--upgrade` (`-Upgrade` on Windows) also upgrades what is already installed ([what each run updates](docs/configuration.md#updating)).

## Documentation

- [Configuration](docs/configuration.md) – `config.yaml`, dotfiles linked, manual `install.py` usage, choosing package groups, updating, uninstalling, per-machine settings, git identity
- [Shell, Go and Editor](docs/shell.md) – zsh/oh-my-zsh, starship, PowerShell profile, Go toolchains, Vim/Neovim
- [CLI tools](docs/cli-tools.md) – eza, fd, bat, ripgrep, fzf, zoxide, delta, jq, gh, network tools
- [Development](docs/development.md) – make targets, tests, CI, measuring performance
- [Architecture](docs/architecture.md) – how `install.sh`, `install.ps1` and `install.py` work inside
- [Troubleshooting](docs/troubleshooting.md) – finding the step that failed, rate limits, missing icons, zsh without oh-my-zsh, a moved repo, unexpected `git status` changes, `chsh`, tmux shell and clipboard, Vim plugin bootstrap, conflicting apt keyrings, slow winget downloads, Windows font upgrades

AI coding agents (Claude Code, GitHub Copilot): project instructions live in [AGENTS.md](AGENTS.md).
