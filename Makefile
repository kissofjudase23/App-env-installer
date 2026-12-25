

.PHONY: help list install upgrade go_upgrade cloud_upgrade sync lint format test shellcheck shfmt format-shell actionlint pslint check

.DEFAULT_GOAL := help

SHELL_SCRIPTS := install.sh assets/shell/common.sh assets/shell/bashrc.sh assets/shell/bash_profile.sh
PS_SCRIPTS := install.ps1 assets/shell/profile.ps1
# make install CLOUD=1 / make upgrade CLOUD=1 also install the cloud CLIs (aws, az, gcloud, terraform);
# make list CLOUD=1 shows them too
CLOUD ?=
PSLINT := $$r = foreach ($$f in "$(PS_SCRIPTS)".Split(" ")) { Invoke-ScriptAnalyzer -Settings PSScriptAnalyzerSettings.psd1 -Path $$f }; $$r; exit [int][bool]$$r

# Windows has no sh/grep/awk by default: recipes run in PowerShell 7 there.
# Target descriptions: `##` everywhere, `##u` Unix only, `##w` Windows only (shown by help).
ifeq ($(OS),Windows_NT)
SHELL := pwsh.exe
.SHELLFLAGS := -NoProfile -NonInteractive -Command

help: ##w Show available targets and their descriptions (default target)
	@Select-String -Path $(firstword $(MAKEFILE_LIST)) -Pattern '^([a-zA-Z_-]+):.*##w? (.*)' | ForEach-Object { '  {0,-13} {1}' -f $$_.Matches[0].Groups[1].Value, $$_.Matches[0].Groups[2].Value }

list: ##w Show every package and what it is for, without installing anything (install.ps1 -List); CLOUD=1 adds the cloud CLIs
	powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -List $(if $(filter 1,$(CLOUD)),-Cloud)

install: ##w Full bootstrap: winget packages, Python via uv (.python-version), install.py -a -y (modifies $HOME); CLOUD=1 adds the cloud CLIs
	powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 $(if $(filter 1,$(CLOUD)),-Cloud)

upgrade: ##w Like install, but also upgrade what is already installed (install.ps1 -Upgrade; see docs/configuration.md#updating)
	powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Upgrade $(if $(filter 1,$(CLOUD)),-Cloud)

go_upgrade: ##w Upgrade only Go, then the Go tools (install.ps1 -Upgrade -Only Go)
	powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Upgrade -Only Go

cloud_upgrade: ##w Upgrade only the cloud CLIs (aws, az, gcloud, terraform), installing missing ones (install.ps1 -Upgrade -Only Cloud)
	powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -Upgrade -Only Cloud
else
help: ##u Show available targets and their descriptions (default target)
	@grep -E '^[a-zA-Z_-]+:.*##u? ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*##u? "}; {printf "  \033[36m%-13s\033[0m %s\n", $$1, $$2}'

list: ##u Show every package and what it is for, without installing anything (bash install.sh --list); CLOUD=1 adds the cloud CLIs
	bash install.sh --list $(if $(filter 1,$(CLOUD)),--cloud)

install: ##u Full bootstrap: OS packages (brew/apt), Python via uv (.python-version), install.py -a -y, chsh to zsh (uses sudo, modifies $HOME); CLOUD=1 adds the cloud CLIs
	bash install.sh $(if $(filter 1,$(CLOUD)),--cloud)

upgrade: ##u Like install, but also upgrade what is already installed (bash install.sh --upgrade; see docs/configuration.md#updating)
	bash install.sh --upgrade $(if $(filter 1,$(CLOUD)),--cloud)

go_upgrade: ##u Upgrade only Go, then the Go tools (bash install.sh --upgrade --only go)
	bash install.sh --upgrade --only go

cloud_upgrade: ##u Upgrade only the cloud CLIs (aws, az, gcloud, terraform), installing missing ones (bash install.sh --upgrade --only cloud)
	bash install.sh --upgrade --only cloud
endif

sync: ## Create/update .venv with Python deps pinned in uv.lock (uv sync)
	uv sync

lint: ## Check Python lint and formatting with ruff, without modifying files (same as CI)
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-fix ruff lint issues and reformat Python code in place
	uv run ruff check --fix .
	uv run ruff format .

test: ## Run pytest: install.py unit tests and shell/PowerShell dotfile smoke tests (temp $HOME, no side effects)
	uv run pytest

shellcheck: ## Run shellcheck on install.sh and bash dotfiles (pinned in uv.lock)
	uv run shellcheck $(SHELL_SCRIPTS)

shfmt: ## Check shell formatting with shfmt (pinned in uv.lock, style from .editorconfig), without modifying files
	uv run shfmt -d $(SHELL_SCRIPTS)

format-shell: ## Reformat shell scripts in place with shfmt
	uv run shfmt -w $(SHELL_SCRIPTS)

actionlint: ## Lint GitHub Actions workflows with actionlint (pinned in uv.lock)
	uv run actionlint

ifeq ($(OS),Windows_NT)
pslint: ##w Run PSScriptAnalyzer on install.ps1 and profile.ps1 (installed by install.ps1)
	$(PSLINT)

check: lint test pslint shellcheck shfmt actionlint ##w Pre-commit gate: lint + test + pslint + shellcheck + shfmt + actionlint + install.py -a -y --dry-run (no changes made)
	uv run install.py -a -y --dry-run
else
pslint: ##u Run PSScriptAnalyzer on install.ps1 and profile.ps1 (requires pwsh and the PSScriptAnalyzer module)
	pwsh -NoProfile -NonInteractive -Command '$(PSLINT)'

check: lint test shellcheck shfmt actionlint ##u Pre-commit gate: lint + test + shellcheck + shfmt + actionlint + install.py -a -y --dry-run (no changes made)
	uv run install.py -a -y --dry-run
endif
