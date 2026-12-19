# Shell, Go and Editor

[← README](../README.md)

## Shell Setup

- **zsh** + [oh-my-zsh](https://ohmyz.sh/), with the [starship](https://starship.rs/) prompt (also used by bash).
- oh-my-zsh plugins: `sudo`, `zsh-autosuggestions`, `zsh-syntax-highlighting`, plus `direnv`, `docker`, `docker-compose`, `golang`, `uv`, `gh`, `zoxide`, `tig`, `tmux`, `aws`, `azure` (`az`), `gcloud`, `terraform`, `fzf` when their tool is installed (see [zshrc.zsh](../assets/shell/zshrc.zsh)).
- Bash and zsh share environment settings via [common.sh](../assets/shell/common.sh). Besides `PATH`, the editor and the tool integrations, it sets `LANG` and `LC_ALL` to `C.UTF-8` (Linux; this overrides a locale such as `LC_CTYPE=UTF-8` that macOS ssh clients forward) and `REQUESTS_CA_BUNDLE` to the system CA bundle (Linux), and on macOS `LANG=en_US.UTF-8` and `HOMEBREW_NO_AUTO_UPDATE=1` (`brew install` skips its automatic `brew update`; `install.sh --upgrade` runs it). `~/.shell_local` cannot override these ([why](configuration.md#machine-specific-settings)).
- Windows: PowerShell 7 loads [profile.ps1](../assets/shell/profile.ps1), which mirrors `common.sh`; see [windows.md](windows.md#shell).
- Directory jumping uses [zoxide](https://github.com/ajeetdsouza/zoxide): `z <dir>`, or `j <dir>` (alias kept for autojump habits); `zi` / `ji` pick interactively with fzf.
- `install.sh` switches your login shell with `sudo chsh` to the first `zsh` on `PATH` when the login shell is a different one. On macOS that is Homebrew's zsh, so a login shell of `/bin/zsh` is switched too. Restart your terminal afterwards.
- The prompt is configured in [starship.toml](../assets/starship/starship.toml) (linked to `~/.config/starship.toml`); see the [starship config docs](https://starship.rs/config/).
  - It is the [starship-p10k-rainbow](https://github.com/carlosplanchon/starship-p10k-rainbow) preset with a silver OS icon, the full directory path and a rounded end.
  - Powerlevel10k Rainbow style: one line, ANSI-256 palette. Left: OS · directory · git. Right: exit status, duration, jobs, direnv, language versions and user@host on SSH/root.
  - bash has no right prompt unless [ble.sh](https://github.com/akinomyoga/ble.sh) is installed.
  - Without starship, zsh falls back to the `robbyrussell` theme and bash to a plain prompt.
  - To update it, copy the upstream `starship.toml` over this file, re-apply the local changes noted in its header and bump the commit.
- Recommended font: **MesloLGS Nerd Font** (installed on macOS, Linux and Windows; skipped on WSL, which uses the Windows fonts); the prompt icons need a Nerd Font.

Usage of eza, fd, bat, gh and the network tools, and how the shell wires them together: [cli-tools.md](cli-tools.md). Per-machine settings (proxy) and git identity: [configuration.md](configuration.md#machine-specific-settings).

## Go

Go versions are managed by Go's official [toolchain mechanism](https://go.dev/doc/toolchain) (Go ≥ 1.21); no version manager (gvm/goenv) is used.

- A single bootstrap `go` is installed: `brew "go"` on macOS, the official tarball in `/usr/local/go` on Ubuntu, winget `GoLang.Go` on Windows.
- `GOTOOLCHAIN` is left at its default `auto`: inside a module, the `go` / `toolchain` lines of `go.mod` select the version, and newer toolchains are downloaded on demand into the module cache.
- Pin a project: `go get go@1.23.0` (minimum version) or `go get toolchain@go1.23.4` (preferred toolchain).
- Global override: `go env -w GOTOOLCHAIN=go1.23.4+auto` (undo with `go env -u GOTOOLCHAIN`).
- Run a one-off version: `GOTOOLCHAIN=go1.22.0 go version`.
- `GOBIN`, or `bin` under the first `GOPATH` entry (default `~/go/bin`), where `go install` puts binaries, is added to `PATH` by [common.sh](../assets/shell/common.sh) (`profile.ps1` on Windows); the starship prompt shows the Go version inside Go projects.

## Editor

Neovim and Vim share the same config (`assets/editor/vimrc.vim`), linked to `~/.vimrc` and `~/.config/nvim/init.vim` on macOS and Linux. Windows installs Neovim only, loading the config through a stub at `%LOCALAPPDATA%\nvim\init.vim`.

Vim plugins are managed by [vim-plug](https://github.com/junegunn/vim-plug), which bootstraps itself and installs plugins on first launch. Included plugins: molokai (Vim colorscheme), kanagawa.nvim (Neovim colorscheme, needs a truecolor terminal), NERDTree, ALE, vim-easy-align, fzf.vim, vim-go.

Go: on Neovim ≥ 0.11, `gopls` runs through the native LSP client (with staticcheck); on Vim and older Neovim, vim-go uses `gopls` as its metalinter. fzf.vim (needs fzf ≥ 0.63) lists files with `fd` (`FZF_DEFAULT_COMMAND`), searches contents with `ripgrep` and previews with `bat`.

Keys: `Ctrl-h/j/k/l` move between splits, `[e` / `]e` jump between ALE problems, `F5` toggles NERDTree, `Ctrl-p` picks a file (`:Files`), `Ctrl-f` starts a ripgrep search (`:Rg`; also `:Buffers`, `:History`), `Space` toggles a fold, `ga` starts EasyAlign (e.g. `gaip=`), and `F4` strips trailing whitespace. In Neovim, `t<Enter>` opens a terminal split (zsh, `pwsh` on Windows) and `Esc` leaves terminal mode. Undo history persists across sessions (Vim: `~/.vim/undo`, Neovim: its state dir). Search is case-insensitive unless the pattern has capitals.

To manage plugins later (`:PlugClean` removes plugins dropped from the vimrc):

```vim
:PlugInstall
:PlugUpdate
:PlugClean
```
