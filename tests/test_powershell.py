import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import PwshGroupScheduling

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "assets/shell/profile.ps1"
INSTALL_PS1 = ROOT / "install.ps1"
PROXY = "http://proxy.example.com:8080"

# Even one at a time, pwsh on macOS runners now and then dies from SIGSEGV with no output; such a
# crash says nothing about the script under test, so run_pwsh starts it again
PWSH_ATTEMPTS = 3


@pytest.mark.parametrize(
    ("nodeid", "scope"),
    [
        ("tests/test_powershell.py::test_x[a]", "pwsh"),
        # nodeids are relative to the rootdir
        ("test_powershell.py::test_x", "pwsh"),
        ("tests/test_shell.py::test_y", "tests/test_shell.py::test_y"),
    ],
)
def test_conftest_runs_pwsh_tests_on_one_worker(nodeid, scope):
    # A broken grouping fails nothing else: the pwsh tests would just run side by side again
    scheduler = object.__new__(PwshGroupScheduling)
    assert scheduler._split_scope(nodeid) == scope


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


LOCAL_APP_DATA = "AppData/Local"

# pwsh keeps its module analysis cache under ~/.cache or in %LOCALAPPDATA%, i.e. under each test's
# fresh home, and would rebuild it on every start; the pwsh runs of one xdist worker share this one
MODULE_ANALYSIS_CACHE: Path


@pytest.fixture(scope="session", autouse=True)
def module_analysis_cache(tmp_path_factory):
    global MODULE_ANALYSIS_CACHE
    MODULE_ANALYSIS_CACHE = tmp_path_factory.mktemp("pwsh") / "ModuleAnalysisCache"


def run_pwsh(script: str, home: Path, *, path: str | None = None) -> subprocess.CompletedProcess:
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh is not installed")
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        # install.ps1 looks for fonts there, and this machine may have some
        "LOCALAPPDATA": str(home / LOCAL_APP_DATA),
        "PATH": path if path is not None else os.environ["PATH"],
        # pwsh would otherwise send telemetry when it starts; tests stay offline
        "POWERSHELL_TELEMETRY_OPTOUT": "1",
        "POWERSHELL_UPDATECHECK": "Off",
        "PSModuleAnalysisCachePath": str(MODULE_ANALYSIS_CACHE),
    }
    proxy_vars = ("USE_CORP_PROXY", "CORP_PROXY_URL", "CORP_NO_PROXY")
    for name in (*proxy_vars, "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        env.pop(name, None)
        env.pop(name.lower(), None)
    for _ in range(PWSH_ATTEMPTS):
        result = subprocess.run(
            [pwsh, "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        # negative: killed by a signal (POSIX only; Windows reports crashes as positive codes)
        if result.returncode >= 0:
            break
    return result


# What follows "$kind:" in packages/catalog.txt, in its order
def catalog_ids(kind: str) -> list[str]:
    return re.findall(rf"\b{kind}:(\S+)", (ROOT / "packages/catalog.txt").read_text())


# The elements of a PowerShell array literal: 'a', 'b'
def ps_list(names: list[str]) -> str:
    return ", ".join(f"'{name}'" for name in names)


@pytest.mark.parametrize("proxy", [False, True], ids=["plain", "proxy"])
def test_profile_prints_nothing(home, proxy):
    if proxy:
        (home / ".shell_local.ps1").write_text(
            f"$env:USE_CORP_PROXY = '1'\n$env:CORP_PROXY_URL = '{PROXY}'\n"
        )
    # An interactive pwsh imports PSReadLine before it runs the profile
    result = run_pwsh(f"Import-Module PSReadLine; . '{PROFILE}'", home)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_profile_without_optional_tools_prints_nothing(home):
    # Only pwsh's own directory: starship, zoxide, eza, bat, fd, delta are all missing
    pwsh_dir = str(Path(shutil.which("pwsh") or "pwsh").parent)
    result = run_pwsh(f". '{PROFILE}'", home, path=pwsh_dir)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


def test_profile_sets_proxy_and_starship_config(home):
    (home / ".shell_local.ps1").write_text(
        f"$env:USE_CORP_PROXY = '1'\n$env:CORP_PROXY_URL = '{PROXY}'\n"
    )
    script = f". '{PROFILE}'; $env:HTTPS_PROXY; $env:NO_PROXY; $env:STARSHIP_CONFIG"
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == [
        PROXY,
        "127.0.0.1,localhost",
        str(ROOT / "assets" / "starship" / "starship.toml"),
    ], result.stderr


def test_profile_appends_corp_no_proxy(home):
    (home / ".shell_local.ps1").write_text(
        f"$env:USE_CORP_PROXY = '1'\n$env:CORP_PROXY_URL = '{PROXY}'\n"
        "$env:CORP_NO_PROXY = '.corp.example.com'\n"
    )
    result = run_pwsh(f". '{PROFILE}'; $env:NO_PROXY", home)
    assert result.stdout.strip() == "127.0.0.1,localhost,.corp.example.com", result.stderr


@pytest.mark.parametrize("on_path", [False, True], ids=["missing", "later-on-path"])
def test_profile_puts_local_bin_first(home, on_path):
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    path = os.pathsep.join([os.environ["PATH"], str(local_bin)]) if on_path else None
    script = (
        f". '{PROFILE}'; $e = $env:PATH -split [IO.Path]::PathSeparator; "
        f"$e[0]; @($e | Where-Object {{ $_ -eq '{local_bin}' }}).Count"
    )
    result = run_pwsh(script, home, path=path)
    # first, and moved rather than duplicated
    assert result.stdout.splitlines() == [str(local_bin), "1"], result.stderr


@pytest.mark.parametrize("name", ["nvim.exe", "nvim.cmd"] if os.name == "nt" else ["nvim"])
def test_profile_uses_nvim_as_editor(tmp_path, home, name):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / name).touch()  # the profile only looks for the file
    pwsh_dir = str(Path(shutil.which("pwsh") or "pwsh").parent)
    script = (
        f". '{PROFILE}'; $env:VISUAL; $env:EDITOR; "
        "(Get-Alias vi).Definition; (Get-Alias vim).Definition; "
        "[bool](Get-Command vimdiff -CommandType Function -ErrorAction Ignore)"
    )
    result = run_pwsh(script, home, path=os.pathsep.join([str(bin_dir), pwsh_dir]))
    assert result.stdout.splitlines() == ["nvim"] * 4 + ["True"], result.stderr


def test_profile_sets_psreadline_options(home):
    script = (
        f"Import-Module PSReadLine; . '{PROFILE}'; $options = Get-PSReadLineOption; "
        "$options.EditMode; $options.HistorySearchCursorMovesToEnd"
    )
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == ["Emacs", "True"], result.stderr


# The Set-PSReadLineKeyHandler stub keeps the profile's handler, so the script can press both keys
PSFZF_SCRIPT = """
$env:PSModulePath = '{modules}' + [IO.Path]::PathSeparator + (Join-Path $PSHOME 'Modules')
Import-Module PSReadLine
function Set-PSReadLineKeyHandler($Chord, $ScriptBlock) {{
    $global:chords = $Chord
    $global:handler = $ScriptBlock
}}
. '{profile}'
"chords: $chords"
"loaded: $([bool](Get-Module PSFzf))"
if ($handler) {{
    & $handler ([ConsoleKeyInfo]::new([char]20, 'T', $false, $false, $true))
    & $handler ([ConsoleKeyInfo]::new([char]18, 'R', $false, $false, $true))
}}
"""
FAKE_PSFZF = """
function Set-PsFzfOption($PSReadlineChordProvider, $PSReadlineChordReverseHistory) {
    "options: $PSReadlineChordProvider $PSReadlineChordReverseHistory"
}
function Invoke-FzfPsReadlineHandlerProvider { 'pick a file' }
function Invoke-FzfPsReadlineHandlerHistory { 'pick from history' }
"""


@pytest.mark.parametrize(
    ("fzf", "module"),
    [(True, True), (False, True), (True, False)],
    ids=["installed", "no-fzf", "no-module"],
)
def test_profile_loads_psfzf_on_the_first_key_press(tmp_path, home, fzf, module):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if fzf:
        (bin_dir / ("fzf.exe" if os.name == "nt" else "fzf")).touch()
    modules = tmp_path / "modules"
    modules.mkdir()
    if module:
        (modules / "PSFzf").mkdir()
        (modules / "PSFzf" / "PSFzf.psm1").write_text(FAKE_PSFZF)
    pwsh_dir = str(Path(shutil.which("pwsh") or "pwsh").parent)
    script = PSFZF_SCRIPT.format(modules=modules, profile=PROFILE)
    result = run_pwsh(script, home, path=os.pathsep.join([str(bin_dir), pwsh_dir]))
    if fzf and module:
        expected = [
            "chords: Ctrl+t Ctrl+r",
            "loaded: False",
            "options: Ctrl+t Ctrl+r",
            "pick a file",
            "options: Ctrl+t Ctrl+r",
            "pick from history",
        ]
    else:
        expected = ["chords: ", "loaded: False"]
    assert result.stdout.splitlines() == expected, result.stderr


# Completers report what they received, so the test sees the COMP_LINE / COMP_POINT protocol
CLOUD_FAKES = {
    "nt": {
        "aws_completer.cmd": "@echo [%COMP_POINT%:%COMP_LINE%]\n",
        "terraform.cmd": "@echo [%COMP_POINT%:%COMP_LINE%]\n",
        "az.cmd": '@echo account>"%_ARGCOMPLETE_STDOUT_FILENAME%"\n',
    },
    "posix": {
        "aws_completer": '#!/bin/sh\necho "[$COMP_POINT:$COMP_LINE]"\n',
        "terraform": '#!/bin/sh\necho "[$COMP_POINT:$COMP_LINE]"\n',
        "az": '#!/bin/sh\necho account > "$_ARGCOMPLETE_STDOUT_FILENAME"\n',
    },
}


def test_profile_completes_cloud_clis(tmp_path, home):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in CLOUD_FAKES["nt" if os.name == "nt" else "posix"].items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    pwsh_dir = str(Path(shutil.which("pwsh") or "pwsh").parent)
    script = (
        f". '{PROFILE}'; "
        "(TabExpansion2 'aws s3 ' 7).CompletionMatches.CompletionText; "
        "(TabExpansion2 'terraform ' 10).CompletionMatches.CompletionText; "
        "(TabExpansion2 'az ' 3).CompletionMatches.CompletionText; "
        "[bool](Get-ChildItem Env:COMP_LINE, Env:COMP_POINT, Env:_ARGCOMPLETE -ErrorAction Ignore)"
    )
    result = run_pwsh(script, home, path=os.pathsep.join([str(bin_dir), pwsh_dir]))
    assert result.stdout.splitlines() == [
        "[7:aws s3 ]",
        "[10:terraform ]",
        "account",
        "False",
    ], result.stderr


def test_profile_removes_its_helpers(home):
    script = (
        f"Import-Module PSReadLine; . '{PROFILE}'; "
        "[bool](Get-Command Test-Command, Add-PathEntry -ErrorAction Ignore); "
        "[bool](Get-Variable shellLocal, localBin, goBin, openSslBin, psFzfDir, completer, "
        "completerExe -ErrorAction Ignore)"
    )
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == ["False", "False"], result.stderr


def test_install_ps1_dot_source_does_not_run_main(home):
    # Main would call winget; dot-sourcing must only define functions
    script = f". '{INSTALL_PS1}'; [bool](Get-Command Install-WingetPackage -ErrorAction Ignore)"
    result = run_pwsh(script, home, path="")
    assert (result.returncode, result.stdout.strip()) == (0, "True"), result.stderr


@pytest.mark.parametrize("code", [0, 3])
def test_install_ps1_invoke_native_fails_on_a_non_zero_exit_code(home, code):
    # Like bash's set -e: a failing native command must stop the script
    native, args = (
        ("cmd", ["/c", f"exit {code}"]) if os.name == "nt" else ("sh", ["-c", f"exit {code}"])
    )
    script = f". '{INSTALL_PS1}'; Invoke-Native {native} @({ps_list(args)}) 6>&1; 'after'"
    result = run_pwsh(script, home)
    if code == 0:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [f"> {native} {' '.join(args)}", "after"]
    else:
        assert result.returncode != 0
        assert "after" not in result.stdout
        assert "failed with exit code 3" in result.stderr


LOG_SCRIPT = """
. '{install}' -Log '{log}'
$say = "import sys; print('to stdout'); print(file=sys.stderr); print('to stderr', file=sys.stderr)"
Invoke-Logged $Log {{
    Write-Heading '==> heading'
    Invoke-Native '{python}' @('-c', $say)
    $output = Invoke-Native '{python}' @('-c', $say)
    Write-Host "captured: $output"
    {end}
}}
'after'
"""


@pytest.mark.parametrize("fails", [False, True], ids=["ok", "fail"])
def test_install_ps1_logs_the_output(tmp_path, home, fails):
    log = tmp_path / "install.log"
    log.write_text("an earlier run\n")
    end = f"Invoke-Native '{sys.executable}' @('-c', 'raise SystemExit(3)')" if fails else ""
    script = LOG_SCRIPT.format(install=INSTALL_PS1, log=log, python=sys.executable, end=end)
    result = run_pwsh(script, home)
    text = log.read_text(encoding="utf-8-sig")
    assert text.startswith("an earlier run\n")
    logged = [line for line in text.splitlines() if not line.startswith("> ")]
    start = logged.index("==> heading")
    said = ["to stdout", "", "to stderr"]
    # stderr is on the screen and in the log, but never part of the output that a caller reads
    assert sorted(logged[start + 1 : start + 4]) == sorted(said), result.stderr
    assert sorted(logged[start + 4 : start + 7]) == ["", "captured: to stdout", "to stderr"]
    shown = [line for line in result.stdout.splitlines() if not line.startswith("> ")]
    assert shown[:7] == logged[start : start + 7]
    if fails:
        assert result.returncode != 0
        # besides what PowerShell adds to a transcript: PS>TerminatingError(): ...
        errors = [line for line in logged if line.startswith("Error: ")]
        assert len(errors) == 1 and errors[0].endswith("failed with exit code 3")
        assert "after" not in shown
    else:
        assert result.returncode == 0, result.stderr
        # the transcript has ended
        assert shown[7:] == ["after"]
        assert "after" not in logged


def test_install_ps1_help_prints_usage_only(home):
    # No PATH: -Help must not reach winget or anything else
    result = run_pwsh(f". '{INSTALL_PS1}'; Main -Help", home, path="")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        "Usage: powershell -ExecutionPolicy Bypass -File .\\install.ps1"
    )
    assert "==>" not in result.stdout


DEFAULT_GROUPS = "core shell search data git editor go ai system fonts"


def read_list(output: str) -> tuple[list[str], dict[str, bool], str]:
    """What Main -List printed: the groups, whether each "name version" is installed, and the groups
    that are not in this run."""
    heading, packages, *lines = output.splitlines()
    assert heading == "==> App-env-installer: what gets installed on Windows"
    assert packages == "    Packages (+ is not installed yet):"
    left_out = "    Not in this run: "
    rest = lines.pop().removeprefix(left_out) if lines[-1].startswith(left_out) else ""
    groups, items = [], {}
    for line in lines:
        # nothing but groups and items is in between
        if item := re.fullmatch(r" {6}([ +]) (\S.*?) {2,}\S.*", line):
            items[item[2]] = item[1] == " "
        else:
            groups.append(re.fullmatch(r" {6}\S.* \[(\w+)\]", line)[1])
    return groups, items, rest


@pytest.mark.parametrize(
    ("flags", "shown", "hidden"),
    [
        ("", ["dotfiles", "Windows Terminal", "fd", "gopls", "PSFzf", "Meslo"], ["zsh", "aws"]),
        ("-Cloud", ["fd", "aws", "terraform"], ["oh-my-zsh", "tmux", "Claude Desktop"]),
    ],
    ids=["default", "cloud"],
)
def test_install_ps1_list_shows_the_windows_packages_only(home, flags, shown, hidden):
    # No PATH, so no winget and no go: the list still works, with nothing marked as installed
    stubs = "function Sync-SessionPath { }; function Get-PwshModuleVersion { }"
    result = run_pwsh(f". '{INSTALL_PS1}'; {stubs}; Main -List {flags} 6>&1", home, path="")
    groups, items, left_out = read_list(result.stdout)
    assert set(shown) <= set(items)
    assert not set(hidden) & set(items)
    cloud = flags == "-Cloud"
    assert " ".join(groups) == DEFAULT_GROUPS + (" cloud" if cloud else "")
    assert left_out == ("" if cloud else "cloud")
    line = "      + fd                        Find files by name (replaces find)"
    assert line in result.stdout.splitlines()
    assert not any(items.values())


# Everything counts as installed but $missing; $run and $packages are as Main sets them
SELECT = """
. '{install}'
$missing = @({missing})
function Get-InstalledVersion($Catalog) {{
    $versions = @{{}}
    foreach ($package in $Catalog) {{
        if ($missing -notcontains $package.Name) {{ $versions[$package.Source] = '1.0' }}
    }}
    $versions
}}
"""


@pytest.mark.parametrize(
    ("flags", "groups"),
    [
        ("-Skip ai,fonts", "core shell search data git editor go system"),
        # powershell -File passes a list as one string
        ("-Skip 'ai,fonts'", "core shell search data git editor go system"),
        ("-Skip cloud -Cloud", DEFAULT_GROUPS),
        ("-With cloud,ai -Skip fonts", f"{DEFAULT_GROUPS[:-6]} cloud"),
        ("-With 'cloud,ai'", f"{DEFAULT_GROUPS} cloud"),
        ("-Only Go", "go"),
        # in the order of the catalog
        ("-Only 'cloud, git'", "git cloud"),
    ],
)
def test_install_ps1_selects_groups(home, flags, groups):
    script = SELECT.format(install=INSTALL_PS1, missing="") + f"Main -List {flags} 6>&1"
    result = run_pwsh(script, home)
    shown, items, left_out = read_list(result.stdout)
    assert " ".join(shown) == groups, result.stderr
    assert all(items.values())
    everything = f"{DEFAULT_GROUPS} cloud".split()
    rest = [group for group in everything if group not in shown]
    assert left_out == ("" if "-Only" in flags else " ".join(rest))


def test_install_ps1_only_adds_what_is_missing_of_the_core_group(home):
    script = SELECT.format(install=INSTALL_PS1, missing="'uv', 'fd'") + "Main -List -Only data 6>&1"
    result = run_pwsh(script, home)
    assert read_list(result.stdout) == (["core", "data"], {"uv": False, "yq 1.0": True}, ""), (
        result.stderr
    )


CHOICE_FILE = ".config/app-env-installer/groups"


def write_choice(home: Path, text: str) -> None:
    (home / CHOICE_FILE).parent.mkdir(parents=True)
    (home / CHOICE_FILE).write_text(text)


@pytest.mark.parametrize(
    ("flags", "groups"),
    [
        ("", "core search data git editor go ai system fonts cloud"),
        ("-Skip ai,cloud", "core search data git editor go system fonts"),
        ("-With shell", f"{DEFAULT_GROUPS} cloud"),
        # the groups that are named, whatever was saved
        ("-Only shell,git", "shell git"),
    ],
    ids=["default", "skip", "with", "only"],
)
def test_install_ps1_starts_from_the_saved_groups(home, flags, groups):
    # as edited by hand: groups that cannot be left out or that do not exist, no last newline
    write_choice(home, "-core\n-gone\n+cloud\n-shell")
    script = SELECT.format(install=INSTALL_PS1, missing="") + f"Main -List {flags} 6>&1"
    result = run_pwsh(script, home)
    heading, *lines = result.stdout.splitlines()
    if "-Only" not in flags:
        saved, change, *lines = lines
        assert saved.replace("\\", "/") == f"    Using the groups saved in ~/{CHOICE_FILE}."
        assert change == "    To change them, run install.ps1 without options."
    shown = read_list("\n".join([heading, *lines]))[0]
    assert " ".join(shown) == groups, result.stderr


MENU_SCRIPT = (
    SELECT
    + """
$answers = [Collections.Queue] @({answers})
function Read-Host($Prompt) {{ Write-Host "${{Prompt}}:"; $answers.Dequeue() }}
function Assert-Windows {{ }}
function Invoke-Step($Steps) {{ Write-Host 'steps' }}
Main -Menu 6>&1
"""
)
MENU = """\
        [x] core    git, uv, jq, make, PowerShell 7
      1 [x] shell   dotfiles, starship, Windows Terminal, PSFzf
      2 [x] search  fd, ripgrep, fzf, zoxide, eza, bat
      3 [x] data    +yq
      4 [x] git     gh, delta, lazygit
      5 [x] editor  neovim, shellcheck, shfmt, actionlint, PSScriptAnalyzer
      6 [x] go      go, gopls, goimports, dlv
      7 [x] ai      Claude Code, Copilot CLI
      8 [x] system  hyperfine, openssl
      9 [x] fonts   Meslo, Mononoki
     10 [ ] cloud   +aws, az, gcloud, terraform
"""


def run_menu(home: Path, *answers: str) -> list[str]:
    """The output from each menu to the next one."""
    script = MENU_SCRIPT.format(
        install=INSTALL_PS1, missing="'yq', 'aws'", answers=ps_list(list(answers))
    )
    result = run_pwsh(script, home)
    assert result.returncode == 0, result.stderr
    return result.stdout.split("    Groups to install ")[1:]


def test_install_ps1_menu_switches_groups_and_saves_them(home):
    first, second, third = run_menu(home, "1, 10", "0 foo,,99 999 FONTS", "")
    assert MENU in first
    changed = MENU.replace("1 [x] shell", "1 [ ] shell").replace("[ ] cloud", "[x] cloud")
    assert changed in second
    menu, rest = third.split(changed.replace("[x] fonts", "[ ] fonts"))
    assert rest.splitlines()[1:5] == [
        "    The installers need core.",
        "    There is no group foo.",
        "    There is no group 99.",
        "    There is no group 999.",
    ]
    assert "Not in this run: shell fonts\n    Steps:\n" in rest
    assert (home / CHOICE_FILE).read_text().split() == ["-shell", "-fonts", "+cloud"]


def test_install_ps1_menu_lists_every_package_and_forgets_the_choice(home):
    write_choice(home, "-ai\n")
    listed, last = run_menu(home, "l ai", "")
    # those of the group that is switched off too
    assert "      Cloud CLIs [cloud]\n      + aws " in listed
    # the default groups are back
    assert MENU in last
    assert not (home / CHOICE_FILE).exists()


def test_install_ps1_menu_quits_without_saving(home):
    output = run_menu(home, "cloud", "q")
    assert output[-1].splitlines()[-1] == "    Nothing was installed."
    assert not (home / CHOICE_FILE).exists()


def test_install_ps1_shows_no_menu_without_a_terminal(home):
    # run_pwsh captures the output
    result = run_pwsh(f". '{INSTALL_PS1}'; Test-Interactive", home)
    assert result.stdout.strip() == "False", result.stderr


@pytest.mark.parametrize(
    ("flags", "error"),
    [
        ("-Only go,python", "Unknown group: python (there are: core shell "),
        ("-Skip nothing", "Unknown group: nothing (there are: core shell "),
        # a group of macOS
        ("-With apps", "Unknown group: apps (there are: core shell "),
        ("-Skip ai,core", "The core group cannot be skipped"),
    ],
    ids=["only-unknown", "skip-unknown", "with-unknown", "skip-core"],
)
def test_install_ps1_rejects_bad_groups(home, flags, error):
    script = f". '{INSTALL_PS1}'; try {{ Main {flags} 6>&1 }} catch {{ \"error: $_\" }}"
    result = run_pwsh(script, home, path="")
    # before it prints or does anything
    assert result.stdout.startswith(f"error: {error}"), result.stderr


# winget writes the export file as it does on Windows; go knows only the GOPATH of the temp home
VERSIONS_SCRIPT = """
. '{install}'
function winget {{
    $file = $args[[array]::IndexOf($args, '--output') + 1]
    Set-Content $file (@{{ Sources = @(@{{ Packages = @(
        @{{ PackageIdentifier = 'sharkdp.fd'; Version = '10.5.2' }},
        @{{ PackageIdentifier = 'Google.CloudSDK'; Version = 'Unknown' }},
        @{{ PackageIdentifier = 'Some.Other'; Version = '1.0' }}) }}) }} | ConvertTo-Json -Depth 5)
    'some output'
}}
function go {{
    switch ("$args") {{
        'env GOBIN' {{ '' }}
        'env GOPATH' {{ "$HOME/go" }}
        "version -m $(Join-Path $HOME 'go/bin')" {{
            'C:\\go\\bin\\goimports.exe: go1.27.5'
            "`tpath`tgolang.org/x/tools/cmd/goimports"
            "`tmod`tgolang.org/x/tools`tv0.54.0`th1:x="
        }}
    }}
}}
function Get-PwshModuleVersion($Name) {{ if ($Name -eq 'PSFzf') {{ '2.7.9' }} }}
$versions = Get-InstalledVersion (Get-Catalog)
$versions.Keys | Sort-Object | ForEach-Object {{ "$_ $($versions[$_])" }}
"""


@pytest.mark.parametrize(
    ("on_path", "gcloud"), [(True, "596.0.2"), (False, "-")], ids=["gcloud", "gcloud-not-on-path"]
)
def test_install_ps1_reads_installed_versions(tmp_path, home, on_path, gcloud):
    # winget cannot tell gcloud's version
    sdk = tmp_path / "google-cloud-sdk"
    (sdk / "bin").mkdir(parents=True)
    (sdk / "bin/gcloud.cmd").touch(mode=0o755)
    (sdk / "VERSION").write_text("596.0.2")
    (home / ".gitconfig").write_text("# Managed by App-env-installer; edit x instead\n")
    font = home / LOCAL_APP_DATA / "Microsoft/Windows/Fonts/NerdFonts/Meslo"
    font.mkdir(parents=True)
    (font / ".release").write_text("v3.5.1\n")
    script = VERSIONS_SCRIPT.format(install=INSTALL_PS1)
    result = run_pwsh(script, home, path=str(sdk / "bin") if on_path else "")
    assert result.stdout.splitlines() == [
        "dotfiles:all -",
        "font:Meslo 3.5.1",
        "go:golang.org/x/tools/cmd/goimports 0.54.0",
        "pwsh:PSFzf 2.7.9",
        f"winget:Google.CloudSDK {gcloud}",
        "winget:sharkdp.fd 10.5.2",
    ], result.stderr


PWSH_MODULES_SCRIPT = """
. '{install}'
function Invoke-Native($Command, $Arguments) {{ Write-Host "$Command $Arguments" }}
$env:ProgramFiles = '{program_files}'
Get-PwshModuleVersion 'Test.Installed'
Install-PwshModule 'Test.Installed', 'Test.Missing', 'Test.Other' 6>&1
Install-PwshModule 'Test.Installed' 6>&1
"""


def test_install_ps1_installs_missing_pwsh_modules(tmp_path, home):
    # Windows PowerShell's directory for all users, which pwsh searches too
    module = tmp_path / "WindowsPowerShell/Modules/Test.Installed"
    for version in ("1.9.0", "1.10.0", "en-US"):
        (module / version).mkdir(parents=True)
    script = PWSH_MODULES_SCRIPT.format(install=INSTALL_PS1, program_files=tmp_path)
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == [
        "1.10.0",
        "pwsh -NoProfile -NonInteractive -Command Install-PSResource 'Test.Missing', 'Test.Other' "
        "-Repository PSGallery -Scope CurrentUser -TrustRepository -Quiet -ErrorAction Stop",
        "skip: already installed",
    ], result.stderr


def test_install_ps1_sync_path_keeps_each_directory_once(home):
    script = f"""
. '{INSTALL_PS1}'
$separator = [IO.Path]::PathSeparator
$env:Path = 'first', 'second', '', 'FIRST' -join $separator
Sync-SessionPath
$once = $env:Path
Sync-SessionPath
"same=$($once -eq $env:Path)"
# the registry's directories come first
($env:Path -split $separator)[-2..-1]
"""
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == ["same=True", "first", "second"], result.stderr


CHANGES_SCRIPT = """
. '{install}'
$packages = 'kept', 'new', 'upgraded', 'removed', 'dotfiles', 'missing' |
    ForEach-Object {{ @{{ Name = $_; Source = $_ }} }}
$after = @{{ kept = '1.0'; new = '2.0'; upgraded = '3.1'; dotfiles = '-' }}
Show-Change $packages -Before {before} -After $after 6>&1
"""


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        (
            "@{ kept = '1.0'; upgraded = '3.0'; removed = '4.0' }",
            [
                "    Installed (2):",
                "      new 2.0, dotfiles",
                "    Upgraded (1):",
                "      upgraded 3.0 -> 3.1",
            ],
        ),
        (
            "@{ kept = '1.0'; new = '2.0'; upgraded = '3.1'; dotfiles = '-' }",
            ["    No package was installed or upgraded."],
        ),
    ],
    ids=["changes", "none"],
)
def test_install_ps1_shows_what_changed(home, before, expected):
    result = run_pwsh(CHANGES_SCRIPT.format(install=INSTALL_PS1, before=before), home)
    assert result.stdout.splitlines() == ["", *expected], result.stderr


def test_install_ps1_list_lines_wrap_at_80_columns(home):
    items = [f"package-{i} 1.2.{i}" for i in range(20)]
    script = f". '{INSTALL_PS1}'; Get-ListLine '  1 [x] ' @({ps_list(items)})"
    first, *rest = run_pwsh(script, home).stdout.splitlines()
    assert rest and all(len(line) <= 80 for line in [first, *rest])
    assert first.startswith("  1 [x] package-0 1.2.0, ")
    # the other lines are indented like the first item
    assert all(re.match(r" {8}\S", line) for line in rest)
    assert " ".join([first[8:], *map(str.strip, rest)]) == ", ".join(items)


MAIN_SCRIPT = """
. '{install}'
function Assert-Windows {{ }}
$ran = $false
function Get-InstalledVersion {{
    if ($ran) {{ @{{ 'winget:sharkdp.fd' = '10.5.2' }} }} else {{ @{{ }} }}
}}
function Invoke-Step($Steps) {{ Write-Host 'steps ran'; $script:ran = $true }}
Main {flags} 6>&1
"""


@pytest.mark.parametrize(("flags", "mode"), [("", "install"), ("-Upgrade", "upgrade")])
def test_install_ps1_shows_the_packages_before_the_steps(home, flags, mode):
    result = run_pwsh(MAIN_SCRIPT.format(install=INSTALL_PS1, flags=flags), home)
    lines = result.stdout.splitlines()
    assert lines[:2] == [
        f"==> App-env-installer: {mode} on Windows",
        "    Packages (+ is not installed yet):",
    ], result.stderr
    steps = lines.index("    Steps:")
    assert lines.index("      Fonts [fonts]") < steps
    assert lines[steps - 1] == "    Not in this run: cloud"
    assert lines[steps + 8] == "      8. Wait for the Go tools build"
    rest = lines[steps + 9 :]
    assert rest[:4] == ["steps ran", "", "    Installed (1):", "      fd 10.5.2"]


DRY_RUN_SCRIPT = (
    SELECT
    + """
function Assert-Windows {{ }}
function Invoke-Native($Command, $Arguments) {{ Write-Host "$Command $Arguments" }}
function Invoke-Step {{ Write-Host 'steps ran' }}
$VenvPython = '{python}'
Main -DryRun {flags} 6>&1
"""
)


@pytest.mark.parametrize(
    ("flags", "actions"),
    [
        ("", "-d -g -f -t"),
        ("-Upgrade", "-d -g -f -t --upgrade"),
        # install.py warns that --upgrade does nothing for the dotfiles
        ("-Upgrade -Only shell", "-d -g"),
        ("-Only cloud", None),
    ],
    ids=["install", "upgrade", "only-shell", "nothing"],
)
def test_install_ps1_dry_run_shows_the_steps_and_runs_none(home, flags, actions):
    python = sys.executable
    script = DRY_RUN_SCRIPT.format(install=INSTALL_PS1, missing="", python=python, flags=flags)
    result = run_pwsh(script, home)
    lines = result.stdout.splitlines()
    assert lines[0].endswith(" on Windows (dry run)"), result.stderr
    assert lines[lines.index("    Steps:") + 1].startswith("      1. ")
    preview = [f"{python} {ROOT / 'install.py'} {actions} -y --dry-run"] if actions else []
    assert [line for line in lines if line.startswith(python)] == preview
    assert "steps ran" not in lines
    assert lines[-1] == "==> Dry run: nothing was changed."


def test_install_ps1_dry_run_without_python(home):
    # as on a fresh machine
    script = DRY_RUN_SCRIPT.format(
        install=INSTALL_PS1, missing="", python=home / "missing", flags=""
    )
    lines = run_pwsh(script, home).stdout.splitlines()
    assert lines[-4:] == [
        "",
        "    Python is not set up yet, so what install.py would do is not shown.",
        "",
        "==> Dry run: nothing was changed.",
    ]


@pytest.mark.skipif(os.name == "nt", reason="checks the refusal outside Windows")
def test_install_ps1_refuses_to_run_outside_windows(home):
    result = run_pwsh(f". '{INSTALL_PS1}'; Assert-Windows; 'after'", home)
    assert result.returncode != 0
    assert "after" not in result.stdout
    assert "install.ps1 supports Windows only" in result.stderr


def winget_ids(name: str) -> list[str]:
    sources = json.loads((ROOT / "packages" / name).read_text())["Sources"]
    # Invoke-WingetImport puts the packages of both lists into the first source of the one
    assert [source["SourceDetails"]["Name"] for source in sources] == ["winget"]
    return [package["PackageIdentifier"] for package in sources[0]["Packages"]]


PACKAGE_IDS = winget_ids("winget-packages.json")
CLOUD_IDS = winget_ids("winget-cloud-packages.json")
TOOLCHAIN_IDS = ["astral-sh.uv", "GoLang.Go"]

# Invoke-Native is replaced by a recorder that prints each winget import and its package IDs;
# Get-WingetUpgradeSkip is pinned (from the IDs it is given), so running processes do not matter
WINGET_SCRIPT = """
. '{install}'
function Get-WingetUpgradeSkip($Ids) {{
    'GitHub.Copilot', 'Google.CloudSDK', 'Microsoft.PowerShell' |
        Where-Object {{ $Ids -contains $_ }}
}}
function Invoke-Native($Command, $Arguments) {{
    $file = $Arguments[[array]::IndexOf($Arguments, '--import-file') + 1]
    $import = Get-Content $file -Raw | ConvertFrom-Json
    $name = (Split-Path $file -Leaf) -replace $PID, 'PID'
    $noUpgrade = $Arguments -contains '--no-upgrade'
    Write-Output "$name $($import.Sources.SourceDetails.Name) $noUpgrade"
    Write-Output ($import.Sources.Packages.PackageIdentifier -join ' ')
}}
Install-WingetPackage {ids} {flag} 6> $null
"""


@pytest.mark.parametrize(
    ("ids", "flag", "imports"),
    [
        (TOOLCHAIN_IDS, "", [(True, TOOLCHAIN_IDS)]),
        (TOOLCHAIN_IDS, "-Upgrade", [(False, TOOLCHAIN_IDS)]),
        # one import for both lists
        (["Git.Git", "Amazon.AWSCLI"], "", [(True, ["Git.Git", "Amazon.AWSCLI"])]),
        # with -Upgrade, one import installs the skipped packages if missing, one upgrades the rest
        (
            ["Git.Git", "Microsoft.PowerShell", "GitHub.Copilot", "Google.CloudSDK"],
            "-Upgrade",
            [
                (True, ["Microsoft.PowerShell", "GitHub.Copilot", "Google.CloudSDK"]),
                (False, ["Git.Git"]),
            ],
        ),
        (["Google.CloudSDK"], "-Upgrade", [(True, ["Google.CloudSDK"])]),
    ],
    ids=["install", "upgrade", "cloud", "upgrade-skipped", "upgrade-only-skipped"],
)
def test_install_ps1_imports_the_given_packages(home, ids, flag, imports):
    script = WINGET_SCRIPT.format(install=INSTALL_PS1, ids=f"@({ps_list(ids)})", flag=flag)
    result = run_pwsh(script, home)
    # The PID keeps two runs at once (tests in parallel sessions, or beside an install) apart
    assert result.stdout.splitlines() == [
        line
        for no_upgrade, imported in imports
        for line in (
            f"app-env-installer-import-PID.json winget {no_upgrade}",
            " ".join(imported),
        )
    ], result.stderr


# Get-Process is replaced by a stub that finds only the processes of the listed programs
UPGRADE_SKIP_SCRIPT = """
. '{install}'
function Get-Process {{
    [CmdletBinding()]
    param([string] $Name)
    @({running}) | Where-Object {{ $_ -like "*\\$Name.exe" }} |
        ForEach-Object {{ [pscustomobject]@{{ Path = $_ }} }}
}}
Get-WingetUpgradeSkip -Ids @({ids}) 6>&1
"""
MAIN_IDS = [
    "Git.Git",
    "Anthropic.ClaudeCode",
    "Microsoft.PowerShell",
    "Microsoft.WindowsTerminal",
    "GitHub.Copilot",
]
PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"
TERMINAL = r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal\WindowsTerminal.exe"
CLAUDE_CODE = r"C:\Users\me\AppData\Local\Microsoft\WinGet\Packages\Anthropic.ClaudeCode\claude.exe"
CLAUDE_DESKTOP = r"C:\Program Files\WindowsApps\Claude\app\claude.exe"


@pytest.mark.parametrize(
    ("ids", "running", "expected"),
    [
        (MAIN_IDS, [], ["GitHub.Copilot"]),
        (MAIN_IDS, [PWSH], ["GitHub.Copilot", "Microsoft.PowerShell"]),
        (MAIN_IDS, [TERMINAL], ["GitHub.Copilot", "Microsoft.WindowsTerminal"]),
        (MAIN_IDS, [CLAUDE_DESKTOP, CLAUDE_CODE], ["GitHub.Copilot", "Anthropic.ClaudeCode"]),
        (MAIN_IDS, [CLAUDE_DESKTOP], ["GitHub.Copilot"]),
        (
            MAIN_IDS,
            [PWSH, TERMINAL],
            ["GitHub.Copilot", "Microsoft.PowerShell", "Microsoft.WindowsTerminal"],
        ),
        # the cloud list has neither of the two: nothing printed
        (
            ["Amazon.AWSCLI", "Google.CloudSDK"],
            [PWSH, TERMINAL],
            ["Google.CloudSDK"],
        ),
    ],
    ids=["idle", "pwsh", "terminal", "claude-code", "claude-desktop", "both", "cloud-file"],
)
def test_install_ps1_skips_upgrading_running_programs(home, ids, running, expected):
    script = UPGRADE_SKIP_SCRIPT.format(
        install=INSTALL_PS1, ids=ps_list(ids), running=ps_list(running)
    )
    result = run_pwsh(script, home)
    lines = result.stdout.splitlines()
    skipped = [line for line in lines if not line.startswith("Skip upgrading ")]
    announced = [line.split()[2] for line in lines if line.startswith("Skip upgrading ")]
    assert skipped == expected, result.stderr
    # one message per running package; the two with their own updater are skipped silently
    silent = ("GitHub.Copilot", "Google.CloudSDK")
    assert announced == [pkg for pkg in expected if pkg not in silent], result.stderr


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ("-Upgrade -Only go,git", "go git"),
        ("-Only ','", "ParameterArgumentValidationError,install.ps1"),
        ("-Cloud -Only go", "AmbiguousParameterSet,install.ps1"),
        ("-With cloud -Only go", "AmbiguousParameterSet,install.ps1"),
        ("-Skip ai -Only go", "AmbiguousParameterSet,install.ps1"),
    ],
    ids=["valid", "only-a-comma", "with-cloud", "with-with", "with-skip"],
)
def test_install_ps1_only_goes_with_no_other_choice_of_groups(home, flags, expected):
    # Dot-sourcing binds the arguments but never runs Main
    script = f"try {{ . '{INSTALL_PS1}' {flags}; \"$Only\" }} catch {{ $_.FullyQualifiedErrorId }}"
    result = run_pwsh(script, home, path="")
    assert result.stdout.splitlines() == [expected], result.stderr


# Invoke-Step runs the steps in Main's scope, with $Upgrade; these print the titles and what they do
INSTALL_STEP_SCRIPT = (
    SELECT
    + """
function Assert-Windows {{ }}
function Install-WingetPackage($Ids, [switch] $Upgrade) {{ Write-Host "winget $Ids $Upgrade" }}
function Invoke-Native($Command, $Arguments) {{ Write-Host "$Command $Arguments" }}
function Sync-SessionPath {{ Write-Host 'sync PATH' }}
function Get-PwshModuleVersion {{ }}
function Invoke-GcloudUpdate {{ Write-Host 'update gcloud' }}
function Install-GoTool([switch] $Upgrade) {{ Write-Host "build $Upgrade" }}
function Wait-GoTool {{ Write-Host 'wait' }}
function Show-Package {{ }}
function Show-Plan {{ }}
function Show-Change {{ }}
function Invoke-Step($Steps) {{
    foreach ($step in $Steps) {{ Write-Host "* $($step.Title)"; & $step.Action $step }}
}}
Main {flags} 6>&1
"""
)
INSTALL_PY = "uv run --locked --no-dev install.py"
SET_UP_PYTHON = [
    "* Set up Python",
    "uv python install --default",
    "uv sync --locked --no-dev --inexact",
]


def run_install_steps(home: Path, flags: str) -> list[str]:
    script = INSTALL_STEP_SCRIPT.format(install=INSTALL_PS1, missing="", flags=flags)
    result = run_pwsh(script, home)
    lines = result.stdout.splitlines()
    done = next((i for i, line in enumerate(lines) if line.startswith("==> Done")), None)
    assert done is not None, result.stdout + result.stderr
    # before the lookup of what is installed: this window may lack what earlier runs put on PATH
    assert lines[1] == "sync PATH"
    return [line for line in lines[2:done] if line and not line.startswith("    Not in this run")]


@pytest.mark.parametrize("upgrade", [False, True], ids=["install", "upgrade"])
def test_install_ps1_steps_build_go_tools_while_packages_install(home, upgrade):
    verb = "Install and upgrade" if upgrade else "Install missing"
    flag = " --upgrade" if upgrade else ""
    toolchain, *others = [
        " ".join(id for id in catalog_ids("winget") if (id in TOOLCHAIN_IDS) is first)
        for first in (True, False)
    ]
    assert run_install_steps(home, "-Cloud" + " -Upgrade" * upgrade) == [
        f"* {verb} uv, go (winget)",
        f"winget {toolchain} {upgrade}",
        "sync PATH",
        *SET_UP_PYTHON,
        "* Start building the Go tools in the background (install.py -t)",
        f"build {upgrade}",
        # install.py warns that --upgrade has no effect on the dotfiles
        "* Run install.py (dotfiles)",
        f"{INSTALL_PY} -d -y",
        f"* {verb} winget packages",
        f"winget {others[0]} {upgrade}",
        "sync PATH",
        *(
            ["* Upgrade gcloud with its own updater (gcloud components update)", "update gcloud"]
            * upgrade
        ),
        "* Install PowerShell modules (PSFzf, PSScriptAnalyzer)",
        "pwsh -NoProfile -NonInteractive -Command Install-PSResource 'PSFzf', 'PSScriptAnalyzer' "
        "-Repository PSGallery -Scope CurrentUser -TrustRepository -Quiet -ErrorAction Stop",
        "* Run install.py (fonts, git repos)",
        f"{INSTALL_PY} -f -g -y{flag}",
        "* Wait for the Go tools build",
        "wait",
    ]


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        # Nothing runs next to the Go tools, so they build in the foreground
        (
            "-Upgrade -Only go",
            [
                "* Install and upgrade go (winget)",
                "winget GoLang.Go True",
                "sync PATH",
                *SET_UP_PYTHON,
                "* Install and upgrade Go tools (install.py -t)",
                f"{INSTALL_PY} -t -y --upgrade",
            ],
        ),
        (
            "-Only cloud",
            [
                "* Install missing winget packages",
                f"winget {' '.join(CLOUD_IDS)} False",
                "sync PATH",
            ],
        ),
        ("-Only fonts", [*SET_UP_PYTHON, "* Run install.py (fonts)", f"{INSTALL_PY} -f -y"]),
        (
            "-Skip go,shell,search,git,editor,ai,system,fonts",
            [
                "* Install missing uv (winget)",
                "winget astral-sh.uv False",
                "sync PATH",
                *SET_UP_PYTHON,
                "* Install missing winget packages",
                "winget Git.Git jqlang.jq ezwinports.make Microsoft.PowerShell MikeFarah.yq False",
                "sync PATH",
            ],
        ),
    ],
    ids=["only-go", "only-cloud", "only-fonts", "skip"],
)
def test_install_ps1_steps_leave_out_what_has_nothing_to_do(home, flags, expected):
    assert run_install_steps(home, flags) == expected


# gcloud's list of components is a stub, and so is Program Files
GCLOUD_SCRIPT = """
. '{install}'
function Invoke-Native {{ @({outdated}) }}
function Get-ProgramFilesDir {{ {program_files} }}
"""
# So is the process that upgrades it
GCLOUD_PROCESS = """
function Start-Process($FilePath, $ArgumentList, $Verb, [switch] $Wait, [switch] $PassThru) {{
    Write-Host "$(Split-Path $FilePath -Leaf) $ArgumentList | $Verb $Wait"
    [pscustomobject]@{{ ExitCode = {code} }}
}}
"""
UPDATE_GCLOUD = 'try { Invoke-GcloudUpdate 6>&1 } catch { "error: $_" }'
GCLOUD_FAILED = "error: 'gcloud components update' failed; see the newest file under "


@pytest.fixture
def gcloud(tmp_path):
    # with a space, like Program Files
    sdk = tmp_path / "Program Files/Cloud SDK"
    (sdk / "platform/bundledpython/Lib").mkdir(parents=True)
    (sdk / "platform/bundledpython/python.exe").touch()
    (sdk / "bin").mkdir()
    (sdk / "bin/gcloud.cmd").touch(mode=0o755)
    return sdk / "bin/gcloud.cmd"


def run_gcloud_update(
    home, gcloud, *, outdated="'core', 'bq'", program_files="", code=0, path=None
) -> list[str]:
    script = GCLOUD_SCRIPT.format(
        install=INSTALL_PS1, outdated=outdated, program_files=program_files
    )
    script += GCLOUD_PROCESS.format(code=code) + UPDATE_GCLOUD
    result = run_pwsh(script, home, path=str(gcloud.parent) if path is None else path)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_install_ps1_leaves_gcloud_alone(home, gcloud):
    # No administrator prompt when there is nothing to upgrade
    assert run_gcloud_update(home, gcloud, path="") == ["skip: gcloud is not on PATH"]
    assert run_gcloud_update(home, gcloud, outdated="") == ["skip: gcloud is up to date"]

    shutil.rmtree(gcloud.parent.parent / "platform")
    [line] = run_gcloud_update(home, gcloud)
    assert line == f"skip: {gcloud} has no Python of its own; run: gcloud components update"


@pytest.mark.parametrize("code", [0, 1], ids=["ok", "failed"])
def test_install_ps1_upgrades_gcloud_in_program_files_as_administrator(home, gcloud, code):
    program_files = gcloud.parent.parent.parent
    dirs = f"'{program_files.parent / 'other'}', '{program_files}'"
    prompt, start, *error = run_gcloud_update(home, gcloud, program_files=dirs, code=code)
    assert prompt == "Upgrading core, bq in a new window; approve the administrator prompt"
    # Nothing that the user can change may run as administrator: neither a copy of Python in the
    # temporary directory, nor what the user's variables point to
    copy = re.search(r'"CLOUDSDK_PYTHON=(.+?)\\python\.exe"', start)
    assert copy, start
    assert Path(copy[1]).parent == program_files
    assert re.fullmatch(r"app-env-installer-gcloud-\d+", Path(copy[1]).name)
    python = gcloud.parent.parent / "platform/bundledpython"
    before, copying, update, *after = start.split("&& ")
    assert before.startswith('cmd.exe /d /c "set "CLOUDSDK_ROOT_DIR="& set ')
    assert before.endswith(f'xcopy.exe" /e /i /q /y "{python}" "{copy[1]}"')
    assert copying == f'call "{gcloud}" components update --quiet'
    assert update == (
        f'set "updated=1"& rd /s /q "{copy[1]}"& if defined updated (exit 0) else (exit 1)"'
        " | RunAs True"
    )
    assert after == []
    assert [line.startswith(GCLOUD_FAILED) for line in error] == [True] * code


def test_install_ps1_never_elevates_a_gcloud_outside_program_files(home, gcloud):
    # The user could change this one, e.g. from Google's installer without admin rights. The first
    # directory only starts like the one that gcloud is in
    dirs = f"'{str(gcloud.parent.parent.parent)[:-1]}', '{home}'"
    prompt, start = run_gcloud_update(home, gcloud, program_files=dirs)
    assert prompt == "Upgrading core, bq in a new window"
    assert start.endswith(" |  True")


@pytest.mark.skipif(sys.platform != "win32", reason="needs cmd.exe")
@pytest.mark.parametrize("code", [0, 3], ids=["ok", "failed"])
def test_install_ps1_runs_the_gcloud_update_on_a_copy_of_its_python(home, gcloud, code):
    # The real cmd.exe and xcopy; gcloud writes down what it runs with
    gcloud.write_text(
        "@echo off\n"
        'if not exist "%CLOUDSDK_PYTHON%" exit /b 9\n'
        '>"%~dp0log" echo %*,%CLOUDSDK_PYTHON%,%CLOUDSDK_ROOT_DIR%,%PYTHONPATH%,%updated%\n'
        f"exit /b {code}\n"
    )
    script = GCLOUD_SCRIPT.format(install=INSTALL_PS1, outdated="'core'", program_files="")
    env = "$env:PYTHONPATH = $env:CLOUDSDK_ROOT_DIR = $env:updated = 'the-user'\n"
    result = run_pwsh(script + env + UPDATE_GCLOUD, home, path=str(gcloud.parent))
    prompt, *error = result.stdout.splitlines()
    assert prompt == "Upgrading core in a new window", result.stderr
    assert [line.startswith(GCLOUD_FAILED) for line in error] == [True] * bool(code)
    args, python, *unset = (gcloud.parent / "log").read_text().strip().split(",")
    assert (args, unset) == ("components update --quiet", ["", "", ""])
    copy = Path(python).parent
    assert copy.name.startswith("app-env-installer-gcloud-")
    assert not copy.exists()


# Start-Process is replaced by a stub that writes the build's output to its log files and returns
# a process that has already exited with the given code
GO_TOOLS_SCRIPT = """
. '{install}'
function Invoke-Native($Command, $Arguments) {{ Write-Host "$Command $Arguments" }}
function Start-Process {{
    param($FilePath, $ArgumentList, $WorkingDirectory, [switch] $NoNewWindow, [switch] $PassThru,
        $RedirectStandardOutput, $RedirectStandardError)
    Write-Host "start $FilePath $ArgumentList in $(Split-Path $WorkingDirectory -Leaf)"
    Set-Content $RedirectStandardOutput 'go tools output'
    Set-Content $RedirectStandardError 'go tools error'
    $process = [pscustomobject]@{{ Handle = 1; Id = 1; HasExited = $true; ExitCode = {code} }}
    $process | Add-Member ScriptMethod WaitForExit {{ }}
    $process
}}
& {{
    Install-GoTool {flag}
    Invoke-InstallPy -Actions '-f', '-g' {flag}
    Wait-GoTool
}} 6>&1
"""


@pytest.mark.parametrize(("flag", "suffix"), [("", ""), ("-Upgrade", " --upgrade")])
def test_install_ps1_builds_go_tools_in_the_background(home, flag, suffix):
    script = GO_TOOLS_SCRIPT.format(install=INSTALL_PS1, flag=flag, code=0)
    result = run_pwsh(script, home)
    build = f"run --locked --no-dev install.py -t -y{suffix}"
    # the build's output waits for Wait-GoTool, after install.py's other actions
    assert result.stdout.splitlines() == [
        f"> uv {build} (in the background)",
        f"start uv {build} in {ROOT.name}",
        "Building the Go tools in the background; their output follows once they are done",
        f"uv run --locked --no-dev install.py -f -g -y{suffix}",
        "go tools output",
        "go tools error",
    ], result.stderr


def test_install_ps1_wait_go_tool_fails_after_printing_the_output(home):
    script = GO_TOOLS_SCRIPT.format(install=INSTALL_PS1, flag="", code=3)
    result = run_pwsh(script, home)
    assert result.returncode != 0
    assert result.stdout.splitlines()[-2:] == ["go tools output", "go tools error"]
    assert "failed with exit code 3" in result.stderr


STEPS_SCRIPT = """
. '{install}'
$steps = @(
    @{{ Title = 'First step'; Action = {{ Write-Host 'first ran' }} }},
    @{{ Title = '{second}'; Action = {{ {action} }} }}
){more}
Show-Plan $steps 6>&1
Invoke-Step $steps 6>&1
"""


def test_install_ps1_steps_are_planned_then_numbered_then_summed_up(home):
    script = STEPS_SCRIPT.format(
        install=INSTALL_PS1, second="Second step", action="Write-Host 'second ran'", more=""
    )
    result = run_pwsh(script, home)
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


def test_install_ps1_format_duration(home):
    script = (
        f". '{INSTALL_PS1}'; "
        "foreach ($s in 59.9, 3725) { Format-Duration ([TimeSpan]::FromSeconds($s)) }"
    )
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == ["0m59s", "62m5s"], result.stderr


def test_install_ps1_invoke_step_names_the_failed_step(home):
    script = STEPS_SCRIPT.format(
        install=INSTALL_PS1,
        second="Broken step",
        action="throw 'boom'",
        more=" + @{ Title = 'Third step'; Action = { Write-Host 'third ran' } }",
    )
    result = run_pwsh(script, home)
    assert result.returncode != 0
    assert "third ran" not in result.stdout
    assert re.sub(r"0m\d+s", "0m0s", result.stdout).splitlines()[-7:] == [
        "Error: step [2/3] Broken step failed",
        "",
        "    Summary:",
        "       1. done       0m0s  First step",
        "       2. failed     0m0s  Broken step",
        "       3. not run          Third step",
        "    Fix the error below and run the same command again; it skips what is installed.",
    ]
    assert "boom" in result.stderr
