# Configuration

[← README](../README.md)

## `config.yaml`

[config.yaml](../config.yaml) drives `install.py`:

| Key          | Description                                                  |
| ------------ | ------------------------------------------------------------ |
| `git_repos`  | Repositories to clone (oh-my-zsh)                            |
| `dotfiles`   | Files in `assets/` to link into `$HOME`                      |
| `nerd_fonts` | Nerd Fonts release archives installed on Linux and Windows (Meslo, Mononoki) |
| `go_tools`   | Packages installed with `go install` (gopls, goimports, dlv) |

`dotfiles` and `git_repos` entries take `src` and `dst` plus optional keys:

| Key    | Description                                                                                  |
| ------ | -------------------------------------------------------------------------------------------- |
| `name` | A label for readers; `install.py` ignores it                                                 |
| `os`   | Subset of `[darwin, linux, windows]` the entry applies to; all when omitted                  |
| `base` | `home` (default), `documents` (the Windows Documents folder) or `local_app_data` (`%LOCALAPPDATA%`); `dst` is relative to it |
| `stub` | Dotfiles only: `gitconfig`, `powershell` or `vim` writes a file that includes `src` instead of a symlink |
| `depth` | `git_repos` only: a positive integer N makes a shallow clone of the last N commits (oh-my-zsh uses 1, like its own installer) |

Any other key is rejected, so a typo such as `oss:` fails before anything is installed.

OS packages live in [packages/](../packages): [Brewfile](../packages/Brewfile) (macOS), [apt-packages.txt](../packages/apt-packages.txt) (Ubuntu), [winget-packages.json](../packages/winget-packages.json) (Windows). To install only some of them on one machine, [choose groups](#choosing-groups) instead of editing these files.

## Dotfiles Linked

On macOS and Linux, symlinks are created from this repo into `$HOME`. On Windows, `install.py` writes small **stub files** instead, which include the repo file (gitconfig `[include]`, PowerShell dot-source, Vimscript `source`), so no Developer Mode or admin rights are needed and edits in the repo still apply immediately. `Documents/` is the Windows Documents folder (follows OneDrive redirection).

| Source                          | Target                                                   | OS            |
| ------------------------------- | -------------------------------------------------------- | ------------- |
| `assets/editor/vimrc.vim`       | `~/.vimrc`                                               | darwin, linux |
| `assets/editor/vimrc.vim`       | `~/.config/nvim/init.vim`                                | darwin, linux |
| `assets/editor/vimrc.vim`       | `%LOCALAPPDATA%/nvim/init.vim`                           | windows       |
| `assets/shell/bash_profile.sh`  | `~/.bash_profile`                                        | darwin, linux |
| `assets/shell/bashrc.sh`        | `~/.bashrc`                                              | darwin, linux |
| `assets/shell/zshrc.zsh`        | `~/.zshrc`                                               | darwin, linux |
| `assets/starship/starship.toml` | `~/.config/starship.toml`                                | darwin, linux |
| `assets/git/gitconfig`          | `~/.gitconfig`                                           | darwin, linux |
| `assets/git/gitconfig`          | `~/.gitconfig`                                           | windows       |
| `assets/shell/profile.ps1`      | `Documents/PowerShell/Microsoft.PowerShell_profile.ps1` | windows       |
| `assets/tmux/tmux.conf`         | `~/.tmux.conf`                                           | darwin, linux |
| `assets/tig/tigrc`              | `~/.tigrc`                                               | darwin, linux |
| `assets/`                       | `~/.assets`                                              | darwin, linux |

On Windows, starship reads `assets/starship/starship.toml` through `STARSHIP_CONFIG`, set by `profile.ps1`.

## Manual `install.py` usage

```bash
uv run install.py --help
uv run install.py                 # link dotfiles (default)
uv run install.py -g              # only clone git repositories
uv run install.py -f              # only install fonts (Linux, Windows)
uv run install.py -t              # only install Go tools (go install)
uv run install.py -a              # all actions
uv run install.py -a --dry-run    # print what would happen
uv run install.py -a -y           # skip confirmation prompts
uv run install.py -a --upgrade    # also update outdated Go tools and Nerd Fonts
```

Run these from inside the repo, where `uv` finds the project and its dependencies; `install.py` itself resolves every path from its own location, so the working directory does not change what it links. Each `go_tools` entry needs a version (`@latest` or `@v1.2.3`), because `go install` outside a Go module requires one. Go tools and fonts that are already installed are skipped unless you pass `--upgrade` ([details](#updating)); it does not change how dotfiles are linked or repos cloned, so without `-f`, `-t` or `-a` it prints a warning. `bash install.sh --upgrade` and `install.ps1 -Upgrade` pass it through.

## Package list

Before their steps, `install.sh` and `install.ps1` print the packages they cover, grouped, with the installed version and what each is for; `+` marks those that are not installed yet. To see only that list, without installing anything:

```bash
bash install.sh --list              # or: make list
bash install.sh --list --cloud      # with the cloud CLIs; or: make list CLOUD=1
```

On Windows, use `install.ps1 -List` (`-List -Cloud`) or the same `make` commands. After the steps, a run also lists what it installed and which versions it upgraded.

"Installed" means by the package manager of that OS (`brew`, `apt`, `winget`), `go install`, or the installers themselves. On macOS, Claude Desktop, iTerm2 and Docker Desktop also count when you installed them by hand; `install.sh` then [skips them](macos.md#apps-you-installed-by-hand).

The groups and descriptions come from [packages/catalog.txt](../packages/catalog.txt). When you add a package to a package file or `config.yaml`, or remove one, change its line in `catalog.txt` too; a test fails when the two differ.

## Dry run and log

`--dry-run` (`-DryRun`) prints the package list, the steps of the run and what `install.py` would do about the dotfiles, git repos, fonts and Go tools, and changes nothing. Before the first install, the `install.py` part is missing: it needs the Python that the installer sets up.

`--log FILE` (`-Log file`) also adds the output to a file:

```bash
bash install.sh --upgrade --dry-run
bash install.sh --upgrade --log ~/install.log
```

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Upgrade -DryRun
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Upgrade -Log "$HOME\install.log"
```

In a run with a log, Homebrew, winget and the other tools do not write to the terminal themselves, so they show no colors and less progress. The log contains paths with your user name, and on Windows also the name of the computer: check it before you share it.

## Choosing groups

On a terminal, `bash install.sh` (Windows: `install.ps1`) without options first asks which groups of packages to install:

```text
    Groups to install (+ is not installed yet, core is always included):

        [x] core    git, uv, jq
      1 [x] shell   dotfiles, zsh, oh-my-zsh, bash-completion, starship, tmux,
                    direnv
      2 [x] search  fd, ripgrep, fzf, zoxide, eza, bat, tree
      ...
     10 [ ] cloud   +aws, +az, +gcloud, +terraform
     11 [ ] apps    +iTerm2, +Docker Desktop
     12 [ ] pwsh    +PowerShell 7

    Type numbers to switch groups, l to list the packages or q to quit.
    Press Enter to install:
```

Later runs, upgrades included, use the same groups: `~/.config/app-env-installer/groups` keeps how they differ from the default ones. Run the installer without options to change them, or delete that file to go back to the default groups. Any option skips the question, e.g. `-y` (`-Yes`), and so does a run in CI or without a terminal.

To choose for one run only, pass the names of the groups:

```bash
bash install.sh --skip ai,fonts          # everything but these
bash install.sh --with apps              # these optional ones too
bash install.sh --only git,search        # only these
bash install.sh --upgrade --only go      # with --upgrade, also upgrade them
```

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Skip ai,fonts
powershell -ExecutionPolicy Bypass -File .\install.ps1 -With cloud
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Only git,search
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Upgrade -Only go
```

- Add `--list` (`-List`) to see what a choice covers without installing it.
- `core` has the tools the installers and `make` targets need. It cannot be skipped, and `--only` adds what is missing of it.
- `shell` includes the dotfiles, oh-my-zsh and, on macOS and Ubuntu, making zsh the login shell. `go` includes the Go tools.
- `cloud` ([details](#optional-cloud-clis)) and, on macOS, `apps` and `pwsh` ([details](macos.md#optional-groups)) are only installed on request: in the menu, with `--with` or with `--only`. `--cloud` is short for `--with cloud`.
- Leaving a group out never uninstalls it.

## Optional cloud CLIs

`aws`, `az`, `gcloud` and `terraform` take about 1–1.5 GB together, so the installers add them only on request (`--cloud` is the same as `--with cloud`, and `--only cloud` installs nothing else):

```bash
bash install.sh --cloud              # or: make install CLOUD=1
bash install.sh --upgrade --cloud    # or: make upgrade CLOUD=1
```

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Cloud             # or: make install CLOUD=1
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Upgrade -Cloud    # or: make upgrade CLOUD=1
```

| OS | Where they come from |
| --- | --- |
| macOS | [packages/Brewfile.cloud](../packages/Brewfile.cloud); `terraform` from HashiCorp's `hashicorp/tap`, since homebrew/core no longer ships it |
| Ubuntu | [packages/apt-cloud-packages.txt](../packages/apt-cloud-packages.txt), from the Microsoft (`az`), Google (`gcloud`) and HashiCorp (`terraform`) apt repos; while a vendor has not published the running Ubuntu release yet, `install.sh` uses its `noble` (24.04) suite. `aws` comes from AWS's official installer, into `/usr/local/aws-cli` (linked as `/usr/local/bin/aws`), after a check of its PGP signature |
| Windows | [packages/winget-cloud-packages.json](../packages/winget-cloud-packages.json) |

The flag counts for one run: a later `--upgrade` (`-Upgrade`) without `--cloud` (`-Cloud`) leaves the cloud CLIs as they are, unless you chose `cloud` in the [menu](#choosing-groups), which is remembered. `make cloud_upgrade` upgrades only them ([details](#upgrading-only-go-or-only-the-cloud-clis)). Tab completion and the starship Terraform segment work whenever the tools are on `PATH`, however they were installed ([cli-tools.md](cli-tools.md#cloud-clis)).

## Updating

Dotfiles are symlinks (stubs on Windows) into this repo, so after a `git pull` new shells pick up changed dotfiles right away. Re-run the installer (`bash install.sh`, or `install.ps1` on Windows) when the pull changes `config.yaml` or `packages/`; everything already in place is skipped.

A plain re-run only installs what is missing; `--upgrade` (`-Upgrade` on Windows) also upgrades what is already installed:

| Component | Plain re-run | With `--upgrade` |
| --- | --- | --- |
| Brewfile packages (macOS) | Installs missing ones | Runs `brew update`, then upgrades outdated ones, except Copilot CLI, which updates itself, and [apps you installed by hand](macos.md#apps-you-installed-by-hand) |
| apt packages (Ubuntu) | `apt-get update`, then installs missing ones | Also upgrades the listed ones |
| winget packages (Windows) | Installs missing ones | Also upgrades installed ones, except GitHub Copilot CLI and, while they run, PowerShell 7, Windows Terminal and Claude Code ([why](windows.md#installation)) |
| uv (Ubuntu) | Installs it if missing | `uv self update` (only the copy the uv installer put in `~/.local/bin`) |
| fzf, eza, delta, starship, yq, lazygit, actionlint, Copilot CLI, Neovim (Ubuntu) | Installs eza, delta, starship, yq, lazygit, actionlint and Copilot CLI when missing from `/usr/local/bin` (an older copy elsewhere, e.g. from apt, does not count), and fzf and Neovim when the copy on `PATH` is missing or older than 0.63 / 0.11 | Installs the latest GitHub release of each, unless the installed copy's `--version` already reports it |
| Go in `/usr/local/go` (Ubuntu) | Installs it if `go` is missing or older than 1.21 | Same, because projects get newer Go versions through `GOTOOLCHAIN`; `make go_upgrade` ([below](#upgrading-only-go-or-only-the-cloud-clis)) replaces it with the latest release |
| Go tools | Installs those missing from the Go bin directory (`go env GOBIN`, or `bin` under the first `GOPATH` entry; default `~/go/bin`) | Also rebuilds installed ones whose module is older than the version in `config.yaml` (e.g. `@latest`, looked up with one `go list -m`) or that an older Go built; up-to-date ones are skipped |
| Cloud CLIs, only with `--cloud` (`-Cloud`) ([details](#optional-cloud-clis)) | Installs missing ones; on Ubuntu, the AWS CLI when `/usr/local/bin/aws` is missing | Also upgrades them; on Ubuntu, reinstalls the latest AWS CLI; on Windows, `gcloud` upgrades [through its own updater](windows.md#installation) |
| Nerd Fonts (Linux, Windows) | Installs missing ones | Replaces a font when the latest release differs from the one recorded in its `.release` file |
| Dotfiles | Links missing ones, replaces stale links and stubs | Same |

### Upgrading only Go or only the cloud CLIs

These run just that part of `--upgrade`, without going through all the other packages first ([`--only`](#choosing-groups) does the same for any group):

| Command | What it does | Runs |
| --- | --- | --- |
| `make go_upgrade` | Upgrades Go (on Ubuntu, replaces `/usr/local/go` with the latest release from go.dev), then rebuilds the outdated Go tools | `bash install.sh --upgrade --only go`, `install.ps1 -Upgrade -Only go` |
| `make cloud_upgrade` | Upgrades `aws`, `az`, `gcloud` and `terraform`, and installs those that are missing | `bash install.sh --upgrade --only cloud`, `install.ps1 -Upgrade -Only cloud` |

### What you update yourself

None of these commands updates the following:

| Component | How |
| --- | --- |
| oh-my-zsh | `omz update` (oh-my-zsh also offers updates by itself every couple of weeks) |
| Vim / Neovim plugins | `:PlugUpdate`, and `:PlugUpgrade` for vim-plug itself; after a pull that changes the plugin list, `:PlugInstall` adds new plugins and `:PlugClean` removes dropped ones |
| Python patch releases | `uv python upgrade` |
| PSFzf, PSScriptAnalyzer (Windows) | `Update-PSResource PSFzf, PSScriptAnalyzer` in `pwsh` |

## GitHub API token

GitHub's API allows 60 anonymous requests per hour per IP, which a shared office NAT can exhaust. If `GITHUB_TOKEN` or `GH_TOKEN` is set, `install.sh` and `install.py` send it to `api.github.com` only (never to download hosts), e.g. `GH_TOKEN=$(gh auth token) bash install.sh`. On Ubuntu, `install.sh --upgrade` also passes it to `uv self update` as `UV_GITHUB_TOKEN`, the only variable uv reads a token from.

## Moving the repo

Symlinks (macOS, Linux) and stubs (Windows) point at absolute paths in this repo. After moving or renaming the clone, the old links break and new shells start without these settings. Re-run `uv run install.py` from the new location: it replaces stale symlinks without creating backups. A stub is a regular file, so on Windows each old stub is backed up as `<file>.bak.<timestamp>` before the new one is written; delete those backups once the new stubs work.

## Undo / uninstall

1. Remove the links or stubs listed under [Dotfiles Linked](#dotfiles-linked) (`rm ~/.zshrc ~/.assets ...`; on Windows, the `~/.gitconfig`, PowerShell `$PROFILE` and `%LOCALAPPDATA%\nvim\init.vim` stubs). `~/.gitconfig.local` holds your git identity; delete it only if you no longer need it.
2. Restore any backups: `install.py` renamed each file it replaced to `<file>.bak.<YYYYmmddHHMMSS>`, e.g. `mv ~/.zshrc.bak.20260101120000 ~/.zshrc`.
3. Switch the login shell back if you like: `chsh -s /bin/zsh` (the macOS default) or `chsh -s /bin/bash` (the Ubuntu default).
4. Packages stay installed; remove them with `brew uninstall`, `apt remove` or `winget uninstall`. Everything else the installers put in place:

| OS | What | Remove with |
| --- | --- | --- |
| All | The [groups you chose](#choosing-groups) | `rm -r ~/.config/app-env-installer` |
| macOS, Linux | oh-my-zsh | `rm -rf ~/.oh-my-zsh` |
| All | Vim / Neovim plugins and Vim's undo history | `rm -rf ~/.vim` (Neovim's copy of vim-plug lives in `stdpath('data')/site/autoload`) |
| All | Go tools | Delete them from `$(go env GOPATH)/bin` |
| All | Python installed by uv | `uv python uninstall --all` |
| Linux | Nerd Fonts | `rm -rf ~/.local/share/fonts/NerdFonts && fc-cache -f` |
| Ubuntu | GitHub-release tools, and the `fd` / `bat` links to `fdfind` / `batcat` | `sudo rm /usr/local/bin/{fzf,eza,delta,starship,yq,lazygit,actionlint,copilot,nvim,fd,bat}` and `sudo rm -rf /opt/nvim` |
| Ubuntu | Go bootstrap | `sudo rm -rf /usr/local/go` |
| Ubuntu | gh and Claude Code apt repositories | `sudo rm /etc/apt/sources.list.d/{github-cli,claude-code}.list /etc/apt/keyrings/{githubcli-archive-keyring.gpg,claude-code.asc}` |
| Ubuntu | Cloud CLI apt repositories (`--cloud`) | `sudo rm /etc/apt/sources.list.d/{azure-cli,google-cloud-sdk,hashicorp}.list /etc/apt/keyrings/{microsoft,cloud.google,hashicorp}.asc` |
| Ubuntu | AWS CLI (`--cloud`) | `sudo rm -rf /usr/local/aws-cli /usr/local/bin/aws /usr/local/bin/aws_completer` |
| macOS | HashiCorp tap (`--cloud`) | `brew untap hashicorp/tap`, after `brew uninstall terraform` |
| Ubuntu | uv | `rm ~/.local/bin/uv ~/.local/bin/uvx` |
| macOS, Ubuntu | zsh in `/etc/shells` | `sudoedit /etc/shells`, only if you also remove zsh |
| Windows | Nerd Fonts | Delete `%LOCALAPPDATA%\Microsoft\Windows\Fonts\NerdFonts` and the matching values under `HKCU\Software\Microsoft\Windows NT\CurrentVersion\Fonts` |
| Windows | PowerShell modules | `Uninstall-PSResource PSFzf, PSScriptAnalyzer` in `pwsh` |

## Machine-specific settings

`assets/shell/common.sh` sources `~/.shell_local` (untracked) if it exists. Use it for per-machine settings, e.g. a corporate proxy:

```bash
# ~/.shell_local
export USE_CORP_PROXY=1
export CORP_PROXY_URL="http://proxy.example.com:8080"
export CORP_NO_PROXY=".corp.example.com,10.0.0.0/8"   # optional: hosts that bypass the proxy
```

The proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`, in both upper and lower case) are only set when `USE_CORP_PROXY=1` and `CORP_PROXY_URL` is non-empty. `NO_PROXY` is `127.0.0.1,localhost`, followed by `CORP_NO_PROXY` when set. Tools differ in which entries they understand: a leading-dot domain works almost everywhere, CIDR ranges only in some tools.

On Windows, `profile.ps1` dot-sources `~/.shell_local.ps1` instead:

```powershell
# ~/.shell_local.ps1
$env:USE_CORP_PROXY = '1'
$env:CORP_PROXY_URL = 'http://proxy.example.com:8080'
$env:CORP_NO_PROXY = '.corp.example.com'
```

Both files are loaded first, before `common.sh` or `profile.ps1` sets anything else. They can provide inputs such as the proxy settings above, but cannot override what is set later (`EDITOR`, `LANG`, `GIT_PAGER`, the aliases).

## Git identity

`gitconfig` does not contain a user. Set it in `~/.gitconfig.local` (created by the installer, included by `~/.gitconfig`):

```ini
[user]
    name = Your Name
    email = you@example.com
```
