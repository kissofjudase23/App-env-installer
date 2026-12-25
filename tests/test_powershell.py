import json
import os
import re
import shutil
import subprocess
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


# Outside Windows, pwsh keeps its module analysis cache under ~/.cache, i.e. under each test's
# fresh HOME, and would rebuild it on every start; the pwsh runs of one xdist worker share this
# one instead. Windows keeps it in %LOCALAPPDATA%, which the tests leave alone, so it is shared.
MODULE_ANALYSIS_CACHE: Path | None = None


@pytest.fixture(scope="session", autouse=True)
def module_analysis_cache(tmp_path_factory):
    global MODULE_ANALYSIS_CACHE
    if os.name != "nt":
        MODULE_ANALYSIS_CACHE = tmp_path_factory.mktemp("pwsh") / "ModuleAnalysisCache"


def run_pwsh(script: str, home: Path, *, path: str | None = None) -> subprocess.CompletedProcess:
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("pwsh is not installed")
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PATH": path if path is not None else os.environ["PATH"],
        # pwsh would otherwise send telemetry when it starts; tests stay offline
        "POWERSHELL_TELEMETRY_OPTOUT": "1",
        "POWERSHELL_UPDATECHECK": "Off",
    }
    if MODULE_ANALYSIS_CACHE is not None:
        env["PSModuleAnalysisCachePath"] = str(MODULE_ANALYSIS_CACHE)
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


def test_install_ps1_help_prints_usage_only(home):
    # No PATH: -Help must not reach winget or anything else
    result = run_pwsh(f". '{INSTALL_PS1}'; Main -Help", home, path="")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        "Usage: powershell -ExecutionPolicy Bypass -File .\\install.ps1"
    )
    assert "==>" not in result.stdout


def read_list(lines: list[str]) -> tuple[list[str], dict[str, bool]]:
    """The groups in the output of Show-Package, and whether each "name version" is installed."""
    items = {}
    groups = []
    for line in lines:
        if item := re.fullmatch(r" {6}([ +]) (\S.*?) {2,}\S.*", line):
            items[item[2]] = item[1] == " "
        else:
            groups.append(line.strip())
            assert line.startswith(" " * 6)
    return groups, items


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
    result = run_pwsh(f". '{INSTALL_PS1}'; Main -List {flags} 6>&1", home, path="")
    heading, packages, *lines = result.stdout.splitlines()
    assert heading == "==> App-env-installer: what gets installed on Windows", result.stderr
    assert packages == "    Packages (+ is not installed yet):"
    # nothing but groups and items follows
    groups, items = read_list(lines)
    assert set(shown) <= set(items)
    assert not set(hidden) & set(items)
    assert ("Cloud CLIs" in groups) is (flags == "-Cloud")
    assert "      + fd                        Find files by name (replaces find)" in lines
    assert not any(items.values())


@pytest.mark.parametrize(
    ("only", "items"),
    [
        ("Go", ["go", "gopls", "goimports", "dlv"]),
        ("Cloud", ["aws", "az", "gcloud", "terraform"]),
    ],
)
def test_install_ps1_list_only_shows_that_part(home, only, items):
    result = run_pwsh(f". '{INSTALL_PS1}'; Main -List -Only {only} 6>&1", home, path="")
    assert list(read_list(result.stdout.splitlines()[2:])[1]) == items, result.stderr


# winget writes the export file as it does on Windows; go knows only the GOPATH of the temp home
VERSIONS_SCRIPT = """
. '{install}'
function winget {{
    $file = $args[[array]::IndexOf($args, '--output') + 1]
    Set-Content $file (@{{ Sources = @(@{{ Packages = @(
        @{{ PackageIdentifier = 'sharkdp.fd'; Version = '10.5.2' }},
        @{{ PackageIdentifier = 'Google.CloudSDK' }},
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
$versions = Get-InstalledVersion (Get-Catalog)
$versions.Keys | Sort-Object | ForEach-Object {{ "$_ $($versions[$_])" }}
"""


def test_install_ps1_reads_installed_versions(home):
    (home / ".gitconfig").write_text("# Managed by App-env-installer; edit x instead\n")
    result = run_pwsh(VERSIONS_SCRIPT.format(install=INSTALL_PS1), home)
    assert result.stdout.splitlines() == [
        "dotfiles:all -",
        "go:golang.org/x/tools/cmd/goimports 0.54.0",
        # winget cannot tell gcloud's version
        "winget:Google.CloudSDK -",
        "winget:sharkdp.fd 10.5.2",
    ], result.stderr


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


def test_install_ps1_write_list_wraps_at_80_columns(home):
    items = [f"package-{i} 1.2.{i}" for i in range(20)]
    result = run_pwsh(f". '{INSTALL_PS1}'; Write-List @({ps_list(items)}) 6>&1", home)
    lines = result.stdout.splitlines()
    assert len(lines) > 1 and all(len(line) <= 80 for line in lines), result.stderr
    assert " ".join(line.strip() for line in lines) == ", ".join(items)


MAIN_SCRIPT = """
. '{install}'
function Assert-Windows {{ }}
$ran = $false
function Get-InstalledVersion {{
    if ($ran) {{ @{{ 'winget:sharkdp.fd' = '10.5.2' }} }} else {{ @{{ }} }}
}}
function Invoke-Step($Steps) {{ Write-Host "steps: $($Steps.Count)"; $script:ran = $true }}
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
    steps = lines.index("steps: 8")
    assert lines.index("      Fonts") < steps
    assert lines[steps + 1 : steps + 4] == ["", "    Installed (1):", "      fd 10.5.2"]


@pytest.mark.skipif(os.name == "nt", reason="checks the refusal outside Windows")
def test_install_ps1_refuses_to_run_outside_windows(home):
    result = run_pwsh(f". '{INSTALL_PS1}'; Assert-Windows; 'after'", home)
    assert result.returncode != 0
    assert "after" not in result.stdout
    assert "install.ps1 supports Windows only" in result.stderr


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
    $ids = @((Get-Content $file -Raw | ConvertFrom-Json).Sources.Packages.PackageIdentifier)
    $pwsh = $ids -contains 'Microsoft.PowerShell'
    $copilot = $ids -contains 'GitHub.Copilot'
    Write-Output "$($Arguments -contains '--no-upgrade') $pwsh $copilot $($ids.Count)"
}}
Install-WingetPackage {flag} 6> $null
"""


@pytest.mark.parametrize(
    ("flag", "expected"),
    [("", ["True True True"]), ("-Upgrade", ["True True True", "False False False"])],
    ids=["install", "upgrade"],
)
def test_install_ps1_upgrade_only_installs_skipped_packages(home, flag, expected):
    # With -Upgrade, one import installs the skipped packages if missing, one upgrades the rest
    packages = INSTALL_PS1.parent / "packages" / "winget-packages.json"
    total = packages.read_text().count("PackageIdentifier")
    result = run_pwsh(WINGET_SCRIPT.format(install=INSTALL_PS1, flag=flag), home)
    counts = [total] if flag == "" else [2, total - 2]
    assert result.stdout.splitlines() == [
        f"{line} {count}" for line, count in zip(expected, counts, strict=True)
    ], result.stderr


PACKAGE_IDS = [
    package["PackageIdentifier"]
    for source in json.loads((ROOT / "packages/winget-packages.json").read_text())["Sources"]
    for package in source["Packages"]
]
TOOLCHAIN_IDS = ["GoLang.Go", "astral-sh.uv"]


def test_install_ps1_toolchain_ids_are_winget_packages():
    # Go and uv install first; an ID missing from the list would silently install nothing
    text = INSTALL_PS1.read_text()
    assert "$GoToolchainIds = @('GoLang.Go', 'astral-sh.uv')" in text
    assert set(TOOLCHAIN_IDS) <= set(PACKAGE_IDS)


@pytest.mark.parametrize(
    ("flag", "expected"),
    [
        # neither is skipped: one import each way, with only the two of them
        ("-Only $GoToolchainIds", ["True False False 2"]),
        ("-Only $GoToolchainIds -Upgrade", ["False False False 2"]),
        # the rest: the skipped packages still get their own no-upgrade import
        ("-Except $GoToolchainIds", [f"True True True {len(PACKAGE_IDS) - 2}"]),
        (
            "-Except $GoToolchainIds -Upgrade",
            ["True True True 2", f"False False False {len(PACKAGE_IDS) - 4}"],
        ),
    ],
    ids=["only", "only-upgrade", "except", "except-upgrade"],
)
def test_install_ps1_imports_toolchain_apart_from_the_rest(home, flag, expected):
    result = run_pwsh(WINGET_SCRIPT.format(install=INSTALL_PS1, flag=flag), home)
    assert result.stdout.splitlines() == expected, result.stderr


def test_install_ps1_imports_cloud_packages_from_their_own_file(home):
    # gcloud is only installed if missing (Invoke-GcloudUpdate upgrades it), the rest also upgraded
    packages = INSTALL_PS1.parent / "packages" / "winget-cloud-packages.json"
    total = packages.read_text().count("PackageIdentifier")
    script = WINGET_SCRIPT.format(install=INSTALL_PS1, flag="-File $CloudPackagesFile -Upgrade")
    result = run_pwsh(script, home)
    assert result.stdout.splitlines() == [
        "True False False 1",
        f"False False False {total - 1}",
    ], result.stderr


SUBSET_NAME_SCRIPT = """
. '{install}'
function Invoke-Native($Command, $Arguments) {{
    $file = $Arguments[[array]::IndexOf($Arguments, '--import-file') + 1]
    Write-Output (Split-Path $file -Leaf)
    Write-Output "$PID"
}}
Install-WingetPackage -Only $GoToolchainIds 6> $null
"""


def test_install_ps1_names_the_winget_subset_file_per_process(home):
    # Two runs at once (tests in parallel sessions, or a test beside an install) must not share it
    result = run_pwsh(SUBSET_NAME_SCRIPT.format(install=INSTALL_PS1), home)
    lines = result.stdout.split()
    assert len(lines) == 2, result.stderr
    name, pid = lines
    assert name == f"app-env-installer-{pid}-winget-packages.json"


# Get-Process is replaced by a stub that finds only the listed processes
UPGRADE_SKIP_SCRIPT = """
. '{install}'
function Get-Process {{
    [CmdletBinding()]
    param([string] $Name)
    if (@({running}) -contains $Name) {{ $Name }}
}}
Get-WingetUpgradeSkip -Ids @({ids}) 6>&1
"""
MAIN_IDS = ["Git.Git", "Microsoft.PowerShell", "Microsoft.WindowsTerminal", "GitHub.Copilot"]


@pytest.mark.parametrize(
    ("ids", "running", "expected"),
    [
        (MAIN_IDS, [], ["GitHub.Copilot"]),
        (MAIN_IDS, ["pwsh"], ["GitHub.Copilot", "Microsoft.PowerShell"]),
        (MAIN_IDS, ["WindowsTerminal"], ["GitHub.Copilot", "Microsoft.WindowsTerminal"]),
        (
            MAIN_IDS,
            ["pwsh", "WindowsTerminal"],
            ["GitHub.Copilot", "Microsoft.PowerShell", "Microsoft.WindowsTerminal"],
        ),
        # the cloud list has neither of the two: nothing printed
        (
            ["Amazon.AWSCLI", "Google.CloudSDK"],
            ["pwsh", "WindowsTerminal"],
            ["Google.CloudSDK"],
        ),
    ],
    ids=["idle", "pwsh", "terminal", "both", "cloud-file"],
)
def test_install_ps1_skips_upgrading_running_pwsh_and_terminal(home, ids, running, expected):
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
        ("-Upgrade -Only Go", "Go"),
        ("-Only Python", "ParameterArgumentValidationError,install.ps1"),
        ("-Cloud -Only Go", "AmbiguousParameterSet,install.ps1"),
    ],
    ids=["valid", "unknown-part", "with-cloud"],
)
def test_install_ps1_only_takes_one_known_part(home, flags, expected):
    # Dot-sourcing binds the arguments but never runs Main
    script = f"try {{ . '{INSTALL_PS1}' {flags}; $Only }} catch {{ $_.FullyQualifiedErrorId }}"
    result = run_pwsh(script, home, path="")
    assert result.stdout.splitlines() == [expected], result.stderr


GCLOUD_STEP = "Upgrade gcloud with its own updater (gcloud components update)"

# Actions read $Upgrade from the caller's scope (Main), like Invoke-Step runs them; {run} selects
# the steps to run by title
INSTALL_STEP_SCRIPT = """
. '{install}'
function Install-WingetPackage {{
    param([string] $File = $PackagesFile, [switch] $Upgrade, [string[]] $Only, [string[]] $Except)
    $name = Split-Path $File -Leaf
    Write-Output "import $name $Upgrade only=$($Only -join ',') except=$($Except -join ',')"
}}
function Invoke-Native($Command, $Arguments) {{ Write-Output "$Command $Arguments" }}
function Sync-SessionPath {{ }}
function Invoke-GcloudUpdate {{ Write-Output 'update gcloud' }}
$Upgrade = {upgrade}
$steps = @(Get-InstallStep {flags})
$steps.Title
foreach ($step in $steps | Where-Object Title -Like '{run}') {{ & $step.Action }}
"""


@pytest.mark.parametrize(
    ("flags", "upgrade", "cloud"),
    [("", False, False), ("-Cloud", False, True), ("-Upgrade -Cloud", True, True)],
    ids=["install", "cloud", "upgrade-cloud"],
)
def test_install_ps1_steps_build_go_tools_while_packages_install(home, flags, upgrade, cloud):
    script = INSTALL_STEP_SCRIPT.format(
        install=INSTALL_PS1, flags=flags, upgrade="$true" if upgrade else "$false", run="*winget*"
    )
    result = run_pwsh(script, home)
    verb = "Install and upgrade" if upgrade else "Install missing"
    toolchain = ",".join(TOOLCHAIN_IDS)
    titles = [
        f"{verb} Go and uv (packages\\winget-packages.json)",
        "Set up Python, then start building the Go tools in the background (install.py -t)",
        "Run install.py (dotfiles)",
        f"{verb} the other winget packages (packages\\winget-packages.json)",
    ]
    imports = [
        f"import winget-packages.json {upgrade} only={toolchain} except=",
        f"import winget-packages.json {upgrade} only= except={toolchain}",
    ]
    if cloud:
        titles.append(f"{verb} cloud CLIs (packages\\winget-cloud-packages.json)")
        imports.append(f"import winget-cloud-packages.json {upgrade} only= except=")
        if upgrade:
            titles.append(GCLOUD_STEP)
    assert result.stdout.splitlines() == [
        *titles,
        "Reload PATH from the registry",
        "Install PowerShell modules (PSScriptAnalyzer, PSFzf)",
        "Run install.py (fonts, git repos)",
        "Wait for the Go tools build",
        *imports,
    ], result.stderr


@pytest.mark.parametrize(("flag", "suffix"), [("", ""), ("-Upgrade", " --upgrade")])
def test_install_ps1_links_dotfiles_apart_from_the_fonts(home, flag, suffix):
    script = INSTALL_STEP_SCRIPT.format(
        install=INSTALL_PS1,
        flags=flag,
        upgrade="$true" if flag else "$false",
        run="Run install.py*",
    )
    result = run_pwsh(script, home)
    # install.py warns that --upgrade has no effect on the dotfiles
    assert result.stdout.splitlines()[-2:] == [
        "uv run --locked --no-dev install.py -d -y",
        f"uv run --locked --no-dev install.py -f -g -y{suffix}",
    ], result.stderr


@pytest.mark.parametrize("upgrade", [False, True], ids=["install", "upgrade"])
@pytest.mark.parametrize("only", ["Go", "Cloud"])
def test_install_ps1_only_runs_that_part(home, only, upgrade):
    flags = f"-Only {only}{' -Upgrade' if upgrade else ''}"
    script = INSTALL_STEP_SCRIPT.format(
        install=INSTALL_PS1, flags=flags, upgrade="$true" if upgrade else "$false", run="*"
    )
    result = run_pwsh(script, home)
    verb = "Install and upgrade" if upgrade else "Install missing"
    if only == "Go":
        expected = [
            f"{verb} Go (packages\\winget-packages.json)",
            f"{verb} Go tools (install.py -t)",
            f"import winget-packages.json {upgrade} only=GoLang.Go except=",
            f"uv run --locked --no-dev install.py -t -y{' --upgrade' if upgrade else ''}",
        ]
    else:
        expected = [
            f"{verb} cloud CLIs (packages\\winget-cloud-packages.json)",
            *([GCLOUD_STEP] if upgrade else []),
            f"import winget-cloud-packages.json {upgrade} only= except=",
            *(["update gcloud"] if upgrade else []),
        ]
    assert result.stdout.splitlines() == expected, result.stderr


# gcloud and the elevated process are stubs; like gcloud, the stub puts its Python "copy" in TMPDIR
GCLOUD_SCRIPT = """
. '{install}'
$env:TMPDIR = $HOME
$env:ComSpec = 'cmd.exe'
function Invoke-Native($Command, $Arguments) {{
    if ($Arguments -contains 'list') {{ return @({outdated}) }}
    $script:copy = $env:TMPDIR
    New-Item (Join-Path $copy 'python.exe') -ItemType File | Select-Object -ExpandProperty FullName
}}
function Start-Process($FilePath, $ArgumentList, $Verb, [switch] $Wait, [switch] $PassThru) {{
    Write-Host "$FilePath $ArgumentList | $Verb $Wait | $(Test-Path (Join-Path $copy 'python.exe'))"
    [pscustomobject]@{{ ExitCode = {code} }}
}}
$copy = $null
try {{ Invoke-GcloudUpdate 6>&1 }} catch {{ "error: $_" }}
"restored=$($env:TMPDIR -eq $HOME), copy=$copy, left behind=$($copy -and (Test-Path $copy))"
"""


@pytest.fixture
def gcloud_dir(tmp_path):
    # with a space, like Program Files
    path = tmp_path / "Cloud SDK"
    path.mkdir()
    (path / "gcloud.cmd").touch(mode=0o755)
    return path


@pytest.mark.parametrize(
    ("on_path", "message"),
    [(False, "skip: gcloud is not on PATH"), (True, "skip: gcloud is up to date")],
    ids=["missing", "up-to-date"],
)
def test_install_ps1_leaves_gcloud_alone(home, gcloud_dir, on_path, message):
    # No administrator prompt when there is nothing to upgrade
    script = GCLOUD_SCRIPT.format(install=INSTALL_PS1, outdated="", code=0)
    result = run_pwsh(script, home, path=str(gcloud_dir) if on_path else "")
    assert result.stdout.splitlines() == [
        message,
        "restored=True, copy=, left behind=False",
    ], result.stderr


@pytest.mark.parametrize("code", [0, 3], ids=["ok", "failed"])
def test_install_ps1_upgrades_outdated_gcloud_as_administrator(home, gcloud_dir, code):
    script = GCLOUD_SCRIPT.format(install=INSTALL_PS1, outdated="'core', 'bq'", code=code)
    result = run_pwsh(script, home, path=str(gcloud_dir))
    prompt, start, *error, end = result.stdout.splitlines()
    assert prompt.startswith("Upgrading core, bq in a new window"), result.stderr
    copy = re.fullmatch(
        r"restored=True, copy=(.*app-env-installer-gcloud-\d+), left behind=False", end
    )
    assert copy, result.stdout
    # runs on the copy of gcloud's Python, never on the one that the update replaces
    python = f"{copy[1]}{os.sep}python.exe"
    gcloud = gcloud_dir / "gcloud.cmd"
    command = f'set "CLOUDSDK_PYTHON={python}"&& "{gcloud}" components update --quiet'
    assert start == f'cmd.exe /c "{command}" | RunAs True | True'
    if code == 0:
        assert error == []
    else:
        assert error[0].startswith("error: 'gcloud components update' failed with exit code 3")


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
        "uv python install --default",
        "uv sync --locked --no-dev --inexact",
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
Invoke-Step $steps 6>&1
"""


def test_install_ps1_invoke_step_prints_plan_then_numbered_steps_then_summary(home):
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
