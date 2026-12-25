# macOS

[← README](../README.md)

## Prerequisites

`curl` and `bash` (preinstalled) and `git`, which comes with the Xcode Command Line Tools: on a fresh Mac the first `git` call offers to install them (or run `xcode-select --install`). Homebrew is installed by `install.sh` if missing.
Python (the version pinned in [.python-version](../.python-version)) is installed by `uv`; no
system Python is required.

## Installation

```bash
git clone https://github.com/kissofjudase23/App-env-installer.git
cd App-env-installer
bash install.sh                     # or: make install
bash install.sh --list              # only show the packages and what each is for
bash install.sh --dry-run           # also show the steps, but change nothing
bash install.sh --skip ai,fonts     # leave out groups of packages
bash install.sh --help
```

Without options, it first asks which groups of packages to install ([details](configuration.md#choosing-groups)). Behind a shared office NAT, set a [GitHub API token](configuration.md#github-api-token) to avoid the anonymous rate limit.

`install.sh` will:
1. Install Homebrew (if missing), then Go, uv and zsh from the [Brewfile](../packages/Brewfile).
2. Add Homebrew's `zsh` to `/etc/shells` if needed and switch your login shell to it (`sudo chsh`), also when it is the system `/bin/zsh`. This is where it may ask for your password.
3. Run `uv python install --default` (version read from [.python-version](../.python-version); new shells get `python3` from uv through `~/.local/bin`) and start building the Go tools in the background (`uv run --locked --no-dev install.py -t -y`; only the runtime dependencies, the dev tools follow with the first `make` target that needs them).
4. Meanwhile, run `install.py -d -g -y` ([what it does](../README.md#how-it-works)), then `brew bundle` with the rest of the Brewfile (includes Nerd Fonts), and wait for the Go tools.

Both stages are idempotent and can be re-run safely. See [configuration.md](configuration.md) for what gets linked and how to run `install.py` by hand.

## What Gets Installed

See [packages/Brewfile](../packages/Brewfile): formulae, `claude` (Claude Desktop), `claude-code@latest` (Claude Code from its latest channel, which gets new releases before `claude-code`; `install.sh` replaces an installed `claude-code` cask, since the two conflict), `copilot-cli`, Meslo/Mononoki Nerd Fonts. Go is the Homebrew `go` formula (see [shell.md](shell.md#go)).

`curl`, `openssl` (LibreSSL), `nc` and `dig` ship with macOS, so they are not in the Brewfile (Homebrew's `curl` is keg-only and would not be on `PATH`). Usage: [cli-tools.md](cli-tools.md#network-tools).

To add a package, edit the Brewfile, describe it in [catalog.txt](configuration.md#package-list) and re-run `bash install.sh`, which only installs what is missing; `bash install.sh --upgrade` (or `make upgrade`) also upgrades what is already installed ([what each run updates](configuration.md#updating)).

## Optional groups

These are off until you choose them in the menu or with `--with`, e.g. `bash install.sh --with apps,pwsh` ([choosing groups](configuration.md#choosing-groups)). They install in the same `brew bundle` run as the Brewfile.

| Group | What | From |
| --- | --- | --- |
| `cloud` | `aws`, `az`, `gcloud` and `terraform` ([details](configuration.md#optional-cloud-clis)) | [packages/Brewfile.cloud](../packages/Brewfile.cloud) |
| `apps` | iTerm2 ([settings](#iterm2)) and Docker Desktop | [packages/Brewfile.optional](../packages/Brewfile.optional) |
| `pwsh` | PowerShell 7, for this repo's [PowerShell tests](development.md) | [packages/Brewfile.optional](../packages/Brewfile.optional) |

- `--upgrade` quits a running iTerm2 or Docker Desktop that came from brew and has a new version, and opens it again afterwards; your containers stop with it. An iTerm2 that runs the installer stays open, unless it does so inside tmux (the tmux session goes on).
- Docker Desktop puts its commands into `/usr/local`, so brew may ask for your password.
- On an Intel Mac, brew has no prebuilt PowerShell and compiles it.

## Apps you installed by hand

When Claude Desktop, iTerm2 or Docker Desktop is already in `/Applications` and did not come from brew, `install.sh` skips it, also with `--upgrade`, and says so:

```text
    Skipped, because these apps were installed by hand, not by Homebrew:
      Docker Desktop 4.95.0     /Applications/Docker.app
    install.sh does not change or upgrade them; update them in the app itself.
```

brew could take such an app over, but there is little to gain, since all three update themselves, and it fails when brew has to fix permissions inside the app while macOS does not let the terminal change other apps ([details](troubleshooting.md#macos-operation-not-permitted-while-brew-changes-an-app)).

## iTerm2

To install it with brew, choose the [`apps` group](#optional-groups).

- **Font**: Preferences → Profiles → Text → Font → *MesloLGS Nerd Font*
- **Clipboard**: tick Preferences → General → Selection → *Applications in terminal may access clipboard*, so text copied in tmux (`y` in copy mode, or a mouse selection) reaches the macOS clipboard.
- **Transparency**: if Profiles → Window → Transparency is above 0, also tick *Keep background colors opaque*, otherwise the starship blocks look darker than their arrow edges.
- **Color schemes** (bundled in [assets/iterm2_themes/](../assets/iterm2_themes)):
  - Tomorrow Night, Tomorrow Night Blue, Tomorrow Night Bright, Tomorrow Night Burns, Tomorrow Night Eighties
  - Import via: Preferences → Profiles → Colors → Color Presets → Import
- More themes: [iTerm2-Color-Schemes](https://github.com/mbadolato/iTerm2-Color-Schemes)

> Note: Homebrew has no formula for `.itermcolors` files — they must be imported through iTerm2.

## Next steps

- Set your git identity in `~/.gitconfig.local` ([configuration.md](configuration.md#git-identity)).
- Restart the terminal so zsh and the starship prompt load ([shell.md](shell.md)).
