# Architecture

[← README](../README.md)

How the installers work inside, for whoever changes them. What each run installs or updates, for users, is in [configuration.md](configuration.md#updating).

Two-stage install: [install.sh](../install.sh) (macOS/Ubuntu) or [install.ps1](../install.ps1) (Windows) installs the system packages, then runs [install.py](../install.py).

## Stage 1: install.sh and install.ps1

Both scripts:

- Install only what is missing (`brew bundle install --no-upgrade`, `apt-get install --no-upgrade`, `winget import --no-upgrade`). `--upgrade` / `-Upgrade` also upgrades them and passes `--upgrade` to the install.py runs it affects (Go tools and fonts).
- Cover the groups of [packages/catalog.txt](../packages/catalog.txt) that `select_groups` / `Select-Group` picks: all but the `optional` ones and those in `--skip` / `-Skip`, plus those in `--with` / `-With` (`--cloud` / `-Cloud` adds `cloud`), or only those in `--only` / `-Only`. A group without an item for this OS does not exist there.
  - `core` is what the installers need themselves: it cannot be skipped, and `--only` adds what is missing of it.
  - Without options and on a terminal (`menu_wanted` / `Test-Interactive`), a menu (`choose_groups` / `Read-GroupChoice`) lets the user change them. `~/.config/app-env-installer/groups` keeps only how they differ from the default groups (`-ai`, `+cloud`), so a group that the catalog gets later is not left out. Every run without `--only` starts from that file; only the menu writes it.
  - The package steps filter the package lists by the sources of the run's items (`wanted` / `Get-SourceName`), and `plan_steps` / `Get-InstallStep` leave out the steps that have nothing to do.
- Build the Go tools in the background. As soon as Go and uv exist, they run `uv python install --default` and one `uv sync --locked --no-dev --inexact`, then start `uv run --locked --no-dev install.py -t -y`; the remaining package steps run while it compiles. When no other step is left to run (`make go_upgrade`), it builds in the foreground.
  - The single sync keeps install.py runs from syncing `.venv` together. It installs runtime deps only; `--inexact` keeps the dev group that the first `uv run` of a make target adds.
  - Right after that they link the dotfiles (`install.py -d -g`; `-d` on Windows, where Git comes with a later step), so a package that fails does not leave the machine without them.
  - Near the end they install the fonts (`install.py -f`; `-f -g` on Windows; no such step on macOS, whose fonts are in the Brewfile), then wait for the build, print its output and fail with its exit code. A build that a failed step (or Ctrl-C) left running is killed.
- Print the packages of the run before its steps (`show_packages` / `Show-Package`), or only that with `--list` / `-List`. The catalog is plain text because a fresh machine has no Python yet; an item exists on an OS when one of its sources (`brew:`, `apt:`, `winget:`, `go:`, ...) belongs to it. [tests/test_catalog.py](../tests/test_catalog.py) keeps it in step with the package lists and `config.yaml`.
  - The installed versions come from one lookup per package manager (`installed_sources` / `Get-InstalledVersion`), by an item's first source on this OS. They are only shown, so a lookup that fails marks its items as missing instead of stopping the run.
  - A second lookup after the steps tells what the run installed and upgraded (`print_changes` / `Show-Change`).
- With `--dry-run` / `-DryRun`, stop after printing the steps and show what `install.py --dry-run` says about its part of them (`preview_install_py` / `Show-InstallPyPlan`). They call the Python in `.venv` directly, and only when it exists, because `uv run` would create it.
- With `--log` / `-Log`, print without colors and add the output to a file:
  - `install.sh` runs `run_installer` in a pipeline into `tee` and exits with its exit code.
  - `install.ps1` runs `Main` in a PowerShell transcript (`Invoke-Logged`). On a console, a transcript copies the output of native commands from the screen and loses what has scrolled off, so `Invoke-Native` then passes it through PowerShell.
- Run `main` / `Main` only when executed, so tests can `source` / dot-source them.

`install.sh` (bash, `set -Eeuo pipefail`):

- `detect_os` reads `OS_RELEASE` (`/etc/os-release`) and refuses Ubuntu older than 24.04. `plan_steps` builds the step list.
- macOS:
  - Installs Homebrew if missing, then bundles the `go`, `uv` and `zsh` lines of `packages/Brewfile` (`install_brew_basics_for_darwin`; `--upgrade` runs `brew update` first).
  - After starting the Go tools build, bundles the other lines of `packages/Brewfile`, `packages/Brewfile.cloud` and `packages/Brewfile.optional` that are in the run (`wanted_brews`) with one `brew bundle --file=-`: one batch, whose downloads run concurrently. `gcloud-cli` is `greedy: true` there: it is marked as updating itself, and brew otherwise upgrades such a cask only when it is an app, whose version it can read. brew also installs a cask with that option on its own after the batch, so `brew_bundle` drops it without `--upgrade`, where it has no effect. `wanted_brews` leaves out apps that are in `/Applications` without a record in brew's Caskroom (`app_by_hand`). `brew bundle` would adopt them (`--adopt`) and then run `chmod -R` on them, which macOS refuses for a terminal without the App Management permission if there is anything to change, as in Docker Desktop; the failed step would end the run. A new cask that installs an app belongs in `app_by_hand` too.
  - Before that bundle, downloads `claude-code@latest` and uninstalls the `claude-code` cask an older Brewfile installed: it conflicts with `claude-code@latest`, and `brew bundle` would fail.
- Ubuntu, in order:
  - Adds the apt repos of the run, gh's, Claude Code's and with `--cloud` the Microsoft, Google and HashiCorp ones (`add_cloud_apt_repos`, `add_apt_repo`), before the one `apt-get update` (`refresh_apt`). `apt_suite` falls back to `noble` while a vendor lacks the running codename. `--upgrade` downloads the signing keys again, because vendors replace them.
  - Installs the apt packages (`DEBIAN_FRONTEND=noninteractive` through `sudo env`) and uv. The uv installer runs with `UV_NO_MODIFY_PATH=1`, so it never edits rc files; `--upgrade` runs `uv self update` for a uv that has the installer's receipt (`~/.config/uv/uv-receipt.json`).
  - Links `fdfind`/`batcat` as `fd`/`bat`.
  - Bootstraps Go when it is missing or older than 1.21 (the go.dev tarball, sha256-checked, into `/usr/local/go`), then starts the Go tools build. Only `--upgrade --only go` replaces a newer one.
  - Installs GitHub releases into `RELEASE_BIN_DIR` (`/usr/local/bin`, which wins over apt's older copies on PATH): fzf when missing or older than 0.63 (which fzf.vim needs), eza, delta, starship, yq, lazygit, actionlint and Copilot CLI when missing there, and Neovim when missing or older than 0.11 (into `/opt/nvim`).
  - Go and Neovim are directories: `unpack_root` unpacks them under a temporary name and renames that, so an interrupted run never leaves half of one that later runs take for installed.
  - `--upgrade` reinstalls each of those unless `release_is_latest` finds that its `--version` already reports the latest release tag.
  - With `--cloud`: installs `packages/apt-cloud-packages.txt` (`apt_install`) and runs AWS's official installer (`/usr/local/aws-cli`, linked in `RELEASE_BIN_DIR`) once `verify_signature` has checked its PGP signature, as AWS publishes no checksum. [packages/aws-cli.asc](../packages/aws-cli.asc) is the public key from [AWS's install guide](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html). gpgv also accepts it after its expiry date, which AWS keeps extending, so replace the file only when AWS signs with another key.
- The background build is `start_go_tools` (`GO_TOOLS_PID`, output in `GO_TOOLS_LOG`) and `wait_go_tools`; the `EXIT` trap (`on_exit`, which calls `stop_go_tools`) kills a leftover build.
- `sudo chsh` to zsh, when `login_shell` (dscl/getent, not the stale `$SHELL`) differs, runs right after the first package step, which installs zsh: on macOS it can be the first command that needs a password, and nobody should have to wait for that. An account that is not in `/etc/passwd` (LDAP, AD) is skipped, because `chsh` fails for it. A `sudo -v` up front would not help, because brew resets sudo's cached credentials.

`install.ps1` (Windows PowerShell 5.1 compatible, `Set-StrictMode` + `$ErrorActionPreference = 'Stop'`, native commands through `Invoke-Native`). `Get-InstallStep` builds the step list, whose actions get their step as an argument and read `$Upgrade` from `Main`:

- `winget import` runs in two steps, each followed by `Sync-SessionPath`, which reloads `PATH` from the registry and keeps each directory once. `Main` calls it before the first version lookup too, for a window that is older than what an earlier run installed:
  - First `$GoToolchainIds` (Go and uv), so `Install-GoTool` can start the Go tools build (`Start-Process`, output in temp files, process in `$script:GoToolBuild`).
  - Then all other packages of the run while it compiles, the cloud CLIs included.
  - `Invoke-WingetImport` writes the import file: the packages with the given IDs from [packages/winget-packages.json](../packages/winget-packages.json) and [packages/winget-cloud-packages.json](../packages/winget-cloud-packages.json).
- `-Upgrade` imports the packages `Get-WingetUpgradeSkip` names with `--no-upgrade` (install only) and the rest without it (install + upgrade), one pass each.
  - `GitHub.Copilot` is skipped: its portable exe updates itself, so winget refuses to remove the "modified" package.
  - `Google.CloudSDK` is skipped: its installer records no version, so winget never finds it outdated. With `-Upgrade`, `Invoke-GcloudUpdate` runs after the import instead: when `gcloud components list` shows an update, it runs `gcloud components update` on a copy of gcloud's Python, which the update replaces. For a gcloud in Program Files, where winget installs it, that needs an elevated process. This one makes the copy itself, in Program Files too, and unsets the variables that `gcloud.cmd` takes code from, so that other programs of the user cannot change what runs as administrator. A gcloud from elsewhere, which the user can change, is upgraded without elevation.
  - `Microsoft.PowerShell` is skipped while any pwsh runs: its MSI cannot replace a running pwsh.
  - `Microsoft.WindowsTerminal` is skipped while it runs: its MSIX upgrade would close the terminal the installer runs in.
  - `Anthropic.ClaudeCode` is skipped while winget's copy of `claude` runs (told by its path, as Claude Desktop has the same process name): Windows locks the portable exe, and the failed import would end the run.
- Then it installs the PSScriptAnalyzer + PSFzf modules (the catalog's `pwsh:` sources) via pwsh, unless `Get-PwshModuleVersion` finds them where every pwsh window looks, runs install.py for the fonts (`Invoke-InstallPy`) and waits for the build (`Wait-GoTool`). `Main`'s `finally` runs `taskkill /T` on a leftover build.
- Neovim comes from winget (no vim on Windows).

## Stage 2: install.py

[install.py](../install.py) (click CLI) reads [config.yaml](../config.yaml) and acts on the entries whose `os` includes the current system.

- Loading the config raises `InstallerError` for unknown top-level or entry keys, a missing dotfile `src`, a `dst` outside its base, a bad `os`/`base`/`stub`/`depth`, the same `(base, dst)` for overlapping `os`, or a `go_tools` entry without `@version`.
- `link_dotfiles`:
  - Symlinks `assets/*` into `$HOME` (macOS/Linux). Entries with `stub` (Windows) get a small file that includes the repo file (`STUBS`: gitconfig `[include]`, PowerShell dot-source, Vimscript `source`), so no symlink privilege is needed.
  - Skips correct links/stubs and replaces other symlinks, printing where they pointed. Anything else, including an outdated stub, is backed up to `<dst>.bak.<YYYYmmddHHMMSS>`, which `--dry-run` reports too. The new link or stub is created under a temporary name first, so a failure leaves the old dotfile in place.
  - `base: documents` resolves the Windows Documents known folder (`windows_documents`, follows OneDrive redirection); `base: local_app_data` is `%LOCALAPPDATA%`.
- `ensure_gitconfig_local` – creates a commented placeholder `~/.gitconfig.local` (never overwrites).
- `install_fonts` – the `nerd_fonts` archives of the latest ryanoasis/nerd-fonts release (sha256 digest checked, `.ttf` only):
  - Linux: `~/.local/share/fonts/NerdFonts/<name>`, then `fc-cache` (skipped on WSL).
  - Windows: `%LOCALAPPDATA%\Microsoft\Windows\Fonts\NerdFonts\<name>`, registered under HKCU (`register_windows_font`; values of files a newer release dropped are removed).
  - macOS fonts come from `packages/Brewfile`.
  - Installed fonts are skipped; with `--upgrade`, a font is replaced only when its `.release` file (`FONT_RELEASE_FILE`) differs from the latest release tag. That file is written last, so a font without it (or without any `.ttf`) counts as not installed (`font_release`).
- `clone_git_repos` – skips when `dst/.git` exists; `depth: N` (git_repos only) clones shallow with `--depth N --shallow-submodules`.
- `install_go_tools` – `go install` of each `go_tools` entry whose binary (`go_tool_binary`) is missing from the Go bin dir; skips with a warning if `go` is missing.
  - The bin dir (`go_bin_dir`) comes from `go env GOBIN GOPATH`, which also sees `go env -w`, or from environment variables when `go` is missing.
  - Builds run side by side through `run_parallel`, one per CPU, printing each one's output only if it fails.
  - With `--upgrade` it also rebuilds every installed tool that is outdated (`_check_go_tools`): `go version -m` of the binary against one `go list -m` call for the non-exact versions such as `@latest`, or built by an older Go than `go env GOVERSION`.
  - Unreadable builds are rebuilt, a failed lookup rebuilds all, and a dry run checks nothing and lists them all.
- Flags: `-d` (default), `-g`, `-f`, `-t`, `-a`, `-y`, `--upgrade` (affects only `-f`/`-t`; warns without `-f`, `-t` or `-a`), `--dry-run`. Every side effect must honor `dry_run`.
- All paths resolve from `ROOT = Path(__file__).resolve().parent`; never rely on cwd.

## Rules for all three installers

- Progress output: `install.sh` (`run_steps "func|Title" ...`), `install.ps1` (`Invoke-Step @{ Title; Action }`) and `install.py` (`run_steps` in `cli`) each build one step list, print it as the plan, then run each step under a `[i/N] Title` heading and name the step on failure.
  - A new step goes into that list, never as a bare call. The step functions themselves print no headings, only what they do or skip.
  - After each step they print how long it took (`install.py` not in a dry run).
  - `install.sh` and `install.ps1` end with a summary of every step and its time, also when one fails (`print_summary`, from `run_steps` or the `EXIT` trap; `Show-StepSummary`).
- A new GitHub-hosted binary on Ubuntu reuses `github_release_asset` / `install_github_binary` in `install.sh`, which verify the sha256 digest from the GitHub API:
  - Call them directly, not inside `$(...)`.
  - Check for the binary in `RELEASE_BIN_DIR`, not with `command -v`, which also finds apt's older copies.
  - When the archive names it differently, pass that name too (`yq_linux_amd64`).
  - Guard them with `keep_release` (`keep_installed`, or with `--upgrade` `release_is_latest`), so `--upgrade` works and skips a copy that is already the latest.
- curl calls take `"${CURL_OPTS[@]}"` (HTTPS only, also after a redirect, and retries), except `curl | sh`, where a retry could append to what the shell already read; it takes only `--proto '=https'`.
- GitHub API calls go through `github_api` (shell) / `fetch` (Python), which add `GITHUB_TOKEN`/`GH_TOKEN` for `api.github.com` only (`uv self update` gets it as `UV_GITHUB_TOKEN`). Never print or log the token.
  - `github_latest_release` asks for each repo's latest release once per run.
  - `fetch` retries timeouts, network errors and 408/429/5xx like `CURL_OPTS`, but not 403/404.
