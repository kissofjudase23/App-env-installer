import base64
import hashlib
import io
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tarfile
import time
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


def shell_env(home: Path, env: dict[str, str] | None = None) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "TERM": "xterm-256color",
        **(env or {}),
    }


def run_shell(
    shell: str,
    script: str,
    home: Path,
    *args: str,
    env: dict[str, str] | None = None,
    interactive: bool = False,
    stdin: str = "",
) -> subprocess.CompletedProcess:
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    env = shell_env(home, env)
    *cmd, flag = SHELLS[shell]
    return subprocess.run(
        [*cmd, *(["-i"] if interactive else []), flag, script, shell, *args],
        env=env,
        # like main, which changes to the repo before it reads packages/
        cwd=ROOT,
        **({"input": stdin} if stdin else {"stdin": subprocess.DEVNULL}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def run_install_sh(
    script: str, home: Path, *args: str, env: dict[str, str] | None = None, stdin: str = ""
) -> subprocess.CompletedProcess:
    """Run script in bash with install.sh as $1 and args after it; it starts with `source "$1"`."""
    script = without_apps(script)
    return run_shell("bash", script, home, str(INSTALL_SH), *args, env=env, stdin=stdin)


def without_apps(script: str) -> str:
    """Keep the apps of this Mac out of a script that sources install.sh."""
    return script.replace('source "$1"', 'source "$1"; APPS_DIR="${HOME}/Applications"', 1)


def run_install_sh_on_a_terminal(
    script: str, home: Path, *args: str, keys: str, env: dict[str, str] | None = None
) -> str:
    """Like run_install_sh, but in a terminal in which keys are typed; returns what it shows."""
    import pty  # Unix only

    keyboard, terminal = pty.openpty()
    try:
        os.write(keyboard, keys.encode())
        process = subprocess.Popen(
            [*SHELLS["bash"], without_apps(script), "bash", str(INSTALL_SH), *args],
            env=shell_env(home, env),
            cwd=ROOT,
            stdin=terminal,
            stdout=terminal,
            stderr=terminal,
        )
        output = b""
        deadline = time.monotonic() + 60
        while select.select([keyboard], [], [], 0.05)[0] or process.poll() is None:
            if time.monotonic() > deadline:
                process.kill()
                pytest.fail(f"still running after: {output.decode()}")
            if select.select([keyboard], [], [], 0)[0]:
                output += os.read(keyboard, 4096)
        return output.decode().replace("\r\n", "\n")
    finally:
        os.close(keyboard)
        os.close(terminal)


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


CURL_OPTS = "--proto =https --retry 3 --connect-timeout 10"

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
        f"args: {CURL_OPTS} -fsSL -H @- https://api.github.com/repos/o/r/releases/latest",
        "stdin: Authorization: Bearer s3cret",
    ], result.stderr


def test_github_api_without_token(home):
    result = run_install_sh(GITHUB_API_SCRIPT, home)

    assert result.stdout.splitlines() == [
        f"args: {CURL_OPTS} -fsSL https://api.github.com/repos/o/r/releases/latest"
    ], result.stderr


def test_every_curl_call_is_https_only():
    # curl follows a redirect from https to http unless told not to
    calls = re.findall(r"^[^#\n]*\bcurl (\S+ \S+)", INSTALL_SH.read_text(), re.M)
    assert len(calls) > 5
    allowed = ('"${CURL_OPTS[@]}" ', "--proto '=https'")
    assert [call for call in calls if not call.startswith(allowed)] == []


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
        ([], "UPGRADE=0 ONLY= SKIP= WITH="),
        (["--upgrade"], "UPGRADE=1 ONLY= SKIP= WITH="),
        (["--cloud"], "UPGRADE=0 ONLY= SKIP= WITH= cloud"),
        (["--with", "apps,pwsh", "--upgrade"], "UPGRADE=1 ONLY= SKIP= WITH= apps pwsh"),
        (["--with", "apps", "--cloud"], "UPGRADE=0 ONLY= SKIP= WITH= apps cloud"),
        (["--only", "go", "--upgrade"], "UPGRADE=1 ONLY= go SKIP= WITH="),
        (["--only", "git,cloud"], "UPGRADE=0 ONLY= git cloud SKIP= WITH="),
        (["--skip", "ai,fonts", "--cloud"], "UPGRADE=0 ONLY= SKIP= ai fonts WITH= cloud"),
        (["--skip", "ai", "--skip", "go"], "UPGRADE=0 ONLY= SKIP= ai go WITH="),
    ],
)
def test_parse_args(home, args, expected):
    script = (
        'source "$1"; shift; parse_args "$@"; '
        'echo "UPGRADE=${UPGRADE} ONLY=${ONLY} SKIP=${SKIP} WITH=${WITH}"'
    )
    result = run_install_sh(script, home, *args)
    assert (result.returncode, result.stdout) == (0, f"{expected}\n"), result.stderr


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_parse_args_help(home, flag):
    result = run_install_sh('source "$1"; parse_args "$2"', home, flag)
    assert result.returncode == 0
    assert result.stdout.startswith("Usage: bash install.sh [--upgrade] [--with GROUPS] [--skip ")
    assert all(len(line) <= 80 for line in result.stdout.splitlines()[1:])
    assert result.stderr == ""


# What main does up to plan_steps, on macOS unless a script sets DETECTED_OS. Everything counts as
# installed unless a script replaces installed_sources
SELECT = """
DETECTED_OS=Darwin
installed_sources() { printf '%s 1.0\\n' ${ITEM_SOURCES[*]} brew:terraform; }
select_packages() {
    parse_args "$@"
    read_catalog
    read_choice
    select_groups
    read_versions
    select_sources
}
"""


@pytest.mark.parametrize(
    ("args", "error"),
    [
        (["--bogus"], "Unknown argument: --bogus"),
        (["--only"], "--only takes a comma-separated list of groups"),
        (["--skip", "--upgrade"], "--skip takes a comma-separated list of groups"),
        (["--with"], "--with takes a comma-separated list of groups"),
        (["--log"], "--log takes a file"),
        (["--log", "--upgrade"], "--log takes a file"),
        (["--only", ","], "--only takes a comma-separated list of groups"),
        (["--only", "go", "--cloud"], "--only cannot be combined with --with or --cloud"),
        (["--with", "cloud", "--only", "go"], "--only cannot be combined with --with or --cloud"),
        (["--only", "go", "--skip", "ai"], "--only and --skip cannot be combined"),
        (["--only", "go,python"], "Unknown group: python (there are: core shell "),
        (["--skip", "fonts,Go"], "Unknown group: Go (there are: core shell "),
        (["--with", "apps,docker"], "Unknown group: docker (there are: core shell "),
        (["--skip", "ai,core"], "The core group cannot be skipped"),
    ],
    ids=[
        "unknown",
        "only-without-groups",
        "skip-without-groups",
        "with-without-groups",
        "log-without-file",
        "log-before-an-option",
        "only-a-comma",
        "only-and-cloud",
        "only-and-with",
        "only-and-skip",
        "only-unknown-group",
        "skip-unknown-group",
        "with-unknown-group",
        "skip-core",
    ],
)
def test_bad_arguments_are_rejected(home, args, error):
    script = f'source "$1"\n{SELECT}\nshift; select_packages "$@"'
    result = run_install_sh(script, home, *args)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith(f"Error: {error}")
    assert "\nUsage: bash install.sh" in result.stderr


DEFAULT_GROUPS = "core shell search data git editor go ai system fonts"
# On macOS; Ubuntu only has cloud
OPTIONAL_GROUPS = "cloud apps pwsh"


@pytest.mark.parametrize(
    ("args", "groups"),
    [
        ([], DEFAULT_GROUPS),
        (["--cloud"], f"{DEFAULT_GROUPS} cloud"),
        (["--skip", "ai,fonts"], "core shell search data git editor go system"),
        (["--skip", "cloud"], DEFAULT_GROUPS),
        (["--skip", "cloud", "--cloud"], DEFAULT_GROUPS),
        (["--with", "pwsh"], f"{DEFAULT_GROUPS} pwsh"),
        (["--with", "pwsh,ai", "--cloud", "--skip", "fonts"], f"{DEFAULT_GROUPS[:-6]} cloud pwsh"),
        # in the order of the catalog
        (["--only", "cloud,git"], "git cloud"),
        (["--only", "git, search", "--only", "data"], "search data git"),
    ],
)
def test_select_groups(home, args, groups):
    script = f'source "$1"\n{SELECT}\nshift; select_packages "$@"; echo ${{RUN_GROUPS}}'
    result = run_install_sh(script, home, *args)
    assert result.stdout == f"{groups}\n", result.stderr


CHOICE_FILE = ".config/app-env-installer/groups"


def write_choice(home: Path, text: str) -> None:
    (home / CHOICE_FILE).parent.mkdir(parents=True)
    (home / CHOICE_FILE).write_text(text)


@pytest.mark.parametrize(
    ("args", "groups"),
    [
        ([], "core search data git editor go ai system fonts cloud"),
        (["--skip", "ai,cloud"], "core search data git editor go system fonts"),
        (["--with", "shell,apps"], f"{DEFAULT_GROUPS} cloud apps"),
        # the groups that are named, whatever was saved
        (["--only", "shell,git"], "shell git"),
    ],
    ids=["default", "skip", "with", "only"],
)
def test_select_groups_starts_from_the_saved_choice(home, args, groups):
    # as edited by hand: groups that cannot be left out or that do not exist, no last newline
    write_choice(home, "-core\n-gone\n+cloud\n-shell")
    script = f'source "$1"\n{SELECT}\nshift; select_packages "$@"; echo ${{RUN_GROUPS}}'
    result = run_install_sh(script, home, *args)
    assert result.stdout == f"{groups}\n", result.stderr


# yq and the cloud CLIs are missing
MENU_SCRIPT = f"""
source "$1"
{SELECT}
installed_sources() {{ printf '%s 1.0\\n' ${{ITEM_SOURCES[*]}} | grep -vE 'yq|aws|cli|terraform'; }}
OS_LABEL=macOS
select_packages
choose_groups
echo "run:${{RUN_GROUPS}}"
"""
MENU = """\
        [x] core    git, uv, jq
      1 [x] shell   dotfiles, zsh, oh-my-zsh, bash-completion, starship, tmux,
                    direnv
      2 [x] search  fd, ripgrep, fzf, zoxide, eza, bat, tree
      3 [x] data    gron, +yq
      4 [x] git     gh, delta, tig, lazygit
      5 [x] editor  neovim, shellcheck, shfmt, actionlint
      6 [x] go      go, gopls, goimports, dlv
      7 [x] ai      Claude Desktop, Claude Code, +Copilot CLI
      8 [x] system  btop, hyperfine
      9 [x] fonts   Meslo, Mononoki
     10 [ ] cloud   +aws, +az, +gcloud, +terraform
     11 [ ] apps    iTerm2, Docker Desktop
     12 [ ] pwsh    PowerShell 7
"""


def test_menu_switches_groups_and_saves_them(home):
    result = run_install_sh(MENU_SCRIPT, home, stdin="1, 10\nfonts ai ai\n\n")
    first, second, third = result.stdout.split("    Groups to install ")[1:]
    assert MENU in first, result.stderr
    changed = MENU.replace("1 [x] shell", "1 [ ] shell").replace("[ ] cloud", "[x] cloud")
    assert changed in second
    assert changed.replace("[x] fonts", "[ ] fonts") in third
    saved, run = third.splitlines()[-2:]
    assert saved == f"    Saved in ~/{CHOICE_FILE}; later runs use the same groups."
    assert set(run.split()[1:]) == {*DEFAULT_GROUPS.split(), "cloud"} - {"shell", "fonts"}
    assert (home / CHOICE_FILE).read_text() == "-shell\n-fonts\n+cloud\n"
    assert all(len(line) <= 80 for line in result.stdout.splitlines())


def test_menu_forgets_the_choice_when_the_default_groups_are_back(home):
    write_choice(home, "-ai\n+cloud\n")
    result = run_install_sh(MENU_SCRIPT, home, stdin="ai cloud\n\n")
    assert result.stdout.splitlines()[-1] == f"run: {DEFAULT_GROUPS.replace('ai ', '')} ai ", (
        result.stderr
    )
    assert not (home / CHOICE_FILE).exists()


def test_menu_names_what_it_does_not_know(home):
    result = run_install_sh(MENU_SCRIPT, home, stdin="0 foo,,99 99999999999999999999 *\n,\n")
    menu = result.stdout.split("    Groups to install ")[2]
    # and changes nothing
    assert MENU in menu, result.stderr
    assert menu.split(MENU)[1].splitlines()[1:6] == [
        "    The installers need core.",
        "    There is no group foo.",
        "    There is no group 99.",
        "    There is no group 99999999999999999999.",
        "    There is no group *.",
    ]


def test_menu_lists_every_package(home):
    result = run_install_sh(MENU_SCRIPT, home, stdin="l\n\n")
    packages = result.stdout.split("    Groups to install ")[1].split("quit.\n\n")[1]
    groups, items, left_out = read_list(packages.rstrip())
    # those of the groups that are switched off too
    assert " ".join(groups) == f"{DEFAULT_GROUPS} {OPTIONAL_GROUPS}", result.stderr
    assert not items["terraform"]
    assert left_out == OPTIONAL_GROUPS


@pytest.mark.parametrize("stdin", ["10\nq\n", "10\n"], ids=["q", "end-of-input"])
def test_menu_quits_without_saving(home, stdin):
    result = run_install_sh(MENU_SCRIPT, home, stdin=stdin)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "    Nothing was installed."
    assert not (home / CHOICE_FILE).exists()


def test_only_adds_what_is_missing_of_the_core_group(home):
    # The installer itself needs jq and uv on Ubuntu, e.g. for the GitHub releases of the git group
    script = f"""
source "$1"
{SELECT}
DETECTED_OS=Linux
installed_sources() {{ printf '%s 1.0\\n' apt:git apt:make apt:curl; }}
shift
select_packages "$@"
echo ${{RUN_SOURCES}}
"""
    result = run_install_sh(script, home, "--only", "git")
    assert result.stdout.split() == [
        "direct:uv",
        "apt:jq",
        "apt:gh",
        "direct:delta",
        "apt:tig",
        "direct:lazygit",
    ], result.stderr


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
RELEASE_TOOLS_SCRIPT = f"""
source "$1"
{SELECT}
DETECTED_OS=Linux
PATH="$2"
FZF_VERSION="$3"
RELEASE_BIN_DIR="$4"
NVIM_ROOT="$5"
shift 5
WORK_DIR=/nonexistent
ubuntu_arch() {{ echo x; }}
mktemp() {{ echo "${{WORK_DIR}}"; }}
sudo() {{ :; }}
install_github_binary() {{ echo "install $3"; }}
github_release_asset() {{ RELEASE_TAG=v9.9.9; }}
github_latest_tag() {{ echo v9.9.9; }}
fzf() {{ echo "${{FZF_VERSION}} (stub)"; }}
delta() {{ :; }}
# far more than a pipe holds, so a reader that stops after the first line makes this fail
nvim() {{ printf 'NVIM v0.12.1\\nBuild type: %0300000d\\n' 0; }}
select_packages "$@"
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
    "lazygit": "commit=1a2b3c4, build date=2026-11-01T10:00:00Z, version=9.9.9, git version=2.43.0",
    "actionlint": "9.9.9\ninstalled by downloading from release page",
    "copilot": "GitHub Copilot CLI 9.9.9.\nRun copilot update to check for updates.",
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
                "install lazygit",
                "install actionlint",
                "install copilot",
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
                "install lazygit",
                "install actionlint",
                "install copilot",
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
                "install lazygit",
                "install actionlint",
                "install copilot",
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
                "install lazygit",
                "install actionlint",
                "install copilot",
                "Installing Neovim v9.9.9 to {nvim_root}...",
            ],
        ),
        (
            "9.9.9",
            ["fzf", "eza", "delta", "starship", "yq", "lazygit", "actionlint", "copilot", "nvim"],
            ["--upgrade"],
            [
                f"fzf 9.9.9 {LATEST}",
                f"eza 9.9.9 {LATEST}",
                f"delta 9.9.9 {LATEST}",
                f"starship 9.9.9 {LATEST}",
                f"yq 9.9.9 {LATEST}",
                f"lazygit 9.9.9 {LATEST}",
                f"actionlint 9.9.9 {LATEST}",
                f"copilot 9.9.9 {LATEST}",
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
                "install lazygit",
                "install actionlint",
                "install copilot",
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


def test_release_tools_leaves_out_skipped_groups(tmp_path, home, coreutils_path):
    script = RELEASE_TOOLS_SCRIPT.replace("install_neovim_for_ubuntu\n", "")
    args = [coreutils_path, "0", str(tmp_path), str(tmp_path), "--skip", "shell,git,editor,ai"]
    result = run_install_sh(script, home, *args)
    assert result.stdout.splitlines() == ["install fzf", "install eza", "install yq"], result.stderr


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
        STARTED,
        # install.py warns that --upgrade has no effect on these two
        "uv run --locked --no-dev install.py -d -g -y",
        f"uv run --locked --no-dev install.py -f -y{flag}",
        f"uv run --locked --no-dev install.py -t -y{flag}",
    ], result.stderr


def test_run_go_tools_builds_in_the_foreground(home, uv_stub):
    script = GO_TOOLS_SCRIPT + "setup_python\nrun_go_tools\n"
    result = run_install_sh(script, home, uv_stub, "--upgrade")
    assert result.stdout.splitlines() == [
        "uv python install --default",
        "uv sync --locked --no-dev --inexact",
        "uv run --locked --no-dev install.py -t -y --upgrade",
    ], result.stderr


def test_load_env_finds_what_earlier_runs_installed_on_ubuntu(home):
    # make go_upgrade may run in a shell without common.sh, which puts ~/.local/bin on PATH
    uv = home / ".local/bin/uv"
    uv.parent.mkdir(parents=True)
    uv.write_text(UV_STUB)
    uv.chmod(0o755)
    script = 'source "$1"; DETECTED_OS=Linux; load_env; command -v uv; echo "${PATH%%:*}"'
    result = run_install_sh(script, home)
    assert result.stdout.splitlines() == [str(uv), "/usr/local/go/bin"], result.stderr


def test_load_brew_env_sets_the_prefix_when_brew_is_on_path(home):
    # brew shellenv prints nothing when PATH already starts with brew's directories
    prefix = next(
        (p for p in ("/opt/homebrew", "/usr/local") if Path(p, "bin/brew").exists()), None
    )
    if prefix is None:
        pytest.skip("brew is not installed")
    env = {"PATH": f"{prefix}/bin:{prefix}/sbin:/usr/bin:/bin"}
    script = 'source "$1"; load_brew_env; echo "${HOMEBREW_PREFIX:-}"'
    result = run_install_sh(script, home, env=env)
    assert result.stdout == f"{prefix}\n", result.stderr


def test_setup_brew_stops_when_the_installer_cannot_be_downloaded(tmp_path, home):
    script = """
source "$1"
PATH="$2"
load_brew_env() { :; }
curl() { echo "curl $*" >&2; return 22; }
setup_brew
echo "went on"
"""
    result = run_install_sh(script, home, tool_path(tmp_path))
    assert result.returncode == 22
    assert result.stdout == "Homebrew not found, installing...\n"
    assert f"curl {CURL_OPTS} -fsSL https://raw.githubusercontent.com/Homebrew/" in result.stderr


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


# brew prints its arguments and saves the Brewfile it reads from stdin to ~/Brewfile
DARWIN_PKGS_SCRIPT = f"""
source "$1"
{SELECT}
step="$2"
shift 2
load_brew_env() {{ :; }}
brew() {{
    if [ "$1" = list ]; then
        [ "${{BREW_CASKS:-}}" = "$3" ]
        return
    fi
    echo "brew $*"
    if [[ "$*" == *--file=-* ]]; then
        cat > "${{HOME}}/Brewfile"
    fi
}}
select_packages "$@"
"${{step}}"
"""


def brewfile(name: str = "Brewfile", *, leave_out: tuple[str, ...] = ()) -> list[str]:
    lines = (ROOT / "packages" / name).read_text().splitlines()
    return [
        line
        for line in lines
        if line.startswith(("tap ", "brew ", "cask ")) and line.split('"')[1] not in leave_out
    ]


BREW_BASICS = ("go", "uv", "zsh")
BREWFILE_CLOUD = brewfile("Brewfile.cloud")
# Without --upgrade: brew leaves a cask with an option like greedy out of its one batch
BREWFILE_CLOUD_BATCHED = [line.removesuffix(", greedy: true") for line in BREWFILE_CLOUD]
BUNDLE = "brew bundle install --no-upgrade --file=-"
BUNDLE_UPGRADE = ["brew update", "brew bundle install --upgrade --file=-"]


@pytest.mark.parametrize(
    ("step", "args", "expected", "lines"),
    [
        (
            "install_pkgs_for_darwin",
            ["--cloud"],
            [BUNDLE],
            brewfile(leave_out=BREW_BASICS) + BREWFILE_CLOUD_BATCHED,
        ),
        (
            "install_pkgs_for_darwin",
            ["--cloud", "--upgrade"],
            BUNDLE_UPGRADE,
            brewfile(leave_out=BREW_BASICS) + BREWFILE_CLOUD,
        ),
        (
            "install_pkgs_for_darwin",
            ["--with", "apps"],
            [BUNDLE],
            [*brewfile(leave_out=BREW_BASICS), 'cask "docker-desktop"', 'cask "iterm2"'],
        ),
        ("install_pkgs_for_darwin", ["--only", "pwsh"], [BUNDLE], ['brew "powershell"']),
        (
            "install_pkgs_for_darwin",
            ["--skip", "shell,search,editor,ai,system,fonts"],
            [BUNDLE],
            [
                f'brew "{name}"'
                for name in ("gh", "git", "git-delta", "gron", "jq", "lazygit", "tig", "yq")
            ],
        ),
        # The tap comes with terraform, and nothing else
        ("install_pkgs_for_darwin", ["--only", "cloud"], [BUNDLE], BREWFILE_CLOUD_BATCHED),
        (
            "install_brew_basics_for_darwin",
            [],
            [BUNDLE],
            ['brew "go"', 'brew "uv"', 'brew "zsh"'],
        ),
        (
            "install_brew_basics_for_darwin",
            ["--upgrade", "--only", "go"],
            BUNDLE_UPGRADE,
            ['brew "go"'],
        ),
        (
            "install_brew_basics_for_darwin",
            ["--skip", "shell"],
            [BUNDLE],
            ['brew "go"', 'brew "uv"'],
        ),
    ],
    ids=[
        "cloud",
        "cloud-upgrade",
        "with-apps",
        "only-pwsh",
        "skip",
        "only-cloud",
        "basics",
        "only-go-upgrade",
        "basics-skip",
    ],
)
def test_brew_steps_bundle_the_packages_of_the_run(home, step, args, expected, lines):
    result = run_install_sh(DARWIN_PKGS_SCRIPT, home, step, *args)
    assert result.stdout.splitlines() == expected, result.stderr
    assert (home / "Brewfile").read_text().splitlines() == lines


def add_apps(home: Path) -> dict[str, str]:
    """Put the three apps there, with only iTerm2 from brew; returns the env that tells where brew
    keeps its records."""
    for app in ("Claude", "Docker", "iTerm"):
        (home / f"Applications/{app}.app").mkdir(parents=True)
    (home / "brew/Caskroom/iterm2").mkdir(parents=True)
    return {"HOMEBREW_PREFIX": str(home / "brew")}


@pytest.mark.parametrize("args", [[], ["--upgrade"]], ids=["install", "upgrade"])
def test_brew_gets_no_app_that_was_installed_by_hand(home, args):
    env = add_apps(home)
    args = ["install_pkgs_for_darwin", "--only", "ai,apps", *args]
    result = run_install_sh(DARWIN_PKGS_SCRIPT, home, *args, env=env)
    assert result.returncode == 0, result.stderr
    casks = ["claude-code@latest", "copilot-cli", "iterm2"]
    assert (home / "Brewfile").read_text().splitlines() == [f'cask "{name}"' for name in casks]


def test_brew_updates_once_per_run(home):
    script = DARWIN_PKGS_SCRIPT + "install_pkgs_for_darwin\n"
    result = run_install_sh(script, home, "install_brew_basics_for_darwin", "--upgrade")
    assert result.stdout.splitlines() == [*BUNDLE_UPGRADE, BUNDLE_UPGRADE[1]], result.stderr


@pytest.mark.parametrize("args", [[], ["--skip", "ai"]], ids=["default", "skip-ai"])
def test_install_pkgs_for_darwin_replaces_the_claude_code_cask(home, args):
    env = {"BREW_CASKS": "claude-code"}
    result = run_install_sh(DARWIN_PKGS_SCRIPT, home, "install_pkgs_for_darwin", *args, env=env)
    replaced = [
        "Replacing the claude-code cask with claude-code@latest...",
        # first, so a failed download does not leave the machine without claude
        "brew fetch --cask claude-code@latest",
        "brew uninstall --cask claude-code",
    ]
    assert result.stdout.splitlines() == [*([] if args else replaced), BUNDLE], result.stderr
    assert ('cask "claude-code@latest"' in (home / "Brewfile").read_text()) is not args


def test_brewfile_cloud_upgrades_gcloud():
    # brew only upgrades a cask that updates itself when it is greedy
    assert BREWFILE_CLOUD_BATCHED != BREWFILE_CLOUD


# uv is a fake executable in ~/.local/bin, where the uv installer would have put it
UBUNTU_PKGS_SCRIPT = f"""
source "$1"
{SELECT}
DETECTED_OS=Linux
step="$2"
shift 2
add_gh_apt_repo() {{ echo "gh apt repo"; }}
add_claude_apt_repo() {{ echo "claude apt repo"; }}
add_cloud_apt_repos() {{ echo "cloud apt repos"; }}
sudo() {{ echo "sudo $*"; }}
load_env
select_packages "$@"
"${{step}}"
"""


def apt_packages(name: str = "apt-packages.txt") -> list[str]:
    text = (ROOT / "packages" / name).read_text()
    return [word for line in text.splitlines() for word in line.split("#", 1)[0].split()]


@pytest.mark.parametrize(
    ("args", "token", "receipt", "expected_uv"),
    [
        ([], None, True, ["uv found, skip install"]),
        (["--upgrade"], None, True, ["Updating uv...", "token= uv self update"]),
        (["--upgrade"], "t0k", True, ["Updating uv...", "token=t0k uv self update"]),
        # pipx and pip install --user put uv there too, and that one refuses to update itself
        (["--upgrade"], None, False, ["uv found, skip install"]),
    ],
    ids=["install", "upgrade", "upgrade-token", "upgrade-pipx"],
)
def test_install_pkgs_for_ubuntu_upgrades_only_with_flag(home, args, token, receipt, expected_uv):
    uv = home / ".local/bin/uv"
    uv.parent.mkdir(parents=True)
    uv.write_text('#!/bin/sh\necho "token=${UV_GITHUB_TOKEN:-} uv $*"\n')
    uv.chmod(0o755)
    if receipt:
        (home / ".config/uv").mkdir(parents=True)
        (home / ".config/uv/uv-receipt.json").write_text("{}")
    env = {"GH_TOKEN": token} if token else None

    result = run_install_sh(UBUNTU_PKGS_SCRIPT, home, "install_pkgs_for_ubuntu", *args, env=env)

    flags = "-y" if args else "-y --no-upgrade"
    install = f"sudo env DEBIAN_FRONTEND=noninteractive apt-get install {flags}"
    assert result.stdout.splitlines() == [
        f"{install} {' '.join(apt_packages())}",
        *expected_uv,
    ], result.stderr


def test_install_pkgs_for_ubuntu_takes_only_the_groups_of_the_run(home):
    result = run_install_sh(
        UBUNTU_PKGS_SCRIPT, home, "install_pkgs_for_ubuntu", "--only", "search,system"
    )
    # uv belongs to the core group, which is already there
    assert result.stdout.splitlines() == [
        "sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-upgrade"
        " bat bind9-dnsutils btop fd-find hyperfine netcat-openbsd openssl ripgrep tree zoxide"
    ], result.stderr


@pytest.mark.parametrize(
    ("args", "repos"),
    [
        ([], ["gh apt repo", "claude apt repo"]),
        (["--cloud"], ["gh apt repo", "claude apt repo", "cloud apt repos"]),
        (["--skip", "git"], ["claude apt repo"]),
        (["--skip", "git,ai"], []),
        (["--only", "cloud"], ["cloud apt repos"]),
    ],
    ids=["default", "cloud", "skip-git", "skip-both", "only-cloud"],
)
def test_refresh_apt_updates_once_for_all_repos(home, args, repos):
    result = run_install_sh(UBUNTU_PKGS_SCRIPT, home, "refresh_apt", *args)
    assert result.stdout.splitlines() == [*repos, "sudo apt-get update -y"], result.stderr


UBUNTU_CLOUD_PKGS_SCRIPT = f"""
source "$1"
{SELECT}
DETECTED_OS=Linux
shift
apt_suite() {{ echo S; }}
add_apt_repo() {{ echo "repo $1 $2 $3 | $4"; }}
sudo() {{ echo "sudo $*"; }}
select_packages --cloud "$@"
add_cloud_apt_repos
install_cloud_pkgs_for_ubuntu
"""


@pytest.mark.parametrize("args", [[], ["--upgrade"]], ids=["install", "upgrade"])
def test_install_cloud_pkgs_for_ubuntu(home, args):
    result = run_install_sh(UBUNTU_CLOUD_PKGS_SCRIPT, home, *args)

    packages = apt_packages("apt-cloud-packages.txt")
    # install_aws_cli_for_ubuntu runs right after, and checks and unzips the AWS installer
    assert {"gpgv", "unzip"} <= set(packages)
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


# The source line goes through `sudo tee > /dev/null`, so the stubs report on stderr
ADD_APT_REPO_SCRIPT = """
source "$1"
APT_KEYRING_DIR="$2"
UPGRADE="$3"
WORK_DIR=/nonexistent
mktemp() { echo /tmp/key; }
curl() { echo "curl $*" >&2; }
dpkg() { echo arm64; }
sudo() { echo "sudo $*" >&2; [[ "$1" != tee ]] || cat >&2; }
add_apt_repo app-env-installer-test app-env-installer-test.asc https://example.com/key \\
    "https://example.com/apt stable main"
"""


@pytest.mark.parametrize(
    ("installed", "upgrade", "downloads"),
    # vendors replace their keys, so --upgrade gets the current one
    [(False, 0, True), (True, 0, False), (True, 1, True)],
    ids=["missing", "installed", "upgrade"],
)
def test_add_apt_repo_installs_key_then_writes_source(
    tmp_path, home, installed, upgrade, downloads
):
    keyring = tmp_path / "app-env-installer-test.asc"
    if installed:
        keyring.write_text("key")
    result = run_install_sh(ADD_APT_REPO_SCRIPT, home, str(tmp_path), str(upgrade))
    assert result.returncode == 0
    key = [
        f"sudo mkdir -p -m 755 {tmp_path}",
        f"curl {CURL_OPTS} -fsSL -o /tmp/key https://example.com/key",
        f"sudo install -m 0644 /tmp/key {keyring}",
    ]
    assert result.stderr.splitlines() == [
        *(key if downloads else []),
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
verify_signature() { echo "verify $*"; return "${VERIFY_STATUS:-0}"; }
unzip() { echo "unzip $*"; }
sudo() { echo "sudo $*"; }
parse_args "$@"
install_aws_cli_for_ubuntu
"""
AWS_CLI_CHECK = [
    "Installing the latest AWS CLI v2 to /usr/local/aws-cli...",
    "curl https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip",
    "curl https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip.sig",
    "verify packages/aws-cli.asc /nonexistent/awscliv2.zip.sig /nonexistent/awscliv2.zip",
]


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
            *AWS_CLI_CHECK,
            "unzip -q /nonexistent/awscliv2.zip -d /nonexistent",
            f"sudo /nonexistent/aws/install --bin-dir {release_bin}"
            " --install-dir /usr/local/aws-cli --update",
        ]
        if installs
        else [f"AWS CLI {KEEP}"]
    )
    assert result.stdout.splitlines() == expected, result.stderr


def test_install_aws_cli_stops_at_a_bad_signature(tmp_path, home):
    result = run_install_sh(AWS_CLI_SCRIPT, home, str(tmp_path), env={"VERIFY_STATUS": "1"})
    assert (result.returncode, result.stdout.splitlines()) == (1, AWS_CLI_CHECK), result.stderr


def test_aws_cli_key_is_the_one_aws_documents():
    armor = (ROOT / "packages/aws-cli.asc").read_text().split("\n\n", 1)[1].split("\n=")[0]
    key = base64.b64decode(armor)
    # The fingerprint is the SHA-1 of the first packet: 0x99, its length in two bytes and the key
    assert key[0] == 0x99
    fingerprint = hashlib.sha1(key[: 3 + int.from_bytes(key[1:3])]).hexdigest()
    assert fingerprint.upper() == "FB5DB77FD5C118B80511ADA8A6310ACC4672475C"


# A key made for this test, whose expiry date was in 2020, and its signature of "signed\n"
TEST_KEY = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----

xjMEXgvhABYJKwYBBAHaRw8BAQdAdXV8zYgge44DX+VC29tqvAb20WIWiyCLLR/D
EGC0G9vNB2V4cGlyZWTCigQTFgoAMgUCXgvhAAIbAwUJAeEzgAILCQIVCgIWAAIe
ARYhBGjL8BVll7qGDU/bObeNgCD0GxbLAAoJELeNgCD0GxbLpj8A/0I8aDwNorRd
mmr4f/HRyfU6HH+MwQtOejoLwmQjSpXLAP4vY5cOy0htnripTn4QXpYw8eytQ3WN
g1ygd//OIpvXAA==
=Tiay
-----END PGP PUBLIC KEY BLOCK-----
"""
TEST_SIGNATURE = (
    "wnUEABYKAB0FAmsxBIgWIQRoy/AVZZe6hg1P2zm3jYAg9BsWywAKCRC3jYAg9BsWyxvSAP94vwDEXhVi"
    "VjzHXrRdLz/EPt3h5dVSrIHH0DpuOtMRQQD+NKIVMjh5yUyXBMaeL24SNBMb/CNopFrPAqJ9kY0Jig8="
)


@pytest.mark.skipif(shutil.which("gpgv") is None, reason="gpgv is not installed")
@pytest.mark.parametrize(
    ("ours", "data", "accepted"),
    # good although the key has expired, as packages/aws-cli.asc will once AWS extends its key again
    [(True, "signed\n", True), (True, "changed\n", False), (False, "signed\n", False)],
    ids=["good", "changed", "other-key"],
)
def test_verify_signature(tmp_path, home, ours, data, accepted):
    key, signature, signed = (tmp_path / name for name in ("key.asc", "data.sig", "data"))
    key.write_text(TEST_KEY if ours else (ROOT / "packages/aws-cli.asc").read_text())
    signature.write_bytes(base64.b64decode(TEST_SIGNATURE))
    signed.write_text(data)
    script = 'source "$1"; WORK_DIR="$2"; verify_signature "$3" "$4" "$5"; echo accepted'
    paths = (str(path) for path in (tmp_path, key, signature, signed))
    result = run_install_sh(script, home, *paths)
    assert (result.returncode == 0) is accepted, result.stderr
    assert result.stdout == ("accepted\n" if accepted else "")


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
        # far more than a pipe holds, so a reader that stops after the first line makes this fail
        *VERSION*) printf 'go1.99.1\\ntime %0300000d\\n' 0 ;;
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
        assert lines[2:4] == [
            "sudo rm -rf /nonexistent/go.new",
            "sudo mkdir -p -m 755 /nonexistent/go.new",
        ]
        assert re.fullmatch(
            r"sudo tar -C /nonexistent/go.new --strip-components=1 --no-same-owner"
            rf" -xzf /\S+/{re.escape(GO_TARBALL)}",
            lines[4],
        )
        assert lines[5:] == [
            "sudo rm -rf /nonexistent/go",
            "sudo mv /nonexistent/go.new /nonexistent/go",
        ]
    else:
        assert result.returncode != 0
        # nothing replaces /usr/local/go unless the tarball is verified
        assert not any(line.startswith("sudo") for line in lines)
        if outcome == "no-checksum":
            assert f"Error: Cannot find checksum for {GO_TARBALL}" in result.stderr


def make_tarball(path: Path, files: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))


@pytest.mark.parametrize("complete", [True, False], ids=["complete", "cut-short"])
def test_unpack_root_never_leaves_a_partial_directory(tmp_path, home, complete):
    tarball = tmp_path / "go.tar.gz"
    make_tarball(tarball, {"go/bin/go": b"new", "go/src/fmt.go": os.urandom(100_000)})
    if not complete:
        tarball.write_bytes(tarball.read_bytes()[:50_000])
    root = tmp_path / "root"
    for path in (root / "bin/go", root / "old", tmp_path / "root.new/left-by-an-interrupted-run"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("old")

    script = 'source "$1"; sudo() { "$@"; }; unpack_root "$2" "$3"'
    result = run_install_sh(script, home, str(tarball), str(root))

    files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    if complete:
        assert result.returncode == 0, result.stderr
        assert files == ["bin/go", "src/fmt.go"]
        assert not (tmp_path / "root.new").exists()
    else:
        assert result.returncode != 0
        assert files == ["bin/go", "old"]
        assert (root / "bin/go").read_text() == "old"


NEOVIM_SCRIPT = """
source "$1"
PATH="$2"
NVIM_ROOT="$3"
RELEASE_BIN_DIR="$4"
github_latest_tag() { echo v9.9.9; }
sudo() { echo "sudo $*"; "$@"; }
install_neovim_for_ubuntu
"""


def test_install_neovim_links_a_copy_that_an_interrupted_run_left_unlinked(tmp_path, home):
    path = tool_path(tmp_path, "sort", "head", "ln")
    root, release_bin = tmp_path / "nvim", tmp_path / "release-bin"
    (root / "bin").mkdir(parents=True)
    release_bin.mkdir()
    (root / "bin/nvim").write_text("#!/bin/sh\necho NVIM v9.9.9\n")
    (root / "bin/nvim").chmod(0o755)
    args = [path, str(root), str(release_bin)]

    result = run_install_sh(NEOVIM_SCRIPT, home, *args)
    assert result.stdout.splitlines() == [
        f"nvim 9.9.9 {LATEST}",
        f"sudo ln -sf {root}/bin/nvim {release_bin}/nvim",
    ], result.stderr
    assert (release_bin / "nvim").resolve() == (root / "bin/nvim").resolve()

    # already linked: no sudo
    result = run_install_sh(NEOVIM_SCRIPT, home, *args)
    assert result.stdout.splitlines() == [f"nvim 9.9.9 {LATEST}"], result.stderr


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
    make_tarball(tarball, {"tool/doc/tool.1": b"", f"tool/{source}": b"x"})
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
PLAN_STEPS_SCRIPT = f"""
source "$1"
{SELECT}
DETECTED_OS="$2"
shift 2
select_packages "$@"
plan_steps
for step in "${{STEPS[@]%%|*}}"; do
    declare -F "${{step}}" > /dev/null || echo "undefined ${{step}}"
    echo "${{step}}"
done
"""
CLOUD_STEPS = ["install_cloud_pkgs_for_ubuntu", "install_aws_cli_for_ubuntu"]


def ubuntu_steps(*cloud: str) -> list[str]:
    # The login shell and the dotfiles come before the slow package steps
    return [
        "refresh_apt",
        "install_pkgs_for_ubuntu",
        "change_default_shell_to_zsh",
        "link_debian_renamed_tools",
        "install_go_for_ubuntu",
        "setup_python",
        "start_go_tools",
        "link_dotfiles",
        "install_release_tools_for_ubuntu",
        "install_neovim_for_ubuntu",
        *cloud,
        "install_fonts",
        "wait_go_tools",
    ]


DARWIN_STEPS = [
    "install_brew_basics_for_darwin",
    "change_default_shell_to_zsh",
    "setup_python",
    "start_go_tools",
    "link_dotfiles",
    "install_pkgs_for_darwin",
    "wait_go_tools",
]


@pytest.mark.parametrize(
    ("os_name", "args", "steps"),
    [
        ("Darwin", ["--cloud"], DARWIN_STEPS),
        ("Linux", ["--upgrade"], ubuntu_steps()),
        ("Linux", ["--cloud"], ubuntu_steps(*CLOUD_STEPS)),
        (
            "Darwin",
            ["--skip", "shell,go"],
            ["install_brew_basics_for_darwin", "setup_python", "install_pkgs_for_darwin"],
        ),
        (
            "Linux",
            ["--skip", "shell,go,fonts,editor,search"],
            [
                "refresh_apt",
                "install_pkgs_for_ubuntu",
                "setup_python",
                "install_release_tools_for_ubuntu",
            ],
        ),
        # Nothing runs next to the Go tools, so they build in the foreground
        (
            "Darwin",
            ["--only", "go"],
            ["install_brew_basics_for_darwin", "setup_python", "run_go_tools"],
        ),
        ("Linux", ["--only", "go"], ["install_go_for_ubuntu", "setup_python", "run_go_tools"]),
        ("Darwin", ["--only", "cloud"], ["install_pkgs_for_darwin"]),
        ("Linux", ["--only", "cloud"], ["refresh_apt", *CLOUD_STEPS]),
        (
            "Darwin",
            ["--only", "shell"],
            [
                "install_brew_basics_for_darwin",
                "change_default_shell_to_zsh",
                "setup_python",
                "link_dotfiles",
                "install_pkgs_for_darwin",
            ],
        ),
        (
            "Linux",
            ["--only", "fonts"],
            ["refresh_apt", "install_pkgs_for_ubuntu", "setup_python", "install_fonts"],
        ),
        # Homebrew installs them, without install.py
        ("Darwin", ["--only", "fonts"], ["install_pkgs_for_darwin"]),
    ],
    ids=lambda value: "-".join(value) if value and value[0].startswith("--") else "",
)
def test_plan_steps_leaves_out_what_has_nothing_to_do(home, os_name, args, steps):
    result = run_install_sh(PLAN_STEPS_SCRIPT, home, os_name, *args)
    assert result.stdout.splitlines() == steps, result.stderr


# uname -r reports kernel $3; $4 has the lines of installed_sources (there, not installed:
# read_versions has a local of that name)
SHOW_PACKAGES_SCRIPT = f"""
source "$1"
{SELECT}
DETECTED_OS="$2"
kernel="$3"
there="$4"
shift 4
uname() {{ echo "${{kernel}}"; }}
if [[ "${{there}}" != all ]]; then installed_sources() {{ echo "${{there}}"; }}; fi
select_packages "$@"
show_packages
"""
KERNEL = "6.8.0-31-generic"
WSL_KERNEL = "6.6.87.2-microsoft-standard-WSL2"


def read_list(output: str) -> tuple[list[str], dict[str, bool], str]:
    """What show_packages printed: the groups, whether each "name version" is installed, and the
    groups that are not in this run."""
    header, *lines = output.splitlines()
    assert header == "    Packages (+ is not installed yet):"
    left_out = "    Not in this run: "
    rest = lines.pop().removeprefix(left_out) if lines[-1].startswith(left_out) else ""
    groups, items = [], {}
    for line in lines:
        if item := re.fullmatch(r" {6}([ +]) (\S.*?) {2,}\S.*", line):
            # neither an item nor a group heading comes twice
            assert item[2] not in items
            items[item[2]] = item[1] == " "
        else:
            group = re.fullmatch(r" {6}\S.* \[(\w+)\]", line)[1]
            assert group not in groups
            groups.append(group)
    return groups, items, rest


@pytest.mark.parametrize(
    ("os_name", "kernel", "args", "shown", "hidden", "left_out"),
    [
        (
            "Darwin",
            "27.3.0",
            [],
            ["dotfiles", "oh-my-zsh", "fd", "gopls", "Claude Desktop", "uv", "Meslo"],
            ["curl", "make", "Windows Terminal", "PSFzf", "aws", "iTerm2", "PowerShell 7"],
            "cloud apps pwsh",
        ),
        ("Darwin", "27.3.0", ["--cloud"], ["fd", "aws", "terraform"], ["curl"], "apps pwsh"),
        (
            "Linux",
            KERNEL,
            ["--upgrade"],
            [
                "dotfiles",
                "oh-my-zsh",
                "fd",
                "neovim",
                "gopls",
                "curl",
                "uv",
                "Copilot CLI",
                "Meslo",
            ],
            ["Claude Desktop", "Windows Terminal", "PSFzf", "aws"],
            # the other optional groups have nothing for Ubuntu
            "cloud",
        ),
        # Windows Terminal renders WSL with the fonts installed on Windows
        ("Linux", WSL_KERNEL, ["--cloud"], ["fd", "aws"], ["Meslo", "Mononoki"], ""),
    ],
    ids=["darwin", "darwin-cloud", "linux", "wsl-cloud"],
)
def test_show_packages_lists_those_of_this_os(home, os_name, kernel, args, shown, hidden, left_out):
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, os_name, kernel, "", *args)
    groups, items, rest = read_list(result.stdout)
    assert set(shown) <= set(items)
    assert not set(hidden) & set(items)
    assert groups == DEFAULT_GROUPS.split() + ["cloud"] * ("--cloud" in args)
    assert rest == left_out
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
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, os_name, KERNEL, "all", "--only", only)
    assert read_list(result.stdout) == ([only], {f"{item} 1.0": True for item in items}, "")


def test_show_packages_names_the_groups_left_out(home):
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, "Darwin", "", "all", "--skip", "ai,go")
    groups, _, left_out = read_list(result.stdout)
    assert " ".join(groups) == "core shell search data git editor system fonts", result.stderr
    assert left_out == f"go ai {OPTIONAL_GROUPS}"


def test_show_packages_marks_what_is_missing_and_shows_versions(home):
    # brew lists the tap's terraform by its short name; "-" stands for no version
    installed = "dotfiles:all -\nbrew:fd 10.5.2\nbrew:terraform 1.15.3\ncask:azure-cli-x 1"
    result = run_install_sh(SHOW_PACKAGES_SCRIPT, home, "Darwin", "", installed, "--cloud")
    items = read_list(result.stdout)[1]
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
defaults() { [[ "$*" == "read ${HOME}/Applications/Docker.app/Contents/Info "* ]] && echo 4.95.0; }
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
        (
            "Darwin",
            [
                "brew:bash-completion 1.3",
                "brew:fd 10.5.2",
                "cask:claude 20.3155.1",
                # installed by hand, one with a version that cannot be read
                "cask:docker-desktop 4.95.0",
                "cask:iterm2 -",
            ],
        ),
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
    for app in ("Claude", "Docker", "iTerm"):
        (home / f"Applications/{app}.app").mkdir(parents=True)
    (home / "brew/Caskroom/claude").mkdir(parents=True)
    env = {"HOMEBREW_PREFIX": str(home / "brew")}

    result = run_install_sh(INSTALLED_SOURCES_SCRIPT, home, os_name, str(release_bin), env=env)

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
    result = run_install_sh('source "$1"; shift; print_list "$@"', home, "  1 [x] ", *items)
    first, *rest = result.stdout.splitlines()
    assert rest and all(len(line) <= 80 for line in [first, *rest]), result.stderr
    assert first.startswith("  1 [x] package-0 1.2.0, ")
    # the other lines are indented like the first item
    assert all(re.match(r" {8}\S", line) for line in rest)
    assert " ".join([first[8:], *map(str.strip, rest)]) == ", ".join(items)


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
    path = tool_path(tmp_path, "cat", "dirname", "mktemp", "rm")
    result = run_install_sh(MAIN_SCRIPT, home, path, *args)
    assert result.returncode == 0, result.stderr
    heading, packages, *rest = result.stdout.splitlines()
    assert packages == "    Packages (+ is not installed yet):"
    assert "      + fd                        Find files by name (replaces find)" in rest
    if args == ["--list"]:
        assert heading == "==> App-env-installer: what gets installed on macOS"
        # the list is all there is: no step ran
        assert rest[-1] == f"    Not in this run: {OPTIONAL_GROUPS}"
    else:
        mode = "upgrade" if args else "install"
        assert heading == f"==> App-env-installer: {mode} on macOS"
        changes = rest.index("steps: 7") + 1
        assert rest[changes : changes + 3] == ["", "    Installed (1):", "      fd 10.5.2"]


@pytest.mark.skipif(sys.platform != "darwin", reason="only macOS still has bash 3.2")
def test_main_prints_no_errors_under_the_bash_of_macos(tmp_path, home):
    # its ERR trap also fires for a $(...) that fails inside an if
    path = tool_path(tmp_path, "cat", "dirname", "mktemp", "rm")
    env = {"PATH": f"/bin:{os.environ['PATH']}"}
    result = run_install_sh(MAIN_SCRIPT, home, path, "--list", env=env)
    assert (result.returncode, result.stderr) == (0, "")


SKIPPED_APPS = """
    Skipped, because these apps were installed by hand, not by Homebrew:
{apps}
    install.sh does not change or upgrade them; update them in the app itself.
"""


@pytest.mark.parametrize(
    ("args", "apps"),
    [
        (["--list"], ["Claude Desktop            {home}/Applications/Claude.app"]),
        (
            ["--with", "apps", "--dry-run"],
            [
                "Claude Desktop            {home}/Applications/Claude.app",
                "Docker Desktop 4.95.0     {home}/Applications/Docker.app",
            ],
        ),
        # those of this run only
        (["--skip", "ai", "--list"], []),
    ],
    ids=["list", "with-apps", "skip"],
)
def test_main_names_the_apps_that_were_installed_by_hand(tmp_path, home, args, apps):
    env = add_apps(home)
    versions = (
        'installed_sources() { printf "%s\\n" "cask:claude -" "cask:docker-desktop 4.95.0"; }'
    )
    script = MAIN_SCRIPT.replace("run_steps()", f"{versions}\nrun_steps()")
    path = tool_path(tmp_path, "cat", "dirname", "mktemp", "rm")
    result = run_install_sh(script, home, path, *args, env=env)
    assert result.returncode == 0, result.stderr
    if apps:
        lines = "\n".join(f"      {app.format(home=home)}" for app in apps)
        assert SKIPPED_APPS.format(apps=lines) in result.stdout
        # they count as installed
        assert "      + Claude Desktop" not in result.stdout
    else:
        assert "Skipped" not in result.stdout


@pytest.mark.parametrize(
    "args", [[], ["--upgrade"], ["--dry-run"]], ids=lambda args: " ".join(args)
)
def test_main_stops_when_there_is_nothing_to_install(tmp_path, home, args):
    env = add_apps(home)
    # now brew has none of them
    (home / "brew/Caskroom/iterm2").rmdir()
    versions = 'installed_sources() { printf "%s 1.0\\n" ${ITEM_SOURCES[*]}; }'
    script = MAIN_SCRIPT.replace("run_steps()", f"{versions}\nrun_steps()")
    path = tool_path(tmp_path, "cat", "dirname", "mktemp", "rm")
    result = run_install_sh(script, home, path, "--only", "apps", *args, env=env)
    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.endswith("in the app itself.\n\n==> Nothing to install.\n")
    assert "steps:" not in result.stdout


@pytest.mark.parametrize(
    ("args", "env", "menu"),
    [([], {}, True), (["-y"], {}, False), (["--upgrade"], {}, False), ([], {"CI": "true"}, False)],
    ids=["no-options", "yes", "upgrade", "ci"],
)
def test_main_shows_the_menu_only_without_options(tmp_path, home, args, env, menu):
    path = tool_path(tmp_path, "cat", "dirname", "mkdir", "mktemp", "rm")
    output = run_install_sh_on_a_terminal(MAIN_SCRIPT, home, path, *args, keys="10\n\n", env=env)
    assert ("Groups to install" in output) is menu
    # drawn over the first one
    assert (re.search(r"\x1b\[\d+A\x1b\[J\n    Groups to install", output) is not None) is menu
    assert (home / CHOICE_FILE).exists() is menu
    assert ("Not in this run: cloud" in output) is not menu
    assert "steps: 7" in output


def test_main_names_the_saved_choice(tmp_path, home):
    write_choice(home, "-ai\n")
    path = tool_path(tmp_path, "cat", "dirname", "mktemp", "rm")
    result = run_install_sh(MAIN_SCRIPT, home, path, "--upgrade")
    lines = result.stdout.splitlines()
    assert lines[1:3] == [
        f"    Using the groups saved in ~/{CHOICE_FILE}.",
        "    To change them, run install.sh without options.",
    ], result.stderr
    assert f"    Not in this run: ai {OPTIONAL_GROUPS}" in lines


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
local_account="$3"
grep() { return 0; }
id() { echo alice; }
uname() { echo Linux; }
getent() { [[ "$*" == "-s files passwd alice" && -n "${local_account}" ]]; }
login_shell() { echo "${current}"; }
sudo() { echo "sudo $*"; }
change_default_shell_to_zsh
"""


@pytest.mark.parametrize(
    ("current", "local_account"),
    [("zsh", True), ("/bin/bash", True), ("/bin/bash", False)],
    ids=["already", "change", "directory-account"],
)
def test_change_default_shell_to_zsh(home, current, local_account):
    zsh = shutil.which("zsh")
    if zsh is None:
        pytest.skip("zsh is not installed")
    current = zsh if current == "zsh" else current
    result = run_install_sh(CHSH_SCRIPT, home, current, "yes" if local_account else "")
    if current == zsh:
        expected = [f"Default shell is already {zsh}, skip chsh"]
    elif local_account:
        expected = [f"Changing default shell to {zsh}...", f"sudo chsh -s {zsh} alice"]
    else:
        # chsh would fail, and end the run
        expected = [
            "alice is not in /etc/passwd (LDAP, AD, ...), skip chsh; "
            f"have its login shell set to {zsh} where the account is managed"
        ]
    assert (result.returncode, result.stdout.splitlines()) == (0, expected), result.stderr


STEPS_SCRIPT = """
source "$1"
shift
first() { echo "first ran"; }
second() { echo "second ran"; }
broken() { false; }
trap 'on_error $? ${LINENO}' ERR
print_plan "$@"
run_steps "$@"
"""


def test_steps_are_planned_then_numbered_then_summed_up(home):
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


# main itself with the options after $2, its steps replaced; $2 is what the second one runs
THREE_STEPS_SCRIPT = """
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
main "$@"
"""


@pytest.mark.parametrize(("command", "code"), [("false", 1), ("exit 3", 3)], ids=["fail", "exit"])
def test_main_sums_up_the_steps_when_one_fails(tmp_path, home, command, code):
    work = tmp_path / "work"
    work.mkdir()
    result = run_install_sh(THREE_STEPS_SCRIPT, home, command, env={"TMPDIR": str(work)})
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


LOG_START = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d install\.sh --log install\.log --only git"


@pytest.mark.parametrize(
    ("command", "code"),
    [("echo output; echo error >&2", 0), ("false", 1), ("exit 3", 3)],
    ids=["ok", "fail", "exit"],
)
def test_main_logs_the_output_and_passes_on_the_exit_code(home, command, code):
    log = home / "install.log"
    log.write_text("an earlier run\n")
    # relative to where install.sh is started, not to the repo that it changes to
    script = f'cd "${{HOME}}"\n{THREE_STEPS_SCRIPT}\necho "main returned"'
    result = run_install_sh(script, home, command, "--log", "install.log", "--only", "git")
    assert result.returncode == code
    assert result.stderr == ""
    earlier, start, *logged = log.read_text().splitlines()
    assert (earlier, logged) == ("an earlier run", result.stdout.splitlines())
    assert re.fullmatch(LOG_START, start)
    if code == 0:
        assert logged[logged.index("==> [2/3] Second step") + 1 :][:2] == ["output", "error"]
        assert "==> Done in" in result.stdout
    else:
        # the error and the summary, which go to stderr
        assert "Error: step [2/3] Second step failed" in logged or command == "exit 3"
        assert re.search(r"2\. failed +0m\d+s  Second step", result.stdout)
        assert "third ran" not in result.stdout


def test_main_keeps_colors_out_of_the_log(tmp_path, home):
    log = tmp_path / "install.log"
    colored, plain = (
        run_install_sh_on_a_terminal(THREE_STEPS_SCRIPT, home, ":", *args, keys="")
        for args in (["-y"], ["--log", str(log)])
    )
    assert "\x1b[1;36m==> [1/3] First step" in colored
    assert "\x1b" not in plain
    assert log.read_text().split("\n", 1)[1] == plain


def test_main_refuses_a_log_it_cannot_write(tmp_path, home):
    log = tmp_path / "missing" / "install.log"
    result = run_install_sh(THREE_STEPS_SCRIPT, home, ":", "--log", str(log))
    assert result.returncode == 2
    assert f"Error: Cannot write to {log}" in result.stderr
    # before any step ran
    assert result.stdout == ""


def test_dry_run_prints_the_steps_and_changes_nothing(home):
    script = f"{SELECT}\ndetect_os() {{ OS_LABEL=macOS; }}\nload_env() {{ :; }}"
    script = f'source "$1"\nshift\n{script}\nrun_steps() {{ echo "steps ran"; }}\nmain "$@"'
    before = sorted(home.iterdir())
    result = run_install_sh(script, home, "--dry-run", "--only", "shell")
    assert result.returncode == 0, result.stderr
    first, *lines = result.stdout.splitlines()
    assert first == "==> App-env-installer: install only shell on macOS (dry run)"
    steps = lines.index("    Steps:")
    assert lines[steps + 1 : steps + 5] == [
        "      1. Install missing zsh (Homebrew)",
        "      2. Make zsh the default shell",
        "      3. Set up Python",
        "      4. Run install.py (dotfiles, git repos)",
    ]
    # what install.py says about this home
    assert f"link {ROOT}/assets/editor/vimrc.vim -> {home}/.vimrc" in lines
    assert f"skip {home}/.zshrc: already linked" in lines
    assert "steps ran" not in lines
    assert lines[-1] == "==> Dry run: nothing was changed."
    assert sorted(home.iterdir()) == before


@pytest.mark.parametrize(
    ("os_name", "args", "actions"),
    [
        ("Darwin", [], "-d -g -t"),
        ("Linux", [], "-d -g -f -t"),
        ("Linux", ["--upgrade"], "-d -g -f -t --upgrade"),
        # install.py warns that --upgrade does nothing for the dotfiles
        ("Linux", ["--upgrade", "--only", "shell"], "-d -g"),
        ("Darwin", ["--only", "fonts,git"], None),
    ],
    ids=["macos", "ubuntu", "upgrade", "only-shell", "nothing"],
)
@pytest.mark.parametrize("ready", [True, False], ids=["venv", "no-venv"])
def test_dry_run_asks_install_py_about_its_steps(tmp_path, home, os_name, args, actions, ready):
    if ready:
        python = tmp_path / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\necho "python $@"\n')
        python.chmod(0o755)
    script = f'source "$1"\n{SELECT}\nDETECTED_OS="$2"\nrepo="$3"\nshift 3'
    script += '\nselect_packages "$@"\ncd "${repo}"\npreview_install_py'
    result = run_install_sh(script, home, os_name, str(tmp_path), *args)
    if actions is None:
        expected = ""
    elif ready:
        expected = f"\npython install.py {actions} -y --dry-run\n"
    else:
        expected = "\n    Python is not set up yet, so what install.py would do is not shown.\n"
    assert (result.returncode, result.stdout) == (0, expected), result.stderr
