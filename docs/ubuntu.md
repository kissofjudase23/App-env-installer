# Ubuntu (24.04, 26.04) and WSL2

[← README](../README.md)

## Prerequisites

Ubuntu 24.04 or 26.04 (`install.sh` refuses older releases; both are tested in CI, on x64 and arm64), with
`git`, `curl`, `bash` and `sudo` (for apt installs and `/etc/shells`). Python (the version
pinned in [.python-version](../.python-version)) is installed by `uv`; no system Python is
required.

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
1. Add the apt repos of gh and Claude Code, install [apt-packages.txt](../packages/apt-packages.txt) and `uv` into `~/.local/bin` (without letting its installer edit your shell rc files), add `zsh` to `/etc/shells` if needed and switch your login shell to it (`sudo chsh`), link `fdfind`/`batcat` as `fd`/`bat`, and install the latest stable Go from [go.dev](https://go.dev/dl/) into `/usr/local/go` if `go` is missing or older than 1.21.
2. Run `uv python install --default` (version read from [.python-version](../.python-version); new shells get `python3` from uv through `~/.local/bin`) and start building the Go tools in the background (`uv run --locked --no-dev install.py -t -y`; only the runtime dependencies, the dev tools follow with the first `make` target that needs them).
3. Meanwhile, run `install.py -d -g -y` ([what it does](../README.md#how-it-works)), install the GitHub-release tools (fzf, eza, delta, starship, yq, lazygit, actionlint, copilot, neovim) and the fonts (`install.py -f -y`, into `~/.local/share/fonts/NerdFonts/`), and wait for the Go tools.

Both stages are idempotent and can be re-run safely. See [configuration.md](configuration.md) for what gets linked and how to run `install.py` by hand.

## What Gets Installed

See [packages/apt-packages.txt](../packages/apt-packages.txt), which includes `make` for the [make targets](development.md). `gh` comes from the official cli.github.com apt repo, `claude` (Claude Code) from the latest channel of Anthropic's, and `uv` from its install script. `fzf`, `neovim` (≥ 0.11, in `/opt/nvim`), `eza`, `delta`, `starship`, `yq`, `lazygit`, `actionlint` and `copilot` (GitHub Copilot CLI) come from their GitHub releases, verified by sha256, because apt lacks them or ships versions that are too old (its `yq` is a different tool). `fdfind`/`batcat` are linked as `fd`/`bat`. A Claude Code that its own installer put into `~/.local/bin` stays first on `PATH`: remove that copy, or [leave out](configuration.md#choosing-groups) the `ai` group.

Network tools: `curl`, `openssl`, `nc` (`netcat-openbsd`) and `dig` (`bind9-dnsutils`); usage in [cli-tools.md](cli-tools.md#network-tools).

Optional: `bash install.sh --cloud` (or `make install CLOUD=1`) also installs `az`, `gcloud` and `terraform` from the vendors' apt repos and `aws` from AWS's installer ([details](configuration.md#optional-cloud-clis)).

To add a package, edit apt-packages.txt, describe it in [catalog.txt](configuration.md#package-list) and re-run `bash install.sh`, which only installs what is missing; `bash install.sh --upgrade` (or `make upgrade`) also upgrades what is already installed ([what each run updates](configuration.md#updating), including when a GitHub-release tool counts as installed).

## WSL2

Ubuntu on WSL2 is a regular Ubuntu install, so the steps above apply unchanged:

```powershell
wsl --install -d Ubuntu-26.04   # or Ubuntu-24.04; `wsl --list --online` shows the names
```

Then, inside Ubuntu, clone the repo into the Linux file system (e.g. `~/App-env-installer`, not under `/mnt/c`, which is slow and has no Unix permissions) and run `bash install.sh`. `install.py` detects WSL and skips the Linux font install, because Windows Terminal renders with fonts installed on the Windows side (run the native [Windows install](windows.md), or `uv run install.py -f` on Windows, to get them).

## Next steps

- Set your git identity in `~/.gitconfig.local` ([configuration.md](configuration.md#git-identity)).
- Restart the terminal so zsh and the starship prompt load ([shell.md](shell.md)); use a Nerd Font (*MesloLGS Nerd Font*) in your terminal emulator.
