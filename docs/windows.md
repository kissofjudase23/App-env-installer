# Windows (native PowerShell 7)

[← README](../README.md)

For a Linux environment on Windows, use [WSL2](ubuntu.md#wsl2) instead; it follows the Ubuntu guide.

## Prerequisites

Windows 10/11 with `winget` ("App Installer", preinstalled on Windows 11) and `git` to clone this repo (`winget install Git.Git`). No admin rights or Developer Mode are required, though some winget installers ask for UAC consent. Python (the version pinned in [.python-version](../.python-version)) is installed by `uv`.

## Installation

```powershell
git clone https://github.com/kissofjudase23/App-env-installer.git
cd App-env-installer
powershell -ExecutionPolicy Bypass -File .\install.ps1                   # first run; later: make install
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Upgrade          # also upgrade what is installed (make upgrade)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -List             # only show the packages and what each is for
powershell -ExecutionPolicy Bypass -File .\install.ps1 -DryRun           # also show the steps, but change nothing
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Skip ai,fonts    # leave out groups of packages
```

`-Upgrade` also upgrades what is already installed ([what each run updates](configuration.md#updating)), with four exceptions:

- **PowerShell 7** is skipped while any `pwsh` window is open, because its installer cannot replace a running `pwsh`. Close them and run `winget upgrade Microsoft.PowerShell` from `cmd` or Windows PowerShell.
- **Windows Terminal** is skipped while it runs, because its upgrade would close the terminal the installer runs in. On Windows 11 the Microsoft Store updates it; elsewhere close it and run `winget upgrade Microsoft.WindowsTerminal` from Windows PowerShell.
- **Claude Code** is skipped while the `claude` that winget installed runs, because Windows locks its exe. Close every session and run `winget upgrade Anthropic.ClaudeCode`.
- **GitHub Copilot CLI** is never upgraded: `copilot` updates itself in place, after which winget refuses to replace the "modified" portable package (`winget list` keeps showing the version first installed).

With `-Cloud` (or `make cloud_upgrade`), **gcloud** is upgraded by its own updater, `gcloud components update`, because winget cannot tell that it is outdated. When there is an update, Windows asks for administrator rights and the update runs in a new window. A gcloud that you installed outside Program Files is upgraded without administrator rights.

Without options, it first asks which groups of packages to install ([details](configuration.md#choosing-groups)). Behind a shared office NAT, set a [GitHub API token](configuration.md#github-api-token) to avoid the anonymous rate limit.

`install.ps1` runs on the built-in Windows PowerShell 5.1 and will:
1. Run `winget import` for Go and uv from [packages/winget-packages.json](../packages/winget-packages.json).
2. Run `uv python install --default` (new PowerShell 7 windows get `python` from uv through `~/.local/bin`, ahead of the Microsoft Store placeholder) and start `go install` of the Go tools in the background (`uv run --locked --no-dev install.py -t -y`, only the runtime dependencies).
3. Meanwhile, run `install.py -d -y`, which writes the `~/.gitconfig`, PowerShell `$PROFILE` and Neovim `init.vim` stubs (see [Dotfiles Linked](configuration.md#dotfiles-linked)) and creates `~/.gitconfig.local`.
4. Run `winget import` for the other packages, install the PSScriptAnalyzer (for `make pslint`) and PSFzf PowerShell modules for the current user, and run `install.py -f -g -y`, which installs the Meslo and Mononoki Nerd Fonts for the current user (`%LOCALAPPDATA%\Microsoft\Windows\Fonts`); then wait for the Go tools.

An existing `~/.gitconfig` is backed up as `~/.gitconfig.bak.<timestamp>`; move your `[user]` section from it into `~/.gitconfig.local`.

Dotfiles are stub files pointing at absolute paths in this repo, so moving the repo means re-running `install.ps1` (or `uv run install.py`).

## What Gets Installed

[packages/winget-packages.json](../packages/winget-packages.json): Git, PowerShell 7, Windows Terminal (preinstalled on Windows 11; Windows 10 gets it here), GNU make, uv, Go, Neovim, starship, fzf, fd, bat, delta, eza, zoxide, ripgrep, gh, lazygit, jq, yq, hyperfine, OpenSSL, shfmt, shellcheck, actionlint, Claude Code (`claude`), GitHub Copilot CLI (`copilot`). Vim is not installed or configured on Windows.

Neovim reads the shared [vimrc.vim](../assets/editor/vimrc.vim) through `%LOCALAPPDATA%\nvim\init.vim`. The first launch installs vim-plug and the plugins, as on the other systems ([details](shell.md)). `t<Enter>` opens a `pwsh` terminal, and `:!` runs in `cmd.exe`, Neovim's default on Windows.

zoxide works in PowerShell 7: `profile.ps1` sets up `z` / `j` (and `zi` / `ji`) when it is installed.

Network tools: `curl.exe` ships with Windows 10+ (PowerShell 7 has no `curl` alias, so `curl` runs it). `openssl` comes from the OpenSSL Light package; `profile.ps1` adds `C:\Program Files\OpenSSL-Win64\bin` to `PATH` if the installer did not. There is no maintained winget package for `nc` or `dig`; use the built-in equivalents:

```powershell
Test-NetConnection example.com -Port 443   # nc -vz example.com 443
Resolve-DnsName example.com                # dig example.com
Resolve-DnsName example.com -Type MX -Server 1.1.1.1
```

Optional: `install.ps1 -Cloud` (or `make install CLOUD=1`) also installs `aws`, `az`, `gcloud` and `terraform` from [packages/winget-cloud-packages.json](../packages/winget-cloud-packages.json) ([details](configuration.md#optional-cloud-clis)). `profile.ps1` sets up Tab completion for `aws`, `az` and `terraform`.

To add a package, add its ID (check with `winget show --id <id> --exact`) to winget-packages.json, describe it in [catalog.txt](configuration.md#package-list) and re-run `install.ps1`.

## Shell

PowerShell 7 loads [profile.ps1](../assets/shell/profile.ps1) through its `$PROFILE` stub. It mirrors `common.sh`: the same eza/bat aliases (as functions), `vi`/`vim`/`vimdiff` and `EDITOR` for Neovim, fzf with fd/bat, `GIT_PAGER=delta`, zoxide (`z`, `j`), starship, PSReadLine history prediction, and PSFzf's `Ctrl-T` / `Ctrl-R` when installed. starship reads [starship.toml](../assets/starship/starship.toml) through `STARSHIP_CONFIG`, set by `profile.ps1`.

Machine-specific settings, such as a corporate proxy, go in `~/.shell_local.ps1` (untracked), which `profile.ps1` dot-sources; see [configuration.md](configuration.md#machine-specific-settings).

## Windows Terminal

- `install.ps1` installs Windows Terminal where it is missing (Windows 10).
- **Font**: the native Windows install puts the Nerd Fonts in place; Settings → Profiles → Defaults → Appearance → Font face → *MesloLGS Nerd Font*. Without a Nerd Font the prompt falls back to Cascadia, which has the powerline arrows but shows `�` for the OS logo and other icons. A font set on a single profile overrides Defaults.
- **Default profile**: Settings → Startup → Default profile → PowerShell (7, not Windows PowerShell)
- [Color schemes for Windows Terminal](https://github.com/mbadolato/iTerm2-Color-Schemes/tree/master/windowsterminal)

## Next steps

- Set your git identity in `~/.gitconfig.local` ([configuration.md](configuration.md#git-identity)).
- Open a new PowerShell 7 window so the profile loads.
