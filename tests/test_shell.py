import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

# Git Bash on Windows is not a target: these dotfiles are linked on macOS and Linux only
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="bash/zsh dotfiles are Unix-only")

ROOT = Path(__file__).resolve().parent.parent
SHELL_DIR = ROOT / "assets/shell"
COMMON = SHELL_DIR / "common.sh"
INSTALL_SH = ROOT / "install.sh"
PROXY = "http://proxy.example.com:8080"

# Clean shells: no system or user rc files, only what the test sources
SHELLS = {"bash": ["bash", "--noprofile", "--norc", "-c"], "zsh": ["zsh", "-f", "-c"]}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    (path / ".assets").symlink_to(ROOT / "assets")
    rc_files = {".bashrc": "bashrc.sh", ".bash_profile": "bash_profile.sh", ".zshrc": "zshrc.zsh"}
    for name, src in rc_files.items():
        (path / name).symlink_to(SHELL_DIR / src)
    return path


def run_shell(
    shell: str,
    script: str,
    home: Path,
    *args: str,
    env: dict[str, str] | None = None,
    interactive: bool = False,
) -> subprocess.CompletedProcess:
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "TERM": "xterm-256color", **(env or {})}
    *cmd, flag = SHELLS[shell]
    return subprocess.run(
        [*cmd, *(["-i"] if interactive else []), flag, script, shell, *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def run_install_sh(
    script: str, home: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    """Run script in bash with install.sh as $1 and args after it; it starts with `source "$1"`."""
    return run_shell("bash", script, home, str(INSTALL_SH), *args, env=env)


@pytest.mark.parametrize(
    ("shell", "path"),
    [
        ("bash", INSTALL_SH),
        ("bash", COMMON),
        ("bash", SHELL_DIR / "bashrc.sh"),
        ("bash", SHELL_DIR / "bash_profile.sh"),
        ("zsh", COMMON),
        ("zsh", SHELL_DIR / "zshrc.zsh"),
    ],
    ids=lambda v: v if isinstance(v, str) else v.name,
)
def test_syntax(shell, path, home):
    result = run_shell(shell, f'{shell} -n "$1"', home, str(path))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize("proxy", [False, True], ids=["plain", "proxy"])
def test_common_sh_prints_nothing(shell, proxy, home):
    # Output from common.sh breaks scp and the prompt
    if proxy:
        (home / ".shell_local").write_text(f"USE_CORP_PROXY=1\nCORP_PROXY_URL={PROXY}\n")
    result = run_shell(shell, 'source "$1"', home, str(COMMON))
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_common_sh_sets_proxy_from_shell_local(shell, home):
    (home / ".shell_local").write_text(f"USE_CORP_PROXY=1\nCORP_PROXY_URL={PROXY}\n")
    script = 'source "$1"; printf "%s\\n" "$http_proxy" "$HTTPS_PROXY" "$no_proxy"'
    result = run_shell(shell, script, home, str(COMMON))
    assert result.stdout.splitlines() == [PROXY, PROXY, "127.0.0.1,localhost"]


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_common_sh_appends_corp_no_proxy(shell, home):
    (home / ".shell_local").write_text(
        f"USE_CORP_PROXY=1\nCORP_PROXY_URL={PROXY}\nCORP_NO_PROXY=.corp.example.com\n"
    )
    script = 'source "$1"; printf "%s\\n" "$NO_PROXY" "$no_proxy"'
    result = run_shell(shell, script, home, str(COMMON))
    assert result.stdout.splitlines() == ["127.0.0.1,localhost,.corp.example.com"] * 2


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("xterm", "xterm-256color"),
        ("xterm-256color", "xterm-256color"),
        ("nosuchterm", "nosuchterm"),
    ],
)
def test_common_sh_upgrades_term_to_256color(shell, term, expected, home):
    if shutil.which("infocmp") is None:
        pytest.skip("infocmp is not installed")
    script = 'source "$1"; printf "%s" "$TERM"'
    result = run_shell(shell, script, home, str(COMMON), env={"TERM": term})
    assert result.stdout == expected


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize("exists", [True, False], ids=["exists", "missing"])
def test_common_sh_prepends_local_bin(shell, exists, home):
    local_bin = home / ".local" / "bin"
    if exists:
        local_bin.mkdir(parents=True)
    result = run_shell(shell, 'source "$1"; printf "%s" "$PATH"', home, str(COMMON))
    entries = result.stdout.split(":")
    assert (entries[0] == str(local_bin)) is exists
    assert (str(local_bin) in entries) is exists


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"GOPATH": "/first:/second"}, "/first/bin"),
        ({"GOBIN": "/gobin", "GOPATH": "/first"}, "/gobin"),
    ],
    ids=["default", "gopath-list", "gobin"],
)
def test_common_sh_appends_go_bin(shell, env, expected, home):
    # go install writes to the first GOPATH entry
    result = run_shell(shell, 'source "$1"; printf "%s" "$PATH"', home, str(COMMON), env=env)
    assert result.stdout.split(":")[-1] == (expected or str(home / "go/bin")), result.stderr


def test_common_sh_keeps_only_alias_setting(home):
    result = run_shell("bash", 'source "$1"; declare -F', home, str(COMMON))
    assert result.stdout.split() == ["declare", "-f", "alias_setting"]


def test_non_interactive_bash_login_prints_nothing(home):
    # ssh host cmd / scp: bash_profile -> bashrc -> common.sh must stay silent
    result = run_shell("bash", "source ~/.bash_profile; declare -F", home)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


# What bash -i prints on its own when stdin is not a terminal
JOB_CONTROL_WARNINGS = ("bash: cannot set terminal process group", "bash: no job control")


def test_interactive_bashrc_prints_nothing_and_cleans_up(home):
    # The interactive part sets up the prompt and the tool integrations that are installed here
    script = """
source ~/.bashrc
for f in alias_setting common_bash_setting darwin_bash_setting linux_bash_setting; do
    if declare -F "$f" > /dev/null; then echo "$f left defined"; fi
done
alias ll > /dev/null || echo "ll alias missing"
[[ -n "${PROMPT_COMMAND:-}" ]] || echo "PROMPT_COMMAND not set"
"""
    result = run_shell("bash", script, home, interactive=True)
    stderr = [
        line for line in result.stderr.splitlines() if not line.startswith(JOB_CONTROL_WARNINGS)
    ]
    assert (result.returncode, result.stdout, stderr) == (0, "", [])


# oh-my-zsh stand-in that defines its own ll, like the real one
FAKE_OH_MY_ZSH = "alias ll='omz-ll'\n"


@pytest.mark.parametrize("oh_my_zsh", [False, True], ids=["without-oh-my-zsh", "with-oh-my-zsh"])
def test_zshrc_prints_nothing_and_reapplies_aliases(home, oh_my_zsh):
    if oh_my_zsh:
        (home / ".oh-my-zsh").mkdir()
        (home / ".oh-my-zsh/oh-my-zsh.sh").write_text(FAKE_OH_MY_ZSH)
    script = 'source ~/.zshrc; print -r -- "$+functions[alias_setting]" "$aliases[ll]"'
    result = run_shell("zsh", script, home)
    assert (result.returncode, result.stderr) == (0, ""), result.stderr
    # alias_setting ran after oh-my-zsh, so common.sh's ll wins, and was then unset
    defined, ll = result.stdout.rstrip("\n").split(" ", 1)
    assert defined == "0"
    assert ll.startswith(("ls ", "eza ")), ll


# install.sh only runs main when executed, so sourcing it exposes its functions
@pytest.mark.parametrize(
    ("minimum", "current", "ok"),
    [
        ("0.48", "0.48", True),
        ("0.48", "0.56.3", True),
        ("0.48", "0.9", False),
        ("0.11", "0", False),
        ("24.04", "26.04", True),
        ("24.04", "22.04", False),
    ],
)
def test_version_at_least(home, minimum, current, ok):
    script = 'source "$1"; if version_at_least "$2" "$3"; then echo yes; else echo no; fi'
    result = run_install_sh(script, home, minimum, current)
    assert result.stdout == ("yes\n" if ok else "no\n"), result.stderr


CURL_RETRY = "--retry 3 --connect-timeout 10"

# A function shadows curl and echoes its args plus any header read from stdin
GITHUB_API_SCRIPT = """
source "$1"
curl() {
    printf 'args: %s\\n' "$*"
    case " $* " in *" @- "*) printf 'stdin: %s\\n' "$(cat)" ;; esac
}
github_api repos/o/r/releases/latest
"""


@pytest.mark.parametrize("token_var", ["GITHUB_TOKEN", "GH_TOKEN"])
def test_github_api_sends_token_via_stdin(home, token_var):
    env = {token_var: "s3cret"}
    result = run_install_sh(GITHUB_API_SCRIPT, home, env=env)

    assert result.stdout.splitlines() == [
        f"args: {CURL_RETRY} -fsSL -H @- https://api.github.com/repos/o/r/releases/latest",
        "stdin: Authorization: Bearer s3cret",
    ], result.stderr


def test_github_api_without_token(home):
    result = run_install_sh(GITHUB_API_SCRIPT, home)

    assert result.stdout.splitlines() == [
        f"args: {CURL_RETRY} -fsSL https://api.github.com/repos/o/r/releases/latest"
    ], result.stderr


ARCH_SCRIPT = 'source "$1"; machine="$3"; uname() { echo "${machine}"; }; ubuntu_arch "$2"'


@pytest.mark.parametrize(
    ("naming", "machine", "expected"),
    [
        ("go", "x86_64", "amd64"),
        ("go", "aarch64", "arm64"),
        ("rust", "x86_64", "x86_64"),
        ("rust", "aarch64", "aarch64"),
        ("nvim", "x86_64", "x86_64"),
        ("nvim", "aarch64", "arm64"),
    ],
)
def test_ubuntu_arch(home, naming, machine, expected):
    result = run_install_sh(ARCH_SCRIPT, home, naming, machine)
    assert result.stdout == f"{expected}\n", result.stderr


def test_ubuntu_arch_rejects_unknown_machine(home):
    result = run_install_sh(ARCH_SCRIPT, home, "go", "riscv64")
    assert result.returncode == 1
    assert "Unsupported architecture for go: riscv64" in result.stderr


# github_api serves release JSON $2 and counts its calls; the tag is asked for, then the asset,
# like release_is_latest and install_github_binary do for an outdated tool with --upgrade
RELEASE_CACHE_SCRIPT = """
source "$1"
WORK_DIR="$(mktemp -d)"
github_api() {
    echo "$1" >> "${WORK_DIR}/calls"
    printf '{"tag_name": "v%s", "assets": []}' "$(wc -l < "${WORK_DIR}/calls" | tr -d ' ')"
}
echo "$(github_latest_tag o/r) $(github_latest_tag o/r) $(github_latest_tag o/other)"
cat "${WORK_DIR}/calls"
"""


def test_github_latest_release_asks_once_per_repo(home):
    if shutil.which("jq") is None:
        pytest.skip("jq is not installed")
    result = run_install_sh(RELEASE_CACHE_SCRIPT, home)
    assert result.stdout.splitlines() == [
        "v1 v1 v2",
        "repos/o/r/releases/latest",
        "repos/o/other/releases/latest",
    ], result.stderr


# github_api serves release JSON $2; curl writes $3 to its -o file instead of downloading.
# release_json, not release: github_release_asset has a local release that would shadow it.
RELEASE_ASSET_SCRIPT = """
source "$1"
release_json="$2"
payload="$3"
WORK_DIR="$(mktemp -d)"
github_api() { printf '%s' "${release_json}"; }
curl() {
    while (($# > 1)); do
        if [[ "$1" == -o ]]; then printf '%s' "${payload}" > "$2"; fi
        shift
    done
}
github_release_asset o/r '^tool-linux_amd64\\.tar\\.gz$' "${HOME}/asset"
echo "tag=${RELEASE_TAG} asset=$(cat "${HOME}/asset")"
"""
PAYLOAD = "payload"
PAYLOAD_DIGEST = f"sha256:{hashlib.sha256(PAYLOAD.encode()).hexdigest()}"


@pytest.mark.parametrize(
    ("name", "digest", "error", "downloaded"),
    [
        ("tool-linux_amd64.tar.gz", PAYLOAD_DIGEST, None, True),
        # sha256sum's own message differs between GNU and uutils (Ubuntu 26.04)
        ("tool-linux_amd64.tar.gz", f"sha256:{'0' * 64}", "failed with exit code 1", True),
        ("tool-linux_amd64.tar.gz", None, "No sha256 digest for tool-linux_amd64.tar.gz", False),
        ("tool-linux_arm64.tar.gz", PAYLOAD_DIGEST, "No o/r release asset matches", False),
    ],
    ids=["verified", "digest-mismatch", "no-digest", "no-matching-asset"],
)
def test_github_release_asset_verifies_sha256(home, name, digest, error, downloaded):
    for tool in ("jq", "sha256sum"):
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} is not installed")
    asset = {"name": name, "browser_download_url": "https://example.com/asset"}
    if digest is not None:
        asset["digest"] = digest
    release = json.dumps({"tag_name": "v1.2.3", "assets": [asset]})

    result = run_install_sh(RELEASE_ASSET_SCRIPT, home, release, PAYLOAD)

    assert (home / "asset").exists() is downloaded, result.stderr
    if error is None:
        assert (result.returncode, result.stdout) == (0, f"tag=v1.2.3 asset={PAYLOAD}\n")
    else:
        assert result.returncode != 0
        assert "tag=" not in result.stdout
        assert error in result.stderr


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], "UPGRADE=0 CLOUD=0 ONLY="),
        (["--upgrade"], "UPGRADE=1 CLOUD=0 ONLY="),
        (["--cloud"], "UPGRADE=0 CLOUD=1 ONLY="),
        (["--cloud", "--upgrade"], "UPGRADE=1 CLOUD=1 ONLY="),
        (["--only", "go", "--upgrade"], "UPGRADE=1 CLOUD=0 ONLY=go"),
        (["--only", "cloud"], "UPGRADE=0 CLOUD=0 ONLY=cloud"),
    ],
)
def test_parse_args(home, args, expected):
    script = (
        'source "$1"; shift; parse_args "$@"; echo "UPGRADE=${UPGRADE} CLOUD=${CLOUD} ONLY=${ONLY}"'
    )
    result = run_install_sh(script, home, *args)
    assert (result.returncode, result.stdout) == (0, f"{expected}\n"), result.stderr


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_parse_args_help(home, flag):
    result = run_install_sh('source "$1"; parse_args "$2"', home, flag)
    assert result.returncode == 0
    assert result.stdout.startswith(
        "Usage: bash install.sh [--upgrade] [--cloud | --only go|cloud] [--list]"
    )
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["--bogus"], "Unknown argument: --bogus"),
        (["--only"], "--only takes go or cloud"),
        (["--only", "python"], "--only takes go or cloud"),
        (["--only", "go", "--cloud"], "--only and --cloud cannot be combined"),
    ],
    ids=["unknown", "only-without-part", "only-unknown-part", "only-and-cloud"],
)
def test_parse_args_rejects_bad_arguments(home, args, error):
    result = run_install_sh('source "$1"; shift; parse_args "$@"', home, *args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith(f"Error: {error}\nUsage:")


# uname reports $2; /etc/os-release is the fixture file $3
DETECT_OS_SCRIPT = """
source "$1"
os="$2"
OS_RELEASE="$3"
uname() { echo "${os}"; }
detect_os
echo "${DETECTED_OS}|${OS_LABEL}"
"""


@pytest.mark.parametrize(
    ("os_name", "os_release", "expected", "error"),
    [
        ("Darwin", None, "Darwin|macOS", None),
        ("Linux", 'ID=ubuntu\nVERSION_ID="24.04"\n', "Linux|Ubuntu 24.04", None),
        ("Linux", 'ID=ubuntu\nVERSION_ID="26.04"\n', "Linux|Ubuntu 26.04", None),
        ("Linux", 'ID=ubuntu\nVERSION_ID="22.04"\n', None, "Unsupported Ubuntu 22.04: 24.04 or"),
        ("Linux", 'ID=debian\nVERSION_ID="13"\n', None, "Unsupported Linux distribution: debian"),
        ("Linux", None, None, "Cannot determine Linux distribution"),
        ("FreeBSD", None, None, "Unsupported OS: FreeBSD"),
    ],
    ids=["macos", "ubuntu-24.04", "ubuntu-26.04", "ubuntu-22.04", "debian", "no-os-release", "bsd"],
)
def test_detect_os(tmp_path, home, os_name, os_release, expected, error):
    path = tmp_path / "os-release"
    if os_release is not None:
        path.write_text(os_release)
    result = run_install_sh(DETECT_OS_SCRIPT, home, os_name, str(path))
    if error is None:
        assert (result.returncode, result.stdout) == (0, f"{expected}\n"), result.stderr
    else:
        assert (result.returncode, result.stdout) == (1, "")
        assert f"Error: {error}" in result.stderr


# Stubs replace downloads and sudo; PATH holds only the coreutils the checks need.
# fzf, delta (say, apt's) and nvim exist as stub functions; eza, delta and starship count as
# installed only when RELEASE_BIN_DIR has them. The latest release of every tool is v9.9.9.
RELEASE_TOOLS_SCRIPT = """
source "$1"
PATH="$2"
FZF_VERSION="$3"
RELEASE_BIN_DIR="$4"
NVIM_ROOT="$5"
shift 5
WORK_DIR=/nonexistent
ubuntu_arch() { echo x; }
mktemp() { echo "${WORK_DIR}"; }
sudo() { :; }
install_github_binary() { echo "install $3"; }
github_release_asset() { RELEASE_TAG=v9.9.9; }
github_latest_tag() { echo v9.9.9; }
fzf() { echo "${FZF_VERSION} (stub)"; }
delta() { :; }
nvim() { echo "NVIM v0.12.1"; }
parse_args "$@"
install_release_tools_for_ubuntu
install_neovim_for_ubuntu
"""
KEEP = "found, skip install (--upgrade to update)"
LATEST = "is the latest release, skip"
# What each tool's --version prints for v9.9.9 (eza puts its version on the second line)
VERSION_OUTPUT = {
    "fzf": "9.9.9 (abc1234)",
    "eza": "eza - A modern, maintained replacement for ls\nv9.9.9 [+git]",
    "delta": "delta 9.9.9",
    "starship": "starship 9.9.9\ntag:v9.9.9\nrust_version:rustc 1.90.0",
    "yq": "yq (https://github.com/mikefarah/yq/) version v9.9.9",
    "actionlint": "9.9.9\ninstalled by downloading from release page",
    "nvim": "NVIM v9.9.9\nBuild type: Release",
}


def tool_path(tmp_path: Path, *tools: str) -> str:
    """A PATH holding only links to tools, so nothing else installed here (go, fd, ...) is found."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in tools:
        if shutil.which(tool) is None:
            pytest.skip(f"{tool} is not installed")
        (bin_dir / tool).symlink_to(shutil.which(tool))
    return str(bin_dir)


@pytest.fixture
def coreutils_path(tmp_path: Path) -> str:
    return tool_path(tmp_path, "sort", "head", "cut")


@pytest.mark.parametrize(
    ("fzf_version", "ours", "args", "expected"),
    [
        (
            "0.65.2",
            ["delta"],
            [],
            [
                f"fzf 0.65.2 {KEEP}",
                "install eza",
                f"delta {KEEP}",
                "install starship",
                "install yq",
                "install actionlint",
                f"Neovim 0.12.1 {KEEP}",
            ],
        ),
        (
            "0.65.2",
            [],
            [],
            [
                f"fzf 0.65.2 {KEEP}",
                "install eza",
                "install delta",
                "install starship",
                "install yq",
                "install actionlint",
                f"Neovim 0.12.1 {KEEP}",
            ],
        ),
        (
            "0.56.3",
            ["delta"],
            [],
            [
                "install fzf",
                "install eza",
                f"delta {KEEP}",
                "install starship",
                "install yq",
                "install actionlint",
                f"Neovim 0.12.1 {KEEP}",
            ],
        ),
        (
            "0.65.2",
            ["delta:0.18.2"],
            ["--upgrade"],
            [
                "install fzf",
                "install eza",
                "install delta",
                "install starship",
                "install yq",
                "install actionlint",
                "Installing Neovim v9.9.9 to {nvim_root}...",
            ],
        ),
        (
            "9.9.9",
            ["fzf", "eza", "delta", "starship", "yq", "actionlint", "nvim"],
            ["--upgrade"],
            [
                f"fzf 9.9.9 {LATEST}",
                f"eza 9.9.9 {LATEST}",
                f"delta 9.9.9 {LATEST}",
                f"starship 9.9.9 {LATEST}",
                f"yq 9.9.9 {LATEST}",
                f"actionlint 9.9.9 {LATEST}",
                f"nvim 9.9.9 {LATEST}",
            ],
        ),
        (
            "9.9.8",
            ["fzf:9.9.8", "eza:v9.9.10", "delta", "starship", "nvim:v0.12.1"],
            ["--upgrade"],
            [
                "install fzf",
                "install eza",
                f"delta 9.9.9 {LATEST}",
                f"starship 9.9.9 {LATEST}",
                "install yq",
                "install actionlint",
                "Installing Neovim v9.9.9 to {nvim_root}...",
            ],
        ),
    ],
    ids=["keep", "other-delta-on-path", "fzf-too-old", "upgrade", "upgrade-latest", "upgrade-some"],
)
def test_release_tools_upgrade(tmp_path, home, coreutils_path, fzf_version, ours, args, expected):
    """ours: release binaries we installed, as name or name:version (default: the latest)."""
    release_bin = tmp_path / "release-bin"
    nvim_root = tmp_path / "nvim"
    (nvim_root / "bin").mkdir(parents=True)
    release_bin.mkdir()
    for tool in ours:
        name, _, version = tool.partition(":")
        output = VERSION_OUTPUT[name].replace("9.9.9", version.removeprefix("v") or "9.9.9", 1)
        path = (nvim_root / "bin" if name == "nvim" else release_bin) / name
        path.write_text(f"#!/bin/sh\nprintf '%b\\n' '{output}'\n")
        path.chmod(0o755)
    result = run_install_sh(
        RELEASE_TOOLS_SCRIPT,
        home,
        coreutils_path,
        fzf_version,
        str(release_bin),
        str(nvim_root),
        *args,
    )
    lines = [line.format(nvim_root=nvim_root) for line in expected]
    assert result.stdout.splitlines() == lines, result.stderr


# uv is a stub executable that echoes its arguments; the Go tools build (install.py -t) fails
# with GO_TOOLS_FAIL set and keeps running with GO_TOOLS_SLEEP set
GO_TOOLS_SCRIPT = """
source "$1"
PATH="$2:${PATH}"
shift 2
WORK_DIR="$(mktemp -d)"
parse_args "$@"
"""
UV_STUB = """#!/bin/sh
echo "uv $*"
case "$*" in
    *" -t "*)
        [ -n "${GO_TOOLS_SLEEP:-}" ] && exec sleep 30
        [ -n "${GO_TOOLS_FAIL:-}" ] && { echo "go install broke" >&2; exit 3; }
        ;;
esac
exit 0
"""
STARTED = "Building the Go tools in the background; their output follows once they are done"


@pytest.fixture
def uv_stub(tmp_path: Path) -> str:
    bin_dir = tmp_path / "uv-bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(UV_STUB)
    (bin_dir / "uv").chmod(0o755)
    return str(bin_dir)


@pytest.mark.parametrize(("args", "flag"), [([], ""), (["--upgrade"], " --upgrade")])
def test_go_tools_build_in_the_background(home, uv_stub, args, flag):
    script = GO_TOOLS_SCRIPT + "start_go_tools\nlink_dotfiles\ninstall_fonts\nwait_go_tools\n"
    result = run_install_sh(script, home, uv_stub, *args)
    # the build's output waits for wait_go_tools, after install.py's other actions
    assert result.stdout.splitlines() == [
        "uv python install --default",
        "uv sync --locked --no-dev --inexact",
        STARTED,
        # install.py warns that --upgrade has no effect on these two
        "uv run --locked --no-dev install.py -d -g -y",
        f"uv run --locked --no-dev install.py -f -y{flag}",
        f"uv run --locked --no-dev install.py -t -y{flag}",
    ], result.stderr


@pytest.mark.parametrize(("args", "flag"), [([], ""), (["--upgrade"], " --upgrade")])
def test_run_go_tools_finds_uv_in_local_bin(home, args, flag):
    # make go_upgrade may run in a shell without common.sh, which puts ~/.local/bin on PATH;
    # load_env, which main calls first, makes up for that
    uv = home / ".local/bin/uv"
    uv.parent.mkdir(parents=True)
    uv.write_text(UV_STUB)
    uv.chmod(0o755)
    script = 'source "$1"; shift; DETECTED_OS=Linux; load_env; parse_args "$@"; run_go_tools'
    result = run_install_sh(script, home, *args)
    assert result.stdout == f"uv run --locked --no-dev install.py -t -y{flag}\n", result.stderr


def test_wait_go_tools_prints_the_log_and_names_the_step_on_failure(home, uv_stub):
    script = GO_TOOLS_SCRIPT + 'run_steps "start_go_tools|Start" "wait_go_tools|Wait"\n'
    result = run_install_sh(script, home, uv_stub, env={"GO_TOOLS_FAIL": "1"})
    assert result.returncode != 0
    # the failure shows up in the wait step, with the build's own output
    assert result.stdout.splitlines()[-2:] == [
        "uv run --locked --no-dev install.py -t -y",
        "go install broke",
    ]
    assert "Error: step [2/2] Wait failed" in result.stderr
    assert "[1/2] Start failed" not in result.stderr


def test_stop_go_tools_ends_a_running_build(home, uv_stub):
    script = (
        GO_TOOLS_SCRIPT
        + """
start_go_tools > /dev/null
pid="${GO_TOOLS_PID}"
stop_go_tools
status=0
wait "${pid}" || status=$?
echo "status=${status}"
GO_TOOLS_PID=""
stop_go_tools
"""
    )
    result = run_install_sh(script, home, uv_stub, env={"GO_TOOLS_SLEEP": "1"})
    # 128 + SIGTERM; a second call, after the build is done, does nothing
    assert result.stdout.splitlines() == ["status=143"], result.stderr


# brew prints its arguments and saves the Brewfile it reads from stdin to ~/Brewfile.<n>
DARWIN_PKGS_SCRIPT = """
source "$1"
cd "$(dirname "$1")"
step="$2"
shift 2
load_brew_env() { :; }
calls=0
brew() {
    if [ "$1" = list ]; then
        [ "${BREW_CASKS:-}" = "$3" ]
        return
    fi
    echo "brew $*"
    if [[ "$*" == *--file=-* ]]; then
        calls=$((calls + 1))
        cat > "${HOME}/Brewfile.${calls}"
    fi
}
parse_args "$@"
"${step}"
"""
BREWFILE = (ROOT / "packages/Brewfile").read_text()
BREWFILE_CLOUD = (ROOT / "packages/Brewfile.cloud").read_text()
# Without --upgrade: brew leaves a cask with an option like greedy out of its one batch
BREWFILE_CLOUD_BATCHED = BREWFILE_CLOUD.replace('"gcloud-cli", greedy: true', '"gcloud-cli"')


@pytest.mark.parametrize(
    ("args", "expected", "brewfile"),
    [
        ([], ["brew bundle install --no-upgrade --file=-"], BREWFILE),
        (["--upgrade"], ["brew bundle install --upgrade --file=-"], BREWFILE),
        (
            ["--cloud"],
            ["brew bundle install --no-upgrade --file=-"],
            BREWFILE + BREWFILE_CLOUD_BATCHED,
        ),
        (
            ["--upgrade", "--cloud"],
            ["brew bundle install --upgrade --file=-"],
            BREWFILE + BREWFILE_CLOUD,
        ),
    ],
    ids=["install", "upgrade", "cloud-install", "cloud-upgrade"],
)
def test_install_pkgs_for_darwin_bundles_once(home, args, expected, brewfile):
    result = run_install_sh(DARWIN_PKGS_SCRIPT, home, "install_pkgs_for_darwin", *args)
    assert result.stdout.splitlines() == expected, result.stderr
    assert (home / "Brewfile.1").read_text() == brewfile


def test_install_pkgs_for_darwin_replaces_the_claude_code_cask(home):
    result = run_install_sh(
        DARWIN_PKGS_SCRIPT,
        home,
        "install_pkgs_for_darwin",
        env={"BREW_CASKS": "claude-code"},
    )
    assert result.stdout.splitlines() == [
        "Replacing the claude-code cask with claude-code@latest...",
        "brew uninstall --cask claude-code",
        "brew bundle install --no-upgrade --file=-",
    ], result.stderr
    assert 'cask "claude-code@latest"\n' in (home / "Brewfile.1").read_text()


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], ["brew bundle install --no-upgrade --file=-"]),
        (["--upgrade"], ["brew update", "brew bundle install --upgrade --file=-"]),
    ],
    ids=["install", "upgrade"],
)
@pytest.mark.parametrize(
    ("step", "brewfile"),
    [
        ("install_brew_basics_for_darwin", 'brew "go"\nbrew "uv"\nbrew "zsh"\n'),
        ("install_go_for_darwin", 'brew "go"\n'),
    ],
    ids=["basics", "only-go"],
)
def test_install_go_for_darwin_takes_it_from_the_brewfile(home, args, expected, step, brewfile):
    result = run_install_sh(DARWIN_PKGS_SCRIPT, home, step, *args)
    assert result.stdout.splitlines() == expected, result.stderr
    assert (home / "Brewfile.1").read_text() == brewfile


@pytest.mark.parametrize(
    ("args", "expected", "brewfile"),
    [
        ([], ["brew bundle install --no-upgrade --file=-"], BREWFILE_CLOUD_BATCHED),
        (
            ["--upgrade"],
            ["brew update", "brew bundle install --upgrade --file=-"],
            BREWFILE_CLOUD,
        ),
    ],
    ids=["install", "upgrade"],
)
def test_install_cloud_pkgs_for_darwin(home, args, expected, brewfile):
    result = run_install_sh(DARWIN_PKGS_SCRIPT, home, "install_cloud_pkgs_for_darwin", *args)
    assert result.stdout.splitlines() == expected, result.stderr
    assert (home / "Brewfile.1").read_text() == brewfile


def test_brewfile_cloud_upgrades_gcloud():
    # brew only upgrades a cask that updates itself when it is greedy
    assert BREWFILE_CLOUD_BATCHED != BREWFILE_CLOUD


# uv is a fake executable in ~/.local/bin, where the uv installer would have put it
UBUNTU_PKGS_SCRIPT = """
source "$1"
cd "$(dirname "$1")"
shift
add_gh_apt_repo() { :; }
add_cloud_apt_repos() { echo "cloud apt repos"; }
sudo() { echo "sudo $*"; }
DETECTED_OS=Linux
load_env
parse_args "$@"
install_pkgs_for_ubuntu
"""


def apt_packages(name: str = "apt-packages.txt") -> list[str]:
    text = (ROOT / "packages" / name).read_text()
    return [word for line in text.splitlines() for word in line.split("#", 1)[0].split()]


@pytest.mark.parametrize(
    ("args", "token", "expected_uv"),
    [
        ([], None, ["uv found, skip install"]),
        (["--upgrade"], None, ["Updating uv...", "token= uv self update"]),
        (["--upgrade"], "t0k", ["Updating uv...", "token=t0k uv self update"]),
    ],
    ids=["install", "upgrade", "upgrade-token"],
)
def test_install_pkgs_for_ubuntu_upgrades_only_with_flag(home, args, token, expected_uv):
    uv = home / ".local/bin/uv"
    uv.parent.mkdir(parents=True)
    uv.write_text('#!/bin/sh\necho "token=${UV_GITHUB_TOKEN:-} uv $*"\n')
    uv.chmod(0o755)
    env = {"GH_TOKEN": token} if token else None

    result = run_install_sh(UBUNTU_PKGS_SCRIPT, home, *args, env=env)

    flags = "-y" if args else "-y --no-upgrade"
    install = f"sudo env DEBIAN_FRONTEND=noninteractive apt-get install {flags}"
    assert result.stdout.splitlines() == [
        "Installing apt packages for Ubuntu...",
        "sudo apt-get update -y",
        f"{install} {' '.join(apt_packages())}",
        *expected_uv,
    ], result.stderr


def test_install_pkgs_for_ubuntu_adds_the_cloud_repos_before_its_update(home):
    # --cloud needs no second apt-get update
    result = run_install_sh(UBUNTU_PKGS_SCRIPT, home, "--cloud")
    assert result.stdout.splitlines()[:3] == [
        "Installing apt packages for Ubuntu...",
        "cloud apt repos",
        "sudo apt-get update -y",
    ], result.stderr


UBUNTU_CLOUD_PKGS_SCRIPT = """
source "$1"
cd "$(dirname "$1")"
shift
apt_suite() { echo S; }
add_apt_repo() { echo "repo $1 $2 $3 | $4"; }
sudo() { echo "sudo $*"; }
parse_args "$@"
add_cloud_apt_repos
install_cloud_pkgs_for_ubuntu
"""


@pytest.mark.parametrize("args", [[], ["--upgrade"]], ids=["install", "upgrade"])
def test_install_cloud_pkgs_for_ubuntu(home, args):
    result = run_install_sh(UBUNTU_CLOUD_PKGS_SCRIPT, home, *args)

    packages = apt_packages("apt-cloud-packages.txt")
    # install_aws_cli_for_ubuntu runs right after and unzips the AWS installer
    assert "unzip" in packages
    flags = "-y" if args else "-y --no-upgrade"
    azure = "https://packages.microsoft.com/repos/azure-cli"
    hashicorp = "https://apt.releases.hashicorp.com"
    assert result.stdout.splitlines() == [
        "Adding the Azure CLI, Google Cloud CLI and HashiCorp apt repos...",
        f"repo azure-cli microsoft.asc https://packages.microsoft.com/keys/microsoft.asc"
        f" | {azure} S main",
        "repo google-cloud-sdk cloud.google.asc https://packages.cloud.google.com/apt/doc/apt-key.gpg"
        " | https://packages.cloud.google.com/apt cloud-sdk main",
        f"repo hashicorp hashicorp.asc {hashicorp}/gpg | {hashicorp} S main",
        # no apt-get update of its own: an earlier step ran it after adding the repos
        f"sudo env DEBIAN_FRONTEND=noninteractive apt-get install {flags} {' '.join(packages)}",
    ], result.stderr


def test_refresh_cloud_apt_repos_updates_after_adding_them(home):
    script = """
source "$1"
add_cloud_apt_repos() { echo "cloud apt repos"; }
sudo() { echo "sudo $*"; }
refresh_cloud_apt_repos
"""
    result = run_install_sh(script, home)
    assert result.stdout.splitlines() == ["cloud apt repos", "sudo apt-get update -y"]


# The source line goes through `sudo tee > /dev/null`, so the stubs report on stderr
ADD_APT_REPO_SCRIPT = """
source "$1"
WORK_DIR=/nonexistent
mktemp() { echo /tmp/key; }
curl() { echo "curl $*" >&2; }
dpkg() { echo arm64; }
sudo() { echo "sudo $*" >&2; [[ "$1" != tee ]] || cat >&2; }
add_apt_repo app-env-installer-test app-env-installer-test.asc https://example.com/key \\
    "https://example.com/apt stable main"
"""


def test_add_apt_repo_installs_key_then_writes_source(home):
    keyring = "/etc/apt/keyrings/app-env-installer-test.asc"
    result = run_install_sh(ADD_APT_REPO_SCRIPT, home)
    assert result.returncode == 0
    assert result.stderr.splitlines() == [
        "sudo mkdir -p -m 755 /etc/apt/keyrings",
        "curl --retry 3 --connect-timeout 10 -fsSL -o /tmp/key https://example.com/key",
        f"sudo install -m 0644 /tmp/key {keyring}",
        "sudo tee /etc/apt/sources.list.d/app-env-installer-test.list",
        f"deb [arch=arm64 signed-by={keyring}] https://example.com/apt stable main",
    ]


# curl succeeds only for the Release file of the repo passed as $2
APT_SUITE_SCRIPT = """
source "$1"
VERSION_CODENAME=resolute
published="$2"
curl() { [[ "${*: -1}" == "${published}/dists/resolute/Release" ]]; }
apt_suite "$3"
"""


@pytest.mark.parametrize(
    ("published", "suite", "message"),
    [
        ("https://repo.example.com", "resolute", ""),
        ("https://other.example.com", "noble", "No resolute suite at https://repo.example.com yet"),
    ],
    ids=["published", "fallback"],
)
def test_apt_suite_falls_back_until_codename_is_published(home, published, suite, message):
    result = run_install_sh(APT_SUITE_SCRIPT, home, published, "https://repo.example.com")
    assert (result.returncode, result.stdout) == (0, f"{suite}\n")
    assert message in result.stderr
    assert bool(result.stderr) is bool(message)


AWS_CLI_SCRIPT = """
source "$1"
RELEASE_BIN_DIR="$2"
shift 2
WORK_DIR=/nonexistent
ubuntu_arch() { echo aarch64; }
mktemp() { echo "${WORK_DIR}"; }
curl() { echo "curl ${*: -1}"; }
unzip() { echo "unzip $*"; }
sudo() { echo "sudo $*"; }
parse_args "$@"
install_aws_cli_for_ubuntu
"""


@pytest.mark.parametrize(
    ("installed", "args", "installs"),
    [(True, [], False), (False, [], True), (True, ["--upgrade"], True)],
    ids=["keep", "missing", "upgrade"],
)
def test_install_aws_cli_for_ubuntu(tmp_path, home, installed, args, installs):
    release_bin = tmp_path / "release-bin"
    release_bin.mkdir()
    if installed:
        (release_bin / "aws").write_text("")
        (release_bin / "aws").chmod(0o755)
    result = run_install_sh(AWS_CLI_SCRIPT, home, str(release_bin), *args)
    expected = (
        [
            "Installing the latest AWS CLI v2 to /usr/local/aws-cli...",
            "curl https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip",
            "unzip -q /nonexistent/awscliv2.zip -d /nonexistent",
            f"sudo /nonexistent/aws/install --bin-dir {release_bin}"
            " --install-dir /usr/local/aws-cli --update",
        ]
        if installs
        else [f"AWS CLI {KEEP}"]
    )
    assert result.stdout.splitlines() == expected, result.stderr


# go reports version $3 when $3 is set, else it is missing (PATH holds only tools $2); curl
# serves go1.99.1 as the latest version, the download index $4 and the tarball content $5
GO_BOOTSTRAP_SCRIPT = """
source "$1"
PATH="$2"
go_version="$3"
dl_json="$4"
payload="$5"
shift 5
parse_args "$@"
WORK_DIR="$(mktemp -d)"
GO_ROOT=/nonexistent/go
ubuntu_arch() { echo amd64; }
if [[ -n "${go_version}" ]]; then go() { echo "${go_version}"; }; fi
curl() {
    local url="${*: -1}" out=""
    while (($# > 1)); do
        if [[ "$1" == -o ]]; then out="$2"; fi
        shift
    done
    case "${url}" in
        *VERSION*) printf 'go1.99.1\\ntime 2026-01-01T00:00:00Z\\n' ;;
        *mode=json) printf '%s' "${dl_json}" ;;
        *) printf '%s' "${payload}" > "${out}" ;;
    esac
}
sudo() { echo "sudo $*"; }
install_go_for_ubuntu
"""
GO_TARBALL = "go1.99.1.linux-amd64.tar.gz"


def go_download_index(digest: str | None) -> str:
    files = [{"filename": "go1.99.1.linux-arm64.tar.gz", "sha256": "0" * 64}]
    if digest is not None:
        files.append({"filename": GO_TARBALL, "sha256": digest})
    return json.dumps([{"version": "go1.99.1", "files": files}])


@pytest.mark.parametrize(
    ("go_version", "digest", "args", "outcome"),
    [
        ("go1.25.3", PAYLOAD_DIGEST, [], "skip"),
        # GOTOOLCHAIN fetches newer versions, so only --only go upgrades the bootstrap
        ("go1.25.3", PAYLOAD_DIGEST, ["--upgrade"], "skip"),
        ("go1.25.3", PAYLOAD_DIGEST, ["--only", "go"], "skip"),
        ("go1.25.3", PAYLOAD_DIGEST, ["--upgrade", "--only", "go"], "install"),
        ("go1.99.1", PAYLOAD_DIGEST, ["--upgrade", "--only", "go"], "latest"),
        ("go1.20.14", PAYLOAD_DIGEST, [], "install"),
        ("", PAYLOAD_DIGEST, [], "install"),
        ("", None, [], "no-checksum"),
        ("", f"sha256:{'0' * 64}", [], "mismatch"),
    ],
    ids=[
        "recent",
        "recent-upgrade",
        "recent-only-go",
        "recent-upgrade-only-go",
        "latest-upgrade-only-go",
        "too-old",
        "missing",
        "no-checksum",
        "checksum-mismatch",
    ],
)
def test_install_go_for_ubuntu(tmp_path, home, go_version, digest, args, outcome):
    path = tool_path(tmp_path, "sort", "head", "jq", "mktemp", "sha256sum", "dirname")
    index = go_download_index(digest and digest.removeprefix("sha256:"))
    result = run_install_sh(GO_BOOTSTRAP_SCRIPT, home, path, go_version, index, PAYLOAD, *args)
    lines = result.stdout.splitlines()
    if outcome == "skip":
        assert (result.returncode, lines) == (0, [f"Go {go_version} found, skip bootstrap"])
    elif outcome == "latest":
        assert (result.returncode, lines) == (0, ["go1.99.1 is the latest release, skip"])
    elif outcome == "install":
        assert result.returncode == 0, result.stderr
        assert lines[0] == "Installing go1.99.1 to /nonexistent/go..."
        assert lines[1].endswith(f"/{GO_TARBALL}: OK")
        assert lines[2] == "sudo rm -rf /nonexistent/go"
        assert re.fullmatch(
            rf"sudo tar -C /nonexistent -xzf /\S+/{re.escape(GO_TARBALL)}", lines[3]
        )
    else:
        assert result.returncode != 0
        # nothing replaces /usr/local/go unless the tarball is verified
        assert not any(line.startswith("sudo") for line in lines)
        if outcome == "no-checksum":
            assert f"Error: Cannot find checksum for {GO_TARBALL}" in result.stderr


# github_release_asset copies the tarball $2 in place of the download; sudo echoes
INSTALL_BINARY_SCRIPT = """
source "$1"
tarball="$2"
WORK_DIR="$(mktemp -d)"
github_release_asset() { cp "${tarball}" "$3"; RELEASE_TAG=v1.0.0; }
sudo() { echo "sudo $*"; }
shift 2
install_github_binary o/tool '^tool-.*\\.tar\\.gz$' "$@"
"""


@pytest.mark.parametrize(
    ("args", "source"),
    [(["tool"], "tool"), (["tool", "tool_linux"], "tool_linux")],
    ids=["same-name", "other-name"],
)
def test_install_github_binary_picks_the_binary_by_name(tmp_path, home, args, source):
    # Like many release archives, the top directory has the tool's name too; find lists it first
    tarball = tmp_path / "tool.tar.gz"
    with tarfile.open(tarball, "w:gz") as tar:
        for name, data in {"tool/doc/tool.1": b"", f"tool/{source}": b"x"}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    result = run_install_sh(INSTALL_BINARY_SCRIPT, home, str(tarball), *args)
    lines = result.stdout.splitlines()
    assert lines[0] == "Installing tool v1.0.0 to /usr/local/bin...", result.stderr
    assert re.fullmatch(rf"sudo install -m 0755 /\S+/tool/{source} /usr/local/bin/tool", lines[1])
    assert len(lines) == 2


LINK_RENAMED_SCRIPT = """
source "$1"
PATH="$2"
sudo() { echo "sudo $*"; }
link_debian_renamed_tools
"""


@pytest.mark.parametrize(
    ("tools", "expected"),
    [
        (
            ["fdfind", "batcat"],
            [
                "Linking /usr/local/bin/fd to fdfind...",
                "sudo ln -sf {bin}/fdfind /usr/local/bin/fd",
                "Linking /usr/local/bin/bat to batcat...",
                "sudo ln -sf {bin}/batcat /usr/local/bin/bat",
            ],
        ),
        (["fd", "fdfind", "bat"], ["fd found, skip link", "bat found, skip link"]),
        ([], ["fdfind not found, skip link", "batcat not found, skip link"]),
    ],
    ids=["renamed", "upstream-names", "missing"],
)
def test_link_debian_renamed_tools(tmp_path, home, tools, expected):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in tools:
        (bin_dir / tool).write_text("#!/bin/sh\n")
        (bin_dir / tool).chmod(0o755)
    result = run_install_sh(LINK_RENAMED_SCRIPT, home, str(bin_dir))
    assert result.stdout.splitlines() == [line.format(bin=bin_dir) for line in expected]


# Prints the step functions in order, plus any that install.sh does not define
PLAN_STEPS_SCRIPT = """
source "$1"
DETECTED_OS="$2"
shift 2
parse_args "$@"
plan_steps
for step in "${STEPS[@]%%|*}"; do
    declare -F "${step}" > /dev/null || echo "undefined ${step}"
    echo "${step}"
done
"""
# The login shell and the dotfiles come before the slow package steps
UBUNTU_STEPS = [
    "install_pkgs_for_ubuntu",
    "change_default_shell_to_zsh",
    "link_debian_renamed_tools",
    "install_go_for_ubuntu",
    "start_go_tools",
    "link_dotfiles",
    "install_release_tools_for_ubuntu",
    "install_neovim_for_ubuntu",
]
DARWIN_STEPS = [
    "install_brew_basics_for_darwin",
    "change_default_shell_to_zsh",
    "start_go_tools",
    "link_dotfiles",
    "install_pkgs_for_darwin",
]


@pytest.mark.parametrize(
    ("os_name", "args", "os_steps"),
    [
        ("Darwin", [], DARWIN_STEPS),
        ("Darwin", ["--cloud"], DARWIN_STEPS),
        ("Linux", ["--upgrade"], [*UBUNTU_STEPS, "install_fonts"]),
        (
            "Linux",
            ["--cloud"],
            [
                *UBUNTU_STEPS,
                "install_cloud_pkgs_for_ubuntu",
                "install_aws_cli_for_ubuntu",
                "install_fonts",
            ],
        ),
    ],
    ids=["darwin", "darwin-cloud", "linux", "linux-cloud"],
)
def test_plan_steps_adds_cloud_steps_only_with_flag(home, os_name, args, os_steps):
    result = run_install_sh(PLAN_STEPS_SCRIPT, home, os_name, *args)
    assert result.stdout.splitlines() == [*os_steps, "wait_go_tools"], result.stderr


@pytest.mark.parametrize(
    ("os_name", "only", "steps"),
    [
        ("Darwin", "go", ["install_go_for_darwin", "run_go_tools"]),
        ("Linux", "go", ["install_go_for_ubuntu", "run_go_tools"]),
        ("Darwin", "cloud", ["install_cloud_pkgs_for_darwin"]),
        (
            "Linux",
            "cloud",
            [
                "refresh_cloud_apt_repos",
                "install_cloud_pkgs_for_ubuntu",
                "install_aws_cli_for_ubuntu",
            ],
        ),
    ],
)
def test_plan_steps_only_runs_that_part(home, os_name, only, steps):
    result = run_install_sh(PLAN_STEPS_SCRIPT, home, os_name, "--upgrade", "--only", only)
    assert result.stdout.splitlines() == steps, result.stderr


# uname -r reports kernel $3; $4 has the lines of installed_sources (there, not installed:
# read_versions has a local of that name)
SHOW_PACKAGES_SCRIPT = """
source "$1"
cd "$(dirname "$1")"
DETECTED_OS="$2"
kernel="$3"
there="$4"
shift 4
uname() { echo "${kernel}"; }
installed_sources() { echo "${there}"; }
parse_args "$@"
read_catalog
read_versions
show_packages
"""
KERNEL = "6.8.0-31-generic"
WSL_KERNEL = "6.6.87.2-microsoft-standard-WSL2"


def read_list(lines: list[str]) -> tuple[list[str], dict[str, bool]]:
    """The groups in the output of show_packages, and whether each "name version" is installed."""
    items = {}
    groups = []
    for line in lines:
        if item := re.fullmatch(r" {6}([ +]) (\S.*?) {2,}\S.*", line):
            # neither an item nor a group heading comes twice
            assert item[2] not in items
            items[item[2]] = item[1] == " "
        else:
            groups.append(line.strip())
            assert line.startswith(" " * 6) and groups.count(groups[-1]) == 1
    return groups, items


@pytest.mark.parametrize(
    ("os_name", "kernel", "args", "shown", "hidden"),
    [
        (
            "Darwin",
            "27.3.0",
            [],
            ["dotfiles", "oh-my-zsh", "fd", "gopls", "Claude Desktop", "uv", "Meslo"],
            ["curl", "make", "Windows Terminal", "PSFzf", "aws"],
        ),
        ("Darwin", "27.3.0", ["--cloud"], ["fd", "aws", "terraform"], ["curl"]),
        (
            "Linux",
            KERNEL,
            ["--upgrade"],
            ["dotfiles", "oh-my-zsh", "fd", "neovim", "gopls", "curl", "uv", "Meslo"],
            ["Claude Desktop", "Windows Terminal", "PSFzf", "aws"],
        ),
        # Windows Terminal renders WSL with the fonts installed on Windows
        ("Linux", WSL_KERNEL, ["--cloud"], ["fd", "aws"], ["Meslo", "Mononoki"]),
    ],
    ids=["darwin", "darwin-cloud", "linux", "wsl-cloud"],
)
def test_show_packages_lists_those_of_this_os(home, os_name, kernel, args, shown, hidden):
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, os_name, kernel, "", *args)
    header, *lines = result.stdout.splitlines()
    assert header == "    Packages (+ is not installed yet):", result.stderr
    groups, items = read_list(lines)
    assert set(shown) <= set(items)
    assert not set(hidden) & set(items)
    assert ("Cloud CLIs" in groups) is ("--cloud" in args)
    assert not any(items.values())


@pytest.mark.parametrize("os_name", ["Darwin", "Linux"])
@pytest.mark.parametrize(
    ("only", "items"),
    [
        ("go", ["go", "gopls", "goimports", "dlv"]),
        ("cloud", ["aws", "az", "gcloud", "terraform"]),
    ],
)
def test_show_packages_only_lists_that_part(home, os_name, only, items):
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, os_name, KERNEL, "", "--only", only)
    assert list(read_list(result.stdout.splitlines()[1:])[1]) == items, result.stderr


def test_show_packages_marks_what_is_missing_and_shows_versions(home):
    # brew lists the tap's terraform by its short name; "-" stands for no version
    installed = "dotfiles:all -\nbrew:fd 10.5.2\nbrew:terraform 1.15.3\ncask:azure-cli-x 1"
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, "Darwin", "", installed, "--cloud")
    items = read_list(result.stdout.splitlines()[1:])[1]
    assert [item for item, there in items.items() if there] == [
        "dotfiles",
        "fd 10.5.2",
        "terraform 1.15.3",
    ], result.stderr
    assert {"zsh", "ripgrep", "az"} <= set(items)


# What brew, dpkg-query and go print for the packages in question; the Go bin directory follows
# from the first GOPATH entry
INSTALLED_SOURCES_SCRIPT = """
source "$1"
cd "$(dirname "$1")"
DETECTED_OS="$2"
RELEASE_BIN_DIR="$3"
PATH="$3:${PATH}"
brew() {
    case "$*" in
        "list --formula --versions") printf 'bash-completion 1.3_3\\nfd 10.4.0 10.5.2\\n' ;;
        "list --cask --versions") printf 'claude 20.3155.1,36341367\\n' ;;
    esac
}
dpkg-query() {
    [[ " $* " == *" fd-find "* ]] || return 1
    printf 'installed apt:%s\\n' "git 1:2.43.0-1ubuntu7.3" "bat 0.24.0+ds-1"
    # removed, but its configuration files are still there
    echo "config-files apt:tig 2.5.8-1"
    return 1
}
go() {
    case "$*" in
        "env GOVERSION") echo go1.27.5 ;;
        "env GOBIN") echo ;;
        "env GOPATH") echo /first:/second ;;
        "version -m /first/bin")
            echo "/first/bin/goimports: go1.27.5"
            printf '\\tpath\\t%s\\n' golang.org/x/tools/cmd/goimports
            printf '\\tmod\\t%s\\t%s\\t%s\\n' golang.org/x/tools v0.54.0 h1:x= ;;
    esac
}
read_catalog
installed_sources
"""


@pytest.mark.parametrize(
    ("os_name", "expected"),
    [
        ("Darwin", ["brew:bash-completion 1.3", "brew:fd 10.5.2", "cask:claude 20.3155.1"]),
        (
            "Linux",
            [
                "font:Meslo 3.5.1",
                "direct:fzf 0.76.0",
                "direct:eza -",
                "direct:go 1.27.5",
                "apt:git 2.43.0",
                "apt:bat 0.24.0",
            ],
        ),
    ],
)
def test_installed_sources(tmp_path, home, os_name, expected):
    release_bin = tmp_path / "release-bin"
    release_bin.mkdir()
    # eza's --version is no x.y.z here
    for name, output in {"fzf": "0.76.0 (abc)", "eza": "unknown"}.items():
        (release_bin / name).write_text(f"#!/bin/sh\necho '{output}'\n")
        (release_bin / name).chmod(0o755)
    font = home / ".local/share/fonts/NerdFonts/Meslo"
    font.mkdir(parents=True)
    (font / ".release").write_text("v3.5.1\n")
    (home / ".oh-my-zsh/.git").mkdir(parents=True)

    result = run_install_sh(INSTALLED_SOURCES_SCRIPT, home, os_name, str(release_bin))

    installed = set(result.stdout.splitlines())
    everywhere = {
        "dotfiles:all -",
        "repo:.oh-my-zsh -",
        "go:golang.org/x/tools/cmd/goimports 0.54.0",
    }
    # nvim and uv count wherever they are on PATH, so they depend on this machine
    installed = {line for line in installed if not line.startswith(("direct:nvim", "direct:uv"))}
    assert installed == {*expected, *everywhere}, result.stderr


def test_read_versions_survives_a_failing_lookup(home):
    script = """
set -Eeuo pipefail
source "$1"
cd "$(dirname "$1")"
DETECTED_OS=Darwin
installed_sources() { echo "brew:fd 10.5.2"; nosuchcommand; echo "brew:bat ${unset_variable}"; }
read_catalog
read_versions
echo "${#ITEM_VERSIONS[@]} of ${#ITEM_NAMES[@]}: ${ITEM_VERSIONS[*]}"
"""
    result = run_install_sh(script, home)
    assert re.fullmatch(r"(\d+) of \1: +10\.5\.2 +\n", result.stdout), result.stderr


PRINT_CHANGES_SCRIPT = """
source "$1"
shift
ITEM_NAMES=(kept new upgraded removed dotfiles missing)
read_versions() { ITEM_VERSIONS=(1.0 2.0 3.1 "" - ""); }
print_changes "$@"
"""


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        (
            ["1.0", "", "3.0", "4.0", "", ""],
            [
                "    Installed (2):",
                "      new 2.0, dotfiles",
                "    Upgraded (1):",
                "      upgraded 3.0 -> 3.1",
            ],
        ),
        (["1.0", "2.0", "3.1", "", "-", ""], ["    No package was installed or upgraded."]),
    ],
    ids=["changes", "none"],
)
def test_print_changes(home, before, expected):
    result = run_install_sh(PRINT_CHANGES_SCRIPT, home, *before)
    assert result.stdout.splitlines() == ["", *expected], result.stderr


def test_print_list_wraps_at_80_columns(home):
    items = [f"package-{i} 1.2.{i}" for i in range(20)]
    result = run_install_sh('source "$1"; shift; print_list "$@"', home, *items)
    lines = result.stdout.splitlines()
    assert len(lines) > 1 and all(len(line) <= 80 for line in lines), result.stderr
    assert " ".join(line.strip() for line in lines) == ", ".join(items)


# Every step is replaced, and PATH holds only what printing the list needs
MAIN_SCRIPT = """
source "$1"
PATH="$2"
shift 2
detect_os() { DETECTED_OS=Darwin OS_LABEL=macOS; }
load_env() { :; }
installed_sources() { if [[ -n "${ran:-}" ]]; then echo "brew:fd 10.5.2"; fi; }
run_steps() { echo "steps: $#"; ran=1; }
main "$@"
"""


@pytest.mark.parametrize(
    "args", [["--list"], [], ["--upgrade"]], ids=["list", "install", "upgrade"]
)
def test_main_shows_the_packages_before_the_steps(tmp_path, home, args):
    path = tool_path(tmp_path, "dirname", "mktemp", "rm")
    result = run_install_sh(MAIN_SCRIPT, home, path, *args)
    assert result.returncode == 0, result.stderr
    heading, packages, *rest = result.stdout.splitlines()
    assert packages == "    Packages (+ is not installed yet):"
    assert "      + fd                        Find files by name (replaces find)" in rest
    if args == ["--list"]:
        assert heading == "==> App-env-installer: what gets installed on macOS"
        # the list is all there is: no step ran
        assert all(line.startswith("      ") for line in rest)
    else:
        mode = "upgrade" if args else "install"
        assert heading == f"==> App-env-installer: {mode} on macOS"
        changes = rest.index("steps: 6") + 1
        assert rest[changes : changes + 3] == ["", "    Installed (1):", "      fd 10.5.2"]


# Each stub answers only for the expected user, so a wrong lookup prints nothing
LOGIN_SHELL_SCRIPT = """
source "$1"
os="$2"
uname() { echo "${os}"; }
id() { echo alice; }
dscl() { [[ "$3" == /Users/alice ]] && printf 'UserShell: /bin/zsh\\n'; }
getent() { [[ "$1 $2" == "passwd alice" ]] && echo alice:x:1000:1000::/home/alice:/usr/bin/zsh; }
login_shell
"""


@pytest.mark.parametrize(("os_name", "shell"), [("Darwin", "/bin/zsh"), ("Linux", "/usr/bin/zsh")])
def test_login_shell(home, os_name, shell):
    result = run_install_sh(LOGIN_SHELL_SCRIPT, home, os_name)
    assert result.stdout == f"{shell}\n", result.stderr


CHSH_SCRIPT = """
source "$1"
current="$2"
grep() { return 0; }
id() { echo alice; }
login_shell() { echo "${current}"; }
sudo() { echo "sudo $*"; }
change_default_shell_to_zsh
"""


@pytest.mark.parametrize("current", ["zsh", "/bin/bash"])
def test_change_default_shell_to_zsh(home, current):
    zsh = shutil.which("zsh")
    if zsh is None:
        pytest.skip("zsh is not installed")
    current = zsh if current == "zsh" else current
    result = run_install_sh(CHSH_SCRIPT, home, current)
    expected = (
        [f"Default shell is already {zsh}, skip chsh"]
        if current == zsh
        else [f"Changing default shell to {zsh}...", f"sudo chsh -s {zsh} alice"]
    )
    assert result.stdout.splitlines() == expected, result.stderr


STEPS_SCRIPT = """
source "$1"
shift
first() { echo "first ran"; }
second() { echo "second ran"; }
broken() { false; }
trap 'on_error $? ${LINENO}' ERR
run_steps "$@"
"""


def test_run_steps_prints_plan_then_numbered_steps_then_summary(home):
    result = run_install_sh(STEPS_SCRIPT, home, "first|First step", "second|Second step")
    # stdout is a pipe here, so the headings carry no color codes
    assert re.sub(r"took 0m\d+s", "took 0m0s", result.stdout).splitlines() == [
        "    Steps:",
        "      1. First step",
        "      2. Second step",
        "",
        "==> [1/2] First step",
        "first ran",
        "    [1/2] took 0m0s",
        "",
        "==> [2/2] Second step",
        "second ran",
        "    [2/2] took 0m0s",
        "",
        "    Summary:",
        "       1. done       0m0s  First step",
        "       2. done       0m0s  Second step",
    ], result.stderr


def test_duration(home):
    result = run_install_sh('source "$1"; duration 59; duration 3725', home)
    assert result.stdout.splitlines() == ["0m59s", "62m5s"], result.stderr


def test_run_steps_names_the_failed_step(home):
    script = "set -Eeuo pipefail\n" + STEPS_SCRIPT
    result = run_install_sh(script, home, "first|First step", "broken|Broken step")
    assert result.returncode != 0
    assert "second ran" not in result.stdout
    assert "Error: step [2/2] Broken step failed" in result.stderr


# main itself, with its steps replaced; $2 is what the second one runs
FAILED_MAIN_SCRIPT = """
source "$1"
second="$2"
shift 2
detect_os() { DETECTED_OS=Darwin OS_LABEL=macOS; }
load_env() { :; }
installed_sources() { :; }
show_packages() { :; }
plan_steps() { STEPS=("first|First step" "second|Second step" "third|Third step"); }
first() { :; }
second() { eval "${second}"; }
third() { echo "third ran"; }
main
"""


@pytest.mark.parametrize(("command", "code"), [("false", 1), ("exit 3", 3)], ids=["fail", "exit"])
def test_main_sums_up_the_steps_when_one_fails(tmp_path, home, command, code):
    work = tmp_path / "work"
    work.mkdir()
    result = run_install_sh(FAILED_MAIN_SCRIPT, home, command, env={"TMPDIR": str(work)})
    assert result.returncode == code
    assert "third ran" not in result.stdout
    assert re.sub(r"0m\d+s", "0m0s", result.stderr).splitlines()[-6:] == [
        "",
        "    Summary:",
        "       1. done       0m0s  First step",
        "       2. failed     0m0s  Second step",
        "       3. not run          Third step",
        "    Fix the error above and run the same command again; it skips what is installed.",
    ]
    # on_exit still removes WORK_DIR
    assert not any(work.iterdir())
