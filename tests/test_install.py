import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import types
import urllib.error
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import install

# no_side_effects replaces these in every test; the tests of the functions themselves call these
ORIGINAL = types.SimpleNamespace(
    is_wsl=install.is_wsl,
    windows_documents=install.windows_documents,
    register_windows_font=install.register_windows_font,
    unregister_windows_font=install.unregister_windows_font,
)

TIGRC = install.ROOT / "assets/tig/tigrc"
GITCONFIG = install.ROOT / "assets/git/gitconfig"
GITCONFIG_STUB = {"src": "assets/git/gitconfig", "dst": ".gitconfig", "stub": "gitconfig"}


def can_symlink() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            (Path(tmp) / "link").symlink_to(tmp)
        except OSError:
            return False
    return True


# Windows needs Developer Mode or admin for symlinks; CI runners have it
requires_symlinks = pytest.mark.skipif(not can_symlink(), reason="cannot create symlinks")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture(autouse=True)
def no_side_effects(monkeypatch):
    # Tests must never shell out or hit the network
    def fail(*args, **kwargs):
        raise AssertionError(f"unexpected call: {args}")

    monkeypatch.setattr(install.subprocess, "run", fail)
    monkeypatch.setattr(install.urllib.request, "urlopen", fail)
    monkeypatch.setattr(install, "register_windows_font", fail)
    monkeypatch.setattr(install, "unregister_windows_font", fail)
    monkeypatch.setattr(install, "windows_documents", fail)
    monkeypatch.setattr(install, "is_wsl", lambda: False)
    # go missing unless a test asks for the go fixture, so nothing runs the real `go env`
    monkeypatch.setattr(install.shutil, "which", lambda _: None)
    for name in ("GOBIN", "GOPATH"):
        monkeypatch.delenv(name, raising=False)


def base_dirs(home: Path) -> dict[str, Path]:
    return {"home": home, "documents": home / "Documents", "local_app_data": home / "AppData/Local"}


def make_installer(
    tmp_path: Path,
    home: Path,
    *,
    dry_run: bool = False,
    upgrade: bool = False,
    system: str = "Darwin",
    assume_yes: bool = True,
    **config,
) -> install.Installer:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"dotfiles": [], "git_repos": [], **config}), encoding="utf-8"
    )
    return install.Installer(
        home=home,
        system=system,
        config_mgr=install.ConfigMgr(config_path),
        base_dirs=base_dirs(home),
        assume_yes=assume_yes,
        dry_run=dry_run,
        upgrade=upgrade,
    )


@pytest.fixture
def commands(monkeypatch) -> list[list[str]]:
    recorded: list[list[str]] = []

    def record(cmd, **_):
        recorded.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(install.subprocess, "run", record)
    return recorded


@pytest.fixture
def go(monkeypatch, home) -> Path:
    """Pretend go is installed with GOBIN at the returned directory."""
    gobin = home / "bin"
    monkeypatch.setattr(install.shutil, "which", lambda _: "/usr/bin/go")
    monkeypatch.setattr(install, "go_bin_dir", lambda go, home: gobin)
    return gobin


def snapshot(home: Path) -> dict[str, str]:
    def describe(p: Path) -> str:
        if p.is_symlink():
            return str(p.readlink())
        return "<dir>" if p.is_dir() else p.read_text()

    return {str(p.relative_to(home)): describe(p) for p in sorted(home.rglob("*"))}


def backups(home: Path, name: str) -> list[Path]:
    return list(home.glob(f"{name}.bak.*"))


@requires_symlinks
def test_link_dotfiles_creates_symlink_and_parents(tmp_path, home):
    dotfiles = [{"name": "tigrc", "src": "assets/tig/tigrc", "dst": ".config/tig/tigrc"}]
    make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()

    dst = home / ".config/tig/tigrc"
    assert dst.is_symlink()
    assert dst.resolve() == TIGRC.resolve()


@requires_symlinks
def test_link_dotfiles_backs_up_existing_file(tmp_path, home):
    (home / ".tigrc").write_text("mine")
    dotfiles = [{"name": "tigrc", "src": "assets/tig/tigrc", "dst": ".tigrc"}]
    make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()

    assert (home / ".tigrc").resolve() == TIGRC.resolve()
    [backup] = backups(home, ".tigrc")
    assert backup.read_text() == "mine"


@requires_symlinks
def test_link_dotfiles_replaces_stale_symlink_without_backup(tmp_path, home, capsys):
    (home / ".tigrc").symlink_to(tmp_path / "elsewhere")
    dotfiles = [{"name": "tigrc", "src": "assets/tig/tigrc", "dst": ".tigrc"}]
    make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()

    assert (home / ".tigrc").resolve() == TIGRC.resolve()
    assert backups(home, ".tigrc") == []
    # nothing else records where the old link pointed
    assert re.search(r"^replace .+: it linked to .+elsewhere$", capsys.readouterr().out, re.M)


@requires_symlinks
def test_link_dotfiles_is_idempotent(tmp_path, home):
    dotfiles = [{"name": "tigrc", "src": "assets/tig/tigrc", "dst": ".tigrc"}]
    installer = make_installer(tmp_path, home, dotfiles=dotfiles)
    installer.link_dotfiles()
    before = snapshot(home)
    installer.link_dotfiles()

    assert snapshot(home) == before


@requires_symlinks
def test_link_dotfiles_backs_up_existing_directory(tmp_path, home):
    (home / ".assets").mkdir()
    (home / ".assets/mine").write_text("mine")
    dotfiles = [{"name": "assets", "src": "assets", "dst": ".assets"}]
    make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()

    assert (home / ".assets").resolve() == (install.ROOT / "assets").resolve()
    [backup] = backups(home, ".assets")
    assert (backup / "mine").read_text() == "mine"


def test_link_dotfiles_writes_gitconfig_stub(tmp_path, home):
    make_installer(tmp_path, home, system="Windows", dotfiles=[GITCONFIG_STUB]).link_dotfiles()

    dst = home / ".gitconfig"
    assert not dst.is_symlink()
    assert dst.read_bytes().decode() == (
        f"# Managed by App-env-installer; edit {GITCONFIG.as_posix()} instead\n"
        f'[include]\n    path = "{GITCONFIG.as_posix()}"\n'
    )


# PowerShell takes all of these for a single quote
@pytest.mark.parametrize("quote", ["'", "\u2018", "\u2019", "\u201a", "\u201b"])
def test_powershell_stub_quotes_path(quote):
    src = Path(f"C:/it{quote}s here/profile.ps1")
    quoted = str(src).replace(quote, quote * 2)
    assert install.STUBS["powershell"](src).splitlines()[-1] == f". '{quoted}'"


def test_vim_stub_quotes_path():
    src = Path("C:/it's here/vimrc.vim")
    lines = install.STUBS["vim"](src).splitlines()
    assert lines[0].startswith('" Managed by App-env-installer')
    assert lines[1] == "execute 'source ' . fnameescape('C:/it''s here/vimrc.vim')"
    # only the ASCII quote is special in Vimscript
    lines = install.STUBS["vim"](Path("C:/it\u2019s here/vimrc.vim")).splitlines()
    assert lines[1] == "execute 'source ' . fnameescape('C:/it\u2019s here/vimrc.vim')"


def test_link_dotfiles_stub_uses_local_app_data(tmp_path, home):
    init = {
        "src": "assets/editor/vimrc.vim",
        "dst": "nvim/init.vim",
        "base": "local_app_data",
        "stub": "vim",
    }
    make_installer(tmp_path, home, system="Windows", dotfiles=[init]).link_dotfiles()

    content = (home / "AppData/Local/nvim/init.vim").read_text()
    assert (install.ROOT / "assets/editor/vimrc.vim").as_posix() in content


def test_link_dotfiles_stub_uses_base_dir(tmp_path, home):
    profile = {
        "src": "assets/shell/profile.ps1",
        "dst": "PowerShell/profile.ps1",
        "base": "documents",
        "stub": "powershell",
    }
    make_installer(tmp_path, home, system="Windows", dotfiles=[profile]).link_dotfiles()

    content = (home / "Documents/PowerShell/profile.ps1").read_text()
    assert content.endswith(f". '{install.ROOT / 'assets/shell/profile.ps1'}'\n")


def test_link_dotfiles_stub_is_idempotent(tmp_path, home):
    installer = make_installer(tmp_path, home, system="Windows", dotfiles=[GITCONFIG_STUB])
    installer.link_dotfiles()
    before = snapshot(home)
    installer.link_dotfiles()

    assert snapshot(home) == before
    assert backups(home, ".gitconfig") == []


def test_link_dotfiles_stub_backs_up_different_file(tmp_path, home):
    (home / ".gitconfig").write_text("mine")
    make_installer(tmp_path, home, system="Windows", dotfiles=[GITCONFIG_STUB]).link_dotfiles()

    assert "[include]" in (home / ".gitconfig").read_text()
    [backup] = backups(home, ".gitconfig")
    assert backup.read_text() == "mine"


@requires_symlinks
def test_link_dotfiles_stub_replaces_symlink(tmp_path, home):
    (home / ".gitconfig").symlink_to(GITCONFIG)
    make_installer(tmp_path, home, system="Windows", dotfiles=[GITCONFIG_STUB]).link_dotfiles()

    assert not (home / ".gitconfig").is_symlink()
    assert "[include]" in (home / ".gitconfig").read_text()
    assert GITCONFIG.read_text().startswith("[core]")


def test_link_dotfiles_filters_by_os(tmp_path, home, capsys):
    dotfiles = [
        {"src": "assets/tig/tigrc", "dst": ".tigrc", "os": ["darwin", "linux"]},
        {**GITCONFIG_STUB, "os": ["windows"]},
    ]
    git_repos = [{"src": "https://example.com/r.git", "dst": "r", "os": ["linux"]}]
    installer = make_installer(
        tmp_path, home, system="Windows", dotfiles=dotfiles, git_repos=git_repos
    )
    installer.link_dotfiles()
    installer.clone_git_repos()

    assert sorted(p.name for p in home.iterdir()) == [".gitconfig"]
    # nothing to clone on this OS: no empty confirmation table
    assert "Prepare to clone" not in capsys.readouterr().out


def test_link_dotfiles_explains_missing_symlink_privilege(tmp_path, home, monkeypatch):
    # OSError only takes a winerror argument on Windows
    class PrivilegeNotHeld(OSError):
        winerror = property(lambda self: install.ERROR_PRIVILEGE_NOT_HELD)

    def symlink_to(self, target):
        raise PrivilegeNotHeld("privilege not held")

    monkeypatch.setattr(install.Path, "symlink_to", symlink_to)
    dotfiles = [{"src": "assets/tig/tigrc", "dst": ".tigrc"}]
    with pytest.raises(install.InstallerError, match="give the entry a stub"):
        make_installer(tmp_path, home, system="Windows", dotfiles=dotfiles).link_dotfiles()


def test_link_dotfiles_reraises_other_symlink_errors(tmp_path, home, monkeypatch):
    def symlink_to(self, target):
        raise PermissionError("read-only file system")

    monkeypatch.setattr(install.Path, "symlink_to", symlink_to)
    dotfiles = [{"src": "assets/tig/tigrc", "dst": ".tigrc"}]
    with pytest.raises(PermissionError, match="read-only file system"):
        make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()


@requires_symlinks
@pytest.mark.parametrize("old", ["link", "file"])
def test_link_dotfiles_failed_link_keeps_the_old_dotfile(tmp_path, home, monkeypatch, old):
    if old == "link":
        (home / ".tigrc").symlink_to(tmp_path / "elsewhere")
    else:
        (home / ".tigrc").write_text("mine")
    before = snapshot(home)

    def symlink_to(self, target):
        raise OSError("no space left on device")

    monkeypatch.setattr(install.Path, "symlink_to", symlink_to)
    dotfiles = [{"src": "assets/tig/tigrc", "dst": ".tigrc"}]
    with pytest.raises(OSError, match="no space left"):
        make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()

    assert snapshot(home) == before


def test_link_dotfiles_without_entries_for_this_os(tmp_path, home, capsys):
    dotfiles = [{"src": "assets/tig/tigrc", "dst": ".tigrc", "os": ["linux"]}]
    make_installer(tmp_path, home, dotfiles=dotfiles).link_dotfiles()

    out = capsys.readouterr().out
    assert "nothing to do: no dotfiles for Darwin in config.yaml" in out
    # no empty confirmation table either
    assert "Prepare to link" not in out
    assert list(home.iterdir()) == []


def test_link_dotfiles_dry_run_reports_backup(tmp_path, home, capsys):
    (home / ".tigrc").write_text("mine")
    dotfiles = [{"src": "assets/tig/tigrc", "dst": ".tigrc"}]
    make_installer(tmp_path, home, dry_run=True, dotfiles=dotfiles).link_dotfiles()

    dst = re.escape(str(home / ".tigrc"))
    assert re.search(rf"^backup {dst} -> {dst}\.bak\.\d{{14}}$", capsys.readouterr().out, re.M)
    assert (home / ".tigrc").read_text() == "mine"
    assert backups(home, ".tigrc") == []


def test_ensure_gitconfig_local_keeps_existing(tmp_path, home):
    installer = make_installer(tmp_path, home)
    installer.ensure_gitconfig_local()
    assert "[user]" in (home / ".gitconfig.local").read_text()

    (home / ".gitconfig.local").write_text("custom")
    installer.ensure_gitconfig_local()
    assert (home / ".gitconfig.local").read_text() == "custom"


@requires_symlinks
def test_ensure_gitconfig_local_keeps_dangling_symlink(tmp_path, home):
    # e.g. a link to a volume that is not mounted
    (home / ".gitconfig.local").symlink_to(tmp_path / "unmounted/gitconfig")
    make_installer(tmp_path, home).ensure_gitconfig_local()

    assert (home / ".gitconfig.local").is_symlink()
    assert not (tmp_path / "unmounted").exists()


def load_config(tmp_path: Path, config) -> install.ConfigMgr:
    path = tmp_path / "config.yaml"
    path.write_text(config if isinstance(config, str) else yaml.safe_dump(config), encoding="utf-8")
    return install.ConfigMgr(path)


def test_config_defaults_missing_lists_to_empty(tmp_path):
    config = load_config(tmp_path, "nerd_fonts:\n")
    assert config.dotfiles == config.git_repos == config.go_tools == config.nerd_fonts == []


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ("dotfiles: [", "cannot parse"),
        ("- a\n", "top level must be a mapping"),
        ({"dotfile": []}, "unknown keys"),
        ({"go_tools": "gopls"}, "go_tools must be a list"),
        ({"dotfiles": [{"src": "assets/tig/tigrc"}]}, "needs string src and dst"),
        ({"dotfiles": [{"src": "assets/nope", "dst": ".nope"}]}, "dotfile src not found"),
        ({"git_repos": [{"src": "https://example.com/r.git", "dst": "/tmp/r"}]}, "inside \\$HOME"),
        ({"git_repos": [{"src": "https://example.com/r.git", "dst": "a/../../r"}]}, "inside"),
        ({"dotfiles": [{"src": "assets", "dst": "."}]}, "inside \\$HOME"),
        ({"nerd_fonts": [{"name": "Meslo"}]}, "nerd_fonts entries must be strings"),
        ({"go_tools": ["golang.org/x/tools/gopls"]}, "go_tools entry needs a version"),
        ({"dotfiles": [{**GITCONFIG_STUB, "oss": ["windows"]}]}, "unknown keys \\['oss'\\]"),
        (
            {"git_repos": [{"src": "https://example.com/r.git", "dst": "r", "stubs": 1}]},
            "unknown keys",
        ),
        ({"dotfiles": [{**GITCONFIG_STUB, "os": ["beos"]}]}, "os must be a non-empty list"),
        ({"dotfiles": [{**GITCONFIG_STUB, "os": []}]}, "os must be a non-empty list"),
        ({"dotfiles": [{**GITCONFIG_STUB, "os": [["linux"]]}]}, "os must be a non-empty list"),
        ({"dotfiles": [{**GITCONFIG_STUB, "base": "desktop"}]}, "base must be one of"),
        ({"dotfiles": [{**GITCONFIG_STUB, "stub": "zshrc"}]}, "stub must be a dotfile"),
        ({"dotfiles": [{**GITCONFIG_STUB, "stub": ["vim"]}]}, "stub must be a dotfile"),
        ({"dotfiles": [{**GITCONFIG_STUB, "depth": 1}]}, "depth must be a git_repos entry's"),
        ({"git_repos": [{"src": "https://example.com/r.git", "dst": "r", "depth": 0}]}, "depth"),
        ({"git_repos": [{"src": "https://example.com/r.git", "dst": "r", "depth": "1"}]}, "depth"),
        ({"git_repos": [{"src": "https://example.com/r.git", "dst": "r", "depth": True}]}, "depth"),
        (
            {"git_repos": [{"src": "https://example.com/r.git", "dst": "r", "stub": "gitconfig"}]},
            "stub must be a dotfile",
        ),
        (
            {
                "dotfiles": [
                    {"src": "assets/git/gitconfig", "dst": ".gitconfig", "os": ["linux"]},
                    {**GITCONFIG_STUB, "os": ["linux", "windows"]},
                ]
            },
            "duplicate dst: .gitconfig",
        ),
        (
            {
                "dotfiles": [{"src": "assets/tig/tigrc", "dst": ".tigrc"}],
                "git_repos": [{"src": "https://example.com/r.git", "dst": "./.tigrc"}],
            },
            "duplicate dst: .tigrc",
        ),
    ],
)
def test_config_rejects_invalid(tmp_path, config, error):
    with pytest.raises(install.InstallerError, match=error):
        load_config(tmp_path, config)


def test_repo_config_is_valid():
    config = install.ConfigMgr()
    assert config.dotfiles
    assert config.git_repos


def test_config_allows_same_dst_for_disjoint_os(tmp_path):
    dotfiles = [
        {"src": "assets/git/gitconfig", "dst": ".gitconfig", "os": ["darwin", "linux"]},
        {**GITCONFIG_STUB, "os": ["windows"]},
    ]
    assert len(load_config(tmp_path, {"dotfiles": dotfiles}).dotfiles) == 2


def test_repo_config_windows_uses_only_stubs(home):
    installer = install.Installer(
        home=home,
        system="Windows",
        config_mgr=install.ConfigMgr(),
        base_dirs=base_dirs(home),
    )
    entries = installer._entries("dotfiles")
    assert sorted(e["name"] for e in entries) == [
        "gitconfig_stub",
        "nvim_init_stub",
        "powershell_profile",
    ]
    assert all("stub" in e for e in entries)
    assert installer._entries("git_repos") == []


def test_default_base_dirs_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "windows_documents", lambda: tmp_path / "OneDrive/Documents")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData/Local"))

    assert install.default_base_dirs(tmp_path, "Windows") == {
        "home": tmp_path,
        "documents": tmp_path / "OneDrive/Documents",
        "local_app_data": tmp_path / "AppData/Local",
    }


@pytest.mark.skipif(sys.platform != "win32", reason="Windows known folder API")
def test_windows_documents_resolves_an_existing_folder():
    # Read-only: it only asks Windows where the folder is
    assert ORIGINAL.windows_documents().is_dir()


@pytest.mark.parametrize(
    ("release", "wsl"),
    [("5.15.167.4-microsoft-standard-WSL2", True), ("6.8.0-45-generic", False)],
    ids=["wsl", "linux"],
)
def test_is_wsl(monkeypatch, release, wsl):
    monkeypatch.setattr(install.platform, "uname", lambda: types.SimpleNamespace(release=release))
    assert ORIGINAL.is_wsl() is wsl


class FakeWinreg:
    """The winreg calls the font registration makes, kept in a dict instead of the registry."""

    HKEY_CURRENT_USER = "HKCU"
    KEY_SET_VALUE = 0x2
    REG_SZ = 1

    def __init__(self):
        self.values: dict[str, str] = {}
        self.opened: list[tuple] = []

    def OpenKey(self, root, key, reserved, access):
        self.opened.append((root, key, access))
        return contextlib.nullcontext("key")

    def SetValueEx(self, key, name, reserved, kind, value):
        assert (key, kind) == ("key", self.REG_SZ)
        self.values[name] = value

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


def test_windows_font_registration(tmp_path, monkeypatch):
    winreg = FakeWinreg()
    monkeypatch.setitem(sys.modules, "winreg", winreg)
    ttf = tmp_path / "MesloLGSNerdFont-Regular.ttf"

    ORIGINAL.register_windows_font(ttf)
    assert winreg.values == {"MesloLGSNerdFont-Regular (TrueType)": str(ttf)}
    ORIGINAL.unregister_windows_font(ttf)
    assert winreg.values == {}
    # a value that is already gone is fine
    ORIGINAL.unregister_windows_font(ttf)
    assert {key for _, key, _ in winreg.opened} == {install.WINDOWS_FONTS_KEY}


def test_docs_dotfiles_table_matches_config():
    doc = (install.ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    section = doc.split("## Dotfiles Linked", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| `([^`]+)`\s*\| `([^`]+)`\s*\| ([a-z, ]+?)\s*\|$", section, re.MULTILINE)
    prefixes = {"home": "~/", "documents": "Documents/", "local_app_data": "%LOCALAPPDATA%/"}
    expected = [
        (
            f["src"],
            prefixes[f.get("base", "home")] + f["dst"],
            ", ".join(f.get("os", sorted(install.OS_NAMES))),
        )
        for f in install.ConfigMgr().dotfiles
    ]
    assert sorted((src.rstrip("/"), dst, os) for src, dst, os in rows) == sorted(expected)


def test_docs_make_targets_match_makefile():
    makefile = (install.ROOT / "Makefile").read_text(encoding="utf-8")
    targets = re.search(r"^\.PHONY: (.+)$", makefile, re.MULTILINE).group(1).split()
    doc = (install.ROOT / "docs" / "development.md").read_text(encoding="utf-8")
    assert re.findall(r"^\| `make ([a-z_-]+)`", doc, re.MULTILINE) == targets


def test_clone_git_repos_runs_git_clone(tmp_path, home, commands):
    git_repos = [{"name": "repo", "src": "https://example.com/repo.git", "dst": "src/repo"}]
    make_installer(tmp_path, home, git_repos=git_repos).clone_git_repos()

    dst = str(home / "src/repo")
    assert commands == [["git", "clone", "--recurse-submodules", git_repos[0]["src"], dst]]
    assert (home / "src").is_dir()


def test_clone_git_repos_clones_shallow_with_depth(tmp_path, home, commands):
    git_repos = [{"src": "https://example.com/repo.git", "dst": "repo", "depth": 1}]
    make_installer(tmp_path, home, git_repos=git_repos).clone_git_repos()

    assert commands == [
        [
            "git",
            "clone",
            "--recurse-submodules",
            "--depth",
            "1",
            "--shallow-submodules",
            "https://example.com/repo.git",
            str(home / "repo"),
        ]
    ]


@pytest.mark.parametrize("kind", ["directory", "file"])
def test_clone_skips_existing_repo(tmp_path, home, commands, kind):
    (home / "repo").mkdir()
    if kind == "directory":
        (home / "repo/.git").mkdir()
    else:
        # a submodule or a worktree
        (home / "repo/.git").write_text("gitdir: ../elsewhere")
    git_repos = [{"name": "repo", "src": "https://example.com/repo.git", "dst": "repo"}]
    make_installer(tmp_path, home, git_repos=git_repos).clone_git_repos()

    assert commands == []


def test_declined_confirmation_changes_nothing(tmp_path, home, monkeypatch, commands, go):
    monkeypatch.setattr(install.click, "confirm", lambda *args, **kwargs: False)
    installer = make_installer(
        tmp_path,
        home,
        assume_yes=False,
        dotfiles=[{"src": "assets/tig/tigrc", "dst": ".tigrc"}],
        git_repos=[{"src": "https://example.com/repo.git", "dst": "repo"}],
        go_tools=["example.com/tool@latest"],
    )

    installer.link_dotfiles()
    installer.clone_git_repos()
    installer.install_go_tools()

    assert commands == []
    assert list(home.iterdir()) == []


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (f"{os.sep}custom{os.sep}bin\n{os.sep}gopath\n", f"{os.sep}custom{os.sep}bin"),
        (f"\n{os.sep}gopath\n", f"{os.sep}gopath{os.sep}bin"),
    ],
    ids=["gobin", "gopath"],
)
def test_go_bin_dir_asks_go_env(tmp_path, monkeypatch, stdout, expected):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        # go prints UTF-8, also on Windows, where the default is the ANSI code page
        assert kwargs["encoding"] == "utf-8"
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout)

    monkeypatch.setattr(install.subprocess, "run", run)

    assert install.go_bin_dir("/usr/bin/go", tmp_path) == Path(expected)
    assert calls == [["/usr/bin/go", "env", "GOBIN", "GOPATH"]]


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"GOBIN": "gobin"}, "gobin"),
        ({"GOPATH": os.pathsep.join(["first", "second"])}, os.path.join("first", "bin")),
        ({}, None),
    ],
    ids=["gobin", "gopath", "default"],
)
def test_go_bin_dir_without_go_reads_environment(tmp_path, monkeypatch, env, expected):
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    expected_dir = Path(expected) if expected else tmp_path / "go/bin"
    assert install.go_bin_dir(None, tmp_path) == expected_dir


def test_install_go_tools_runs_go_install(tmp_path, home, commands, go):
    tools = ["example.com/a@latest", "example.com/b@v1"]
    make_installer(tmp_path, home, go_tools=tools).install_go_tools()

    # they run side by side, so in no particular order
    assert sorted(commands) == [["/usr/bin/go", "install", tool] for tool in tools]


def test_install_go_tools_reports_every_failure(tmp_path, home, monkeypatch, capsys, go):
    tools = ["example.com/a@latest", "example.com/b@latest", "example.com/c@latest"]
    ran = []

    def fake_run(cmd, **_):
        ran.append(cmd[-1])
        failed = cmd[-1] != tools[1]
        return subprocess.CompletedProcess(cmd, int(failed), "", f"{cmd[-1]} broke" * failed)

    monkeypatch.setattr(install.subprocess, "run", fake_run)
    installer = make_installer(tmp_path, home, go_tools=tools)

    with pytest.raises(install.InstallerError, match="2 of 3 commands failed") as error:
        installer.install_go_tools()

    assert sorted(ran) == tools
    assert sorted(str(error.value).split(": ", 1)[1].split(", ")) == [tools[0], tools[2]]
    out = capsys.readouterr()
    assert f"done {tools[1]}" in out.out
    assert f"{tools[0]} broke" in out.err
    assert f"failed {tools[2]} (exit code 1)" in out.err


@pytest.mark.parametrize(
    ("pkg", "system", "binary"),
    [
        ("golang.org/x/tools/gopls@latest", "Linux", "gopls"),
        ("github.com/mikefarah/yq/v4@latest", "Darwin", "yq"),
        ("github.com/go-delve/delve/cmd/dlv@v1.25.0", "Windows", "dlv.exe"),
    ],
)
def test_go_tool_binary(pkg, system, binary):
    assert install.go_tool_binary(pkg, system) == binary


@pytest.mark.parametrize(("upgrade", "installed"), [(False, ["b"]), (True, ["a", "b"])])
def test_install_go_tools_skips_installed_unless_upgrade(
    tmp_path, home, commands, go, upgrade, installed
):
    go.mkdir()
    (go / "a").write_text("")
    tools = ["example.com/a@latest", "example.com/b/v2@latest"]
    make_installer(tmp_path, home, upgrade=upgrade, go_tools=tools).install_go_tools()

    expected = {"a": tools[0], "b": tools[1]}
    installs = [cmd for cmd in commands if cmd[1] == "install"]
    assert sorted(installs) == [["/usr/bin/go", "install", expected[name]] for name in installed]


@pytest.fixture
def fake_go(monkeypatch, go):
    """Answer go env, go version -m and go list -m like go would; record what gets installed.

    Set fake_go.builds[binary name] = (go version, module, version) for tools that exist,
    fake_go.latest[module@query] = version, and fake_go.list_error to make go list fail.
    """

    fake = types.SimpleNamespace(
        goversion="go1.27.4", builds={}, latest={}, list_error="", listed=[], installs=[]
    )

    def run(cmd, **_):
        def done(stdout="", code=0, stderr=""):
            return subprocess.CompletedProcess(cmd, code, stdout, stderr)

        match cmd[1:]:
            case ["env", "GOVERSION"]:
                return done(f"{fake.goversion}\n")
            case ["version", "-m", binary]:
                if Path(binary).name not in fake.builds:
                    return done(code=1, stderr="not a Go binary")
                built_with, module, version = fake.builds[Path(binary).name]
                mod = f"\tmod\t{module}\t{version}\th1:x=\n"
                return done(f"{binary}: {built_with}\n\tpath\tx\n{mod}")
            case ["list", "-m", "-f", _, *queries]:
                fake.listed.append(queries)
                if fake.list_error:
                    return done(code=1, stderr=fake.list_error)
                return done("".join(f"{q.split('@')[0]} {fake.latest[q]}\n" for q in queries))
            case ["install", pkg]:
                fake.installs.append(pkg)
                return done()
        raise AssertionError(f"unexpected call: {cmd}")

    monkeypatch.setattr(install.subprocess, "run", run)
    go.mkdir()
    return fake


def test_install_go_tools_upgrade_rebuilds_only_outdated_tools(tmp_path, home, capsys, fake_go):
    tools = {
        "current": "example.com/current@latest",
        "newer": "example.com/newer/cmd/newer@latest",
        "oldgo": "example.com/oldgo@latest",
        "pinned": "example.com/pinned@v1.2.0",
        "repinned": "example.com/repinned@v1.3.0",
    }
    gobin = home / "bin"
    for name in tools:
        (gobin / name).write_text("")
    fake_go.builds = {
        "current": ("go1.27.4", "example.com/current", "v1.0.0"),
        "newer": ("go1.27.4", "example.com/newer", "v1.0.0"),
        "oldgo": ("go1.26.9", "example.com/oldgo", "v1.0.0"),
        "pinned": ("go1.27.4", "example.com/pinned", "v1.2.0"),
        "repinned": ("go1.27.4", "example.com/repinned", "v1.2.0"),
    }
    fake_go.latest = {
        "example.com/current@latest": "v1.0.0",
        "example.com/newer@latest": "v1.1.0",
        "example.com/oldgo@latest": "v1.0.0",
    }
    make_installer(tmp_path, home, upgrade=True, go_tools=list(tools.values())).install_go_tools()

    assert sorted(fake_go.installs) == sorted(tools[n] for n in ("newer", "oldgo", "repinned"))
    # one lookup for every @latest tool; the pinned ones need none
    assert fake_go.listed == [sorted(fake_go.latest)]
    out = capsys.readouterr().out
    assert f"skip {gobin / 'current'}: example.com/current v1.0.0 is up to date" in out
    assert f"update {gobin / 'newer'}: example.com/newer v1.0.0 -> v1.1.0" in out
    assert "built with go1.26.9, rebuilding with go1.27.4" in out
    assert f"skip {gobin / 'pinned'}" in out
    assert "example.com/repinned v1.2.0 -> v1.3.0" in out


def test_install_go_tools_upgrade_all_current_installs_nothing(tmp_path, home, capsys, fake_go):
    (home / "bin/gopls").write_text("")
    fake_go.builds = {"gopls": ("go1.28.0", "golang.org/x/tools/gopls", "v0.24.0")}
    fake_go.latest = {"golang.org/x/tools/gopls@latest": "v0.24.0"}
    tools = ["golang.org/x/tools/gopls@latest"]
    make_installer(tmp_path, home, upgrade=True, go_tools=tools).install_go_tools()

    # a binary from a newer Go (GOTOOLCHAIN switched for the build) is not rebuilt
    assert fake_go.installs == []
    assert "nothing to do: all go tools up to date" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("build", "why"),
    [
        (None, "cannot read its build info"),
        (("go1.27.4", "example.com/other", "v1.0.0"), "built from example.com/other"),
    ],
)
def test_install_go_tools_upgrade_rebuilds_unknown_builds(
    tmp_path, home, capsys, fake_go, build, why
):
    (home / "bin/tool").write_text("")
    if build:
        fake_go.builds = {"tool": build}
        fake_go.latest = {"example.com/other@latest": "v1.0.0"}
    tools = ["example.com/tool@latest"]
    make_installer(tmp_path, home, upgrade=True, go_tools=tools).install_go_tools()

    assert fake_go.installs == tools
    assert why in capsys.readouterr().out


def test_install_go_tools_upgrade_rebuilds_all_when_lookup_fails(tmp_path, home, capsys, fake_go):
    for name in ("a", "b"):
        (home / "bin" / name).write_text("")
        fake_go.builds[name] = ("go1.27.4", f"example.com/{name}", "v1.0.0")
    fake_go.list_error = "proxy.golang.org: no such host"
    tools = ["example.com/a@latest", "example.com/b@latest"]
    make_installer(tmp_path, home, upgrade=True, go_tools=tools).install_go_tools()

    assert sorted(fake_go.installs) == tools
    err = capsys.readouterr().err
    assert "cannot look up the latest go tool versions, updating all" in err
    assert "no such host" in err


@pytest.mark.parametrize(
    ("version", "expected"),
    [("go1.27.4", (1, 27, 4)), ("go1.28", (1, 28, 0)), ("go1.28rc1", (1, 28, 0)), ("devel", None)],
)
def test_go_version_tuple(version, expected):
    assert install.go_version_tuple(version) == expected


@pytest.mark.parametrize(
    ("stdout", "code", "expected"),
    [
        (
            "/b/tool: go1.27.4\n\tpath\texample.com/tool\n\tmod\texample.com/tool\tv1.2.0\th1:x=\n",
            0,
            ("go1.27.4", "example.com/tool", "v1.2.0"),
        ),
        # go build of loose files: no main module to compare with config.yaml
        ("/b/tool: go1.27.4\n\tpath\tcommand-line-arguments\n", 0, None),
        ("", 1, None),
    ],
    ids=["module", "no-module", "not-a-go-binary"],
)
def test_go_build_info(monkeypatch, stdout, code, expected):
    def run(cmd, **_):
        return subprocess.CompletedProcess(cmd, code, stdout, "")

    monkeypatch.setattr(install.subprocess, "run", run)
    assert install.go_build_info("/usr/bin/go", Path("/b/tool")) == expected


def test_resolve_go_modules_without_queries_runs_nothing():
    assert install.resolve_go_modules("/usr/bin/go", []) == {}


def test_install_go_tools_skips_without_go(tmp_path, home, commands, capsys):
    make_installer(tmp_path, home, go_tools=["example.com/tool@latest"]).install_go_tools()

    assert commands == []
    assert "go not found" in capsys.readouterr().err


@pytest.fixture
def cli_home(home, monkeypatch) -> Path:
    monkeypatch.setattr(install.Path, "home", lambda: home)
    monkeypatch.setattr(install, "check_supported", lambda: "Darwin")
    return home


@requires_symlinks
def test_cli_links_dotfiles_by_default(cli_home):
    result = CliRunner().invoke(install.cli, ["-y"])

    assert result.exit_code == 0, result.output
    assert (cli_home / ".tigrc").resolve() == TIGRC.resolve()
    assert (cli_home / ".gitconfig.local").is_file()
    assert not (cli_home / ".oh-my-zsh").exists()


def test_cli_dry_run_all_changes_nothing(cli_home):
    result = CliRunner().invoke(install.cli, ["-a", "-y", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "git clone" in result.output
    assert list(cli_home.iterdir()) == []


@pytest.mark.parametrize(
    ("flag", "title"),
    [
        ("-d", "Prepare to link dotfiles"),
        ("-g", "Prepare to clone git repos"),
        ("-t", "Prepare to install go tools"),
    ],
)
def test_cli_runs_only_the_selected_action(cli_home, flag, title):
    result = CliRunner().invoke(install.cli, [flag, "-y", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert re.findall(r"^Prepare to [a-z ]+", result.output, re.MULTILINE) == [title]


def test_cli_prints_plan_and_numbered_steps(cli_home):
    result = CliRunner().invoke(install.cli, ["-a", "-y", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert "install.py: install (dry run: nothing will be changed)" in result.output
    titles = ["Link dotfiles", "Install Nerd Fonts", "Clone git repos", "Install Go tools"]
    plan = [f"    {i}. {title}" for i, title in enumerate(titles, 1)]
    assert [line for line in result.output.splitlines() if line in plan] == plan
    headings = re.findall(r"^  --> \[(\d)/(\d)\] (.+)$", result.output, re.MULTILINE)
    assert headings == [(str(i), "4", title) for i, title in enumerate(titles, 1)]
    assert "took" not in result.output
    assert result.output.rstrip().endswith("Dry run finished: nothing was changed")


def test_cli_plan_shows_upgrade_mode_and_only_selected_steps(cli_home):
    result = CliRunner().invoke(install.cli, ["-t", "-y", "--dry-run", "--upgrade"])

    assert result.exit_code == 0, result.output
    assert "install.py: upgrade (dry run" in result.output
    assert re.findall(r"^  --> .+$", result.output, re.MULTILINE) == [
        "  --> [1/1] Install Go tools"
    ]


def test_cli_upgrade_dry_run_reinstalls_go_tools(cli_home, go):
    go.mkdir()
    (go / "gopls").write_text("")

    plain = CliRunner().invoke(install.cli, ["-t", "-y", "--dry-run"])
    upgrade = CliRunner().invoke(install.cli, ["-t", "-y", "--dry-run", "--upgrade"])

    assert plain.exit_code == upgrade.exit_code == 0, plain.output + upgrade.output
    assert "go install golang.org/x/tools/gopls@latest" not in plain.output
    assert "go install golang.org/x/tools/gopls@latest" in upgrade.output


@pytest.mark.parametrize(("args", "warned"), [(["--upgrade"], True), (["-t", "--upgrade"], False)])
def test_cli_warns_when_upgrade_has_no_effect(cli_home, args, warned):
    result = CliRunner().invoke(install.cli, [*args, "-y", "--dry-run"])

    assert result.exit_code == 0, result.output
    assert ("--upgrade has no effect" in result.stderr) is warned


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (install.NotSupportError("does not support Plan9"), "does not support Plan9"),
        # a download cut short; not an OSError
        (http.client.IncompleteRead(b"x", 1), "IncompleteRead(1 bytes read, 1 more expected)"),
    ],
    ids=["installer-error", "incomplete-read"],
)
def test_cli_reports_errors_with_exit_code(cli_home, monkeypatch, error, message):
    def fail():
        raise error

    monkeypatch.setattr(install, "check_supported", fail)
    result = CliRunner().invoke(install.cli, ["-y"])

    assert result.exit_code == 1
    assert f"error: {message}" in result.output


def test_run_steps_prints_how_long_each_step_took(capsys, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(install.time, "monotonic", lambda: now[0])

    def slow():
        now[0] += 65.9

    install.run_steps([("Quick", lambda: None), ("Slow", slow)], mode="install", dry_run=False)

    out = capsys.readouterr().out
    assert re.findall(r"^  \[.+$", out, re.MULTILINE) == ["  [1/2] took 0m0s", "  [2/2] took 1m5s"]


def test_run_steps_names_the_failed_step(capsys):
    ran = []

    def broken():
        raise install.InstallerError("boom")

    steps = [("First", lambda: ran.append("first")), ("Broken", broken), ("Never", ran.clear)]
    with pytest.raises(install.InstallerError, match="boom"):
        install.run_steps(steps, mode="install", dry_run=False)

    assert ran == ["first"]
    out, err = capsys.readouterr()
    assert "  --> [2/3] Broken" in out
    assert "[3/3]" not in out
    assert err == "error: step [2/3] Broken failed\n"


@pytest.mark.parametrize(
    ("env", "url", "auth"),
    [
        ({"GH_TOKEN": "t0k"}, install.NERD_FONTS_RELEASE_API, "Bearer t0k"),
        ({"GITHUB_TOKEN": "t1k", "GH_TOKEN": "t0k"}, install.NERD_FONTS_RELEASE_API, "Bearer t1k"),
        ({"GH_TOKEN": "t0k"}, "https://github.com/o/r/releases/download/v1/a.tar.xz", None),
        ({}, install.NERD_FONTS_RELEASE_API, None),
        # read from a CRLF file
        ({"GH_TOKEN": "t0k\r\n"}, install.NERD_FONTS_RELEASE_API, "Bearer t0k"),
        ({"GITHUB_TOKEN": "\n", "GH_TOKEN": "t0k"}, install.NERD_FONTS_RELEASE_API, "Bearer t0k"),
    ],
)
def test_fetch_sends_token_only_to_github_api(monkeypatch, env, url, auth):
    requests = []

    def urlopen(req, timeout):
        requests.append(req)
        return io.BytesIO(b"ok")

    monkeypatch.setattr(install.urllib.request, "urlopen", urlopen)
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert install.fetch(url) == b"ok"
    [req] = requests
    assert req.get_header("Authorization") == auth
    # never forwarded to a redirect target
    assert "Authorization" not in req.headers


@pytest.mark.parametrize(
    "token", ["s3cret\ns3cret", "\u201cs3cret\u201d"], ids=["newline", "quotes"]
)
def test_malformed_token_is_not_printed(monkeypatch, token):
    # http.client checks headers only once connected, so do its check here
    def urlopen(req, timeout):
        connection = http.client.HTTPSConnection("api.github.com")
        connection.putrequest("GET", "/")
        connection.putheader("Authorization", req.get_header("Authorization"))

    monkeypatch.setattr(install.urllib.request, "urlopen", urlopen)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", token)

    with pytest.raises(install.InstallerError, match="GITHUB_TOKEN") as error:
        install.Installer._nerd_font_assets()
    assert "s3cret" not in str(error.value)


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(install.NERD_FONTS_RELEASE_API, code, "error", {}, None)


def fake_urlopen(monkeypatch, outcomes: list) -> list[int]:
    """Make urlopen raise (exceptions) or return (bytes) the outcomes in turn; returns sleeps."""
    queue = list(outcomes)
    sleeps: list[int] = []

    def urlopen(req, timeout):
        outcome = queue.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return io.BytesIO(outcome)

    monkeypatch.setattr(install.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(install.time, "sleep", sleeps.append)
    return sleeps


@pytest.mark.parametrize(
    "error",
    [http_error(503), http_error(429), TimeoutError("timed out"), http.client.IncompleteRead(b"")],
    ids=["5xx", "429", "timeout", "incomplete-read"],
)
def test_fetch_retries_transient_errors(monkeypatch, error):
    sleeps = fake_urlopen(monkeypatch, [error, error, b"ok"])

    assert install.fetch(install.NERD_FONTS_RELEASE_API) == b"ok"
    assert sleeps == [1, 2]


@pytest.mark.parametrize(
    ("error", "attempts"),
    [(http_error(403), 1), (http_error(404), 1), (http_error(503), 3), (TimeoutError("t"), 3)],
    ids=["rate-limit", "not-found", "5xx", "timeout"],
)
def test_fetch_gives_up(monkeypatch, error, attempts):
    sleeps = fake_urlopen(monkeypatch, [error] * attempts)

    with pytest.raises(type(error)):
        install.fetch(install.NERD_FONTS_RELEASE_API)
    assert len(sleeps) == attempts - 1


def make_font_archive(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def nerd_fonts_release(monkeypatch):
    """Serve a fake nerd-fonts release; returns (archives, fetched urls, run commands)."""
    archives: dict[str, bytes] = {}
    fetched: list[str] = []
    commands: list[list[str]] = []

    def fetch(url):
        fetched.append(url)
        if url == install.NERD_FONTS_RELEASE_API:
            assets = [
                {
                    "name": name,
                    "browser_download_url": f"https://example.com/{name}",
                    "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
                }
                for name, data in archives.items()
            ]
            return json.dumps({"tag_name": "v0.0.0", "assets": assets}).encode()
        return archives[url.rsplit("/", 1)[1]]

    monkeypatch.setattr(install, "fetch", fetch)
    monkeypatch.setattr(install.subprocess, "run", lambda cmd, **_: commands.append(cmd))
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/usr/bin/{name}")
    return archives, fetched, commands


def test_install_fonts_extracts_ttf_only(tmp_path, home, nerd_fonts_release):
    archives, _, commands = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"A.ttf": b"font", "LICENSE.txt": b"text"})

    make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()

    font_dir = home / ".local/share/fonts/NerdFonts"
    assert sorted(p.name for p in (font_dir / "Meslo").iterdir()) == [".release", "A.ttf"]
    assert (font_dir / "Meslo/.release").read_text() == "v0.0.0\n"
    assert sorted(p.name for p in font_dir.iterdir()) == ["Meslo"]
    assert commands == [["fc-cache", "-f", str(font_dir)]]


def test_install_fonts_without_fc_cache(tmp_path, home, nerd_fonts_release, monkeypatch, capsys):
    archives, _, commands = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"A.ttf": b"font"})
    monkeypatch.setattr(install.shutil, "which", lambda _: None)

    make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()

    assert (home / ".local/share/fonts/NerdFonts/Meslo/A.ttf").is_file()
    assert commands == []
    assert "fc-cache not found" in capsys.readouterr().err


def test_install_fonts_rejects_archive_without_ttf(tmp_path, home, nerd_fonts_release):
    archives, _, _ = nerd_fonts_release
    archives["Hasklig.tar.xz"] = make_font_archive({"A.otf": b"font"})

    with pytest.raises(install.InstallerError, match="no .ttf files"):
        make_installer(tmp_path, home, system="Linux", nerd_fonts=["Hasklig"]).install_fonts()
    assert list((home / ".local/share/fonts/NerdFonts").iterdir()) == []


def test_install_fonts_locked_font_keeps_the_old_release(
    tmp_path, home, nerd_fonts_release, monkeypatch
):
    archives, _, _ = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"New.ttf": b"font"})
    font_dir = home / ".local/share/fonts/NerdFonts/Meslo"
    font_dir.mkdir(parents=True)
    (font_dir / "Old.ttf").write_bytes(b"font")
    (font_dir / ".release").write_text("v-old\n")
    before = snapshot(home)
    rename = Path.rename

    # Windows refuses to rename a directory while a file in it is open
    def locked(self, target):
        if self == font_dir:
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(install.Path, "rename", locked)
    installer = make_installer(tmp_path, home, upgrade=True, system="Linux", nerd_fonts=["Meslo"])
    with pytest.raises(PermissionError, match="in use"):
        installer.install_fonts()

    assert snapshot(home) == before


def test_install_fonts_registers_windows_fonts(tmp_path, home, nerd_fonts_release, monkeypatch):
    archives, _, commands = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"A.ttf": b"font", "B.ttf": b"font"})
    registered: list[Path] = []
    monkeypatch.setattr(install, "register_windows_font", registered.append)

    make_installer(tmp_path, home, system="Windows", nerd_fonts=["Meslo"]).install_fonts()

    font_dir = home / "AppData/Local/Microsoft/Windows/Fonts/NerdFonts/Meslo"
    assert registered == [font_dir / "A.ttf", font_dir / "B.ttf"]
    assert commands == []


def test_install_fonts_failed_registration_is_retried(
    tmp_path, home, nerd_fonts_release, monkeypatch
):
    archives, _, _ = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"A.ttf": b"font"})

    def fail(ttf):
        raise OSError("registry unavailable")

    installer = make_installer(tmp_path, home, system="Windows", nerd_fonts=["Meslo"])
    monkeypatch.setattr(install, "register_windows_font", fail)
    with pytest.raises(OSError):
        installer.install_fonts()

    registered: list[Path] = []
    monkeypatch.setattr(install, "register_windows_font", registered.append)
    installer.install_fonts()

    font_dir = home / "AppData/Local/Microsoft/Windows/Fonts/NerdFonts/Meslo"
    assert registered == [font_dir / "A.ttf"]
    assert (font_dir / ".release").is_file()


def test_install_fonts_skips_wsl(tmp_path, home, nerd_fonts_release, monkeypatch):
    _, fetched, commands = nerd_fonts_release
    monkeypatch.setattr(install, "is_wsl", lambda: True)

    make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()

    assert (fetched, commands) == ([], [])


def test_install_fonts_skips_installed(tmp_path, home, nerd_fonts_release):
    _, fetched, commands = nerd_fonts_release
    font = home / ".local/share/fonts/NerdFonts/Meslo/A.ttf"
    font.parent.mkdir(parents=True)
    font.write_bytes(b"font")
    (font.parent / ".release").write_text("v-old\n")

    make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()

    assert fetched == []
    assert commands == []


@pytest.mark.parametrize("upgrade", [False, True], ids=["install", "upgrade"])
@pytest.mark.parametrize("left", ["A.ttf", ".release"])
def test_install_fonts_completes_a_partial_install(
    tmp_path, home, nerd_fonts_release, left, upgrade
):
    archives, _, _ = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"A.ttf": b"font"})
    font_dir = home / ".local/share/fonts/NerdFonts/Meslo"
    font_dir.mkdir(parents=True)
    (font_dir / left).write_text("v0.0.0\n")

    installer = make_installer(
        tmp_path, home, upgrade=upgrade, system="Linux", nerd_fonts=["Meslo"]
    )
    installer.install_fonts()

    assert (font_dir / "A.ttf").read_bytes() == b"font"
    assert (font_dir / ".release").read_text() == "v0.0.0\n"


@pytest.mark.parametrize(("release", "reinstalled"), [("v0.0.0", False), ("v-old", True)])
def test_install_fonts_upgrade_replaces_older_release(
    tmp_path, home, nerd_fonts_release, release, reinstalled
):
    archives, _, commands = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"New.ttf": b"font"})
    font_dir = home / ".local/share/fonts/NerdFonts/Meslo"
    font_dir.mkdir(parents=True)
    (font_dir / "Old.ttf").write_bytes(b"font")
    (font_dir / ".release").write_text(f"{release}\n")

    installer = make_installer(tmp_path, home, upgrade=True, system="Linux", nerd_fonts=["Meslo"])
    installer.install_fonts()

    ttfs = sorted(p.name for p in font_dir.glob("*.ttf"))
    assert ttfs == (["New.ttf"] if reinstalled else ["Old.ttf"])
    assert (font_dir / ".release").read_text() == "v0.0.0\n"
    assert commands == [["fc-cache", "-f", str(font_dir.parent)]]


def test_install_fonts_upgrade_unregisters_dropped_windows_fonts(
    tmp_path, home, nerd_fonts_release, monkeypatch
):
    archives, _, _ = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"Kept.ttf": b"font", "New.ttf": b"font"})
    font_dir = home / "AppData/Local/Microsoft/Windows/Fonts/NerdFonts/Meslo"
    font_dir.mkdir(parents=True)
    for name in ("Kept.ttf", "Old.ttf"):
        (font_dir / name).write_bytes(b"font")
    (font_dir / ".release").write_text("v-old\n")
    registered: list[Path] = []
    unregistered: list[Path] = []
    monkeypatch.setattr(install, "register_windows_font", registered.append)
    monkeypatch.setattr(install, "unregister_windows_font", unregistered.append)

    installer = make_installer(tmp_path, home, upgrade=True, system="Windows", nerd_fonts=["Meslo"])
    installer.install_fonts()

    assert unregistered == [font_dir / "Old.ttf"]
    assert registered == [font_dir / "Kept.ttf", font_dir / "New.ttf"]


def test_install_fonts_rejects_digest_mismatch(tmp_path, home, nerd_fonts_release, monkeypatch):
    archives, _, _ = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"A.ttf": b"font"})
    fake_fetch = install.fetch
    monkeypatch.setattr(
        install, "fetch", lambda url: b"tampered" if url.endswith(".xz") else fake_fetch(url)
    )

    with pytest.raises(install.InstallerError, match="sha256 mismatch"):
        make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()
    assert not (home / ".local/share/fonts").exists()


def test_install_fonts_rejects_path_traversal(tmp_path, home, nerd_fonts_release):
    archives, _, _ = nerd_fonts_release
    archives["Meslo.tar.xz"] = make_font_archive({"../../evil.ttf": b"font"})

    with pytest.raises(install.InstallerError, match="cannot extract"):
        make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()
    assert not (home / ".local/share/fonts/NerdFonts/Meslo").exists()
    assert list(home.parent.rglob("evil.ttf")) == []


def test_install_fonts_rejects_missing_digest(tmp_path, home, nerd_fonts_release, monkeypatch):
    _, fetched, _ = nerd_fonts_release
    assets = {"Meslo.tar.xz": ("https://example.com/Meslo.tar.xz", "")}
    monkeypatch.setattr(
        install.Installer, "_nerd_font_assets", staticmethod(lambda: ("v0.0.0", assets))
    )

    with pytest.raises(install.InstallerError, match="no sha256 digest for Meslo.tar.xz"):
        make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()
    assert fetched == []


def test_install_fonts_rejects_release_without_archive(tmp_path, home, nerd_fonts_release):
    with pytest.raises(install.InstallerError, match="nerd-fonts release has no Meslo.tar.xz"):
        make_installer(tmp_path, home, system="Linux", nerd_fonts=["Meslo"]).install_fonts()


@pytest.mark.parametrize(
    "body",
    [b"<html>", b"{}", b'{"tag_name": "v1", "assets": [{"name": "Meslo.tar.xz"}]}'],
    ids=["not-json", "no-tag", "no-url"],
)
def test_nerd_font_assets_rejects_unexpected_response(monkeypatch, body):
    monkeypatch.setattr(install, "fetch", lambda url: body)

    with pytest.raises(install.InstallerError, match="unexpected nerd-fonts release response"):
        install.Installer._nerd_font_assets()


def os_release_error():
    raise FileNotFoundError("/etc/os-release")


@pytest.mark.parametrize(
    ("system", "os_release", "error"),
    [
        ("Darwin", None, None),
        ("Linux", lambda: {"ID": "ubuntu", "VERSION_ID": "24.04"}, None),
        ("Linux", lambda: {"ID": "ubuntu", "VERSION_ID": "26.04"}, None),
        ("Linux", lambda: {"ID": "fedora"}, "does not support fedora"),
        ("Linux", os_release_error, "cannot determine Linux distribution"),
        ("Windows", None, None),
        ("Plan9", None, "does not support Plan9"),
    ],
)
def test_check_supported(monkeypatch, system, os_release, error):
    monkeypatch.setattr(install.platform, "system", lambda: system)
    monkeypatch.setattr(install.platform, "freedesktop_os_release", os_release)
    if error is None:
        assert install.check_supported() == system
    else:
        with pytest.raises(install.NotSupportError, match=error):
            install.check_supported()


@pytest.mark.parametrize("upgrade", [False, True], ids=["install", "upgrade"])
@pytest.mark.parametrize("system", ["Darwin", "Linux", "Windows"])
def test_dry_run_changes_nothing(tmp_path, home, system, upgrade):
    (home / ".tigrc").write_text("mine")
    installer = make_installer(
        tmp_path,
        home,
        dry_run=True,
        upgrade=upgrade,
        system=system,
        dotfiles=[
            {"name": "tigrc", "src": "assets/tig/tigrc", "dst": ".tigrc"},
            {"name": "tmux", "src": "assets/tmux/tmux.conf", "dst": ".config/tmux/tmux.conf"},
            {**GITCONFIG_STUB, "dst": "PowerShell/profile.ps1", "base": "documents"},
        ],
        git_repos=[{"name": "repo", "src": "https://example.com/repo.git", "dst": "src/repo"}],
        go_tools=["example.com/tool@latest"],
        nerd_fonts=["Meslo"],
    )
    before = snapshot(home)

    installer.link_dotfiles()
    installer.ensure_gitconfig_local()
    installer.install_fonts()
    installer.clone_git_repos()
    installer.install_go_tools()

    # snapshot() includes directories, so a stray mkdir fails here too
    assert snapshot(home) == before
