import contextlib
import hashlib
import http.client
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from enum import StrEnum, unique
from pathlib import Path
from typing import NoReturn

import click
import yaml

ROOT = Path(__file__).resolve().parent

GITHUB_API = "https://api.github.com/"
NERD_FONTS_RELEASE_API = f"{GITHUB_API}repos/ryanoasis/nerd-fonts/releases/latest"
# Like CURL_OPTS in install.sh: retry timeouts, network errors and these statuses
RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
FETCH_ATTEMPTS = 3

WINDOWS_FONTS_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"
# Known folder API follows OneDrive/GPO redirection, unlike ~/Documents
FOLDERID_DOCUMENTS = uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7")
# Return the path even if the folder is missing or on an offline share: most actions never use it
KF_FLAG_DONT_VERIFY = 0x4000
# winerror when creating a symlink without Developer Mode or admin rights
ERROR_PRIVILEGE_NOT_HELD = 1314

# Records the nerd-fonts release tag a font dir came from, once the font is completely set up
FONT_RELEASE_FILE = ".release"

# A go_tools version that names one exact release; any other query (latest, a branch) needs go list
GO_SEMVER = re.compile(r"v\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?(\+incompatible)?")

GITCONFIG_LOCAL_TEMPLATE = """\
# Machine-specific git settings (not tracked). Uncomment and set your identity.
# [user]
#     name = Your Name
#     email = you@example.com
"""


class InstallerError(Exception):
    pass


class NotSupportError(InstallerError):
    pass


@unique
class SupportedSystems(StrEnum):
    DARWIN = "Darwin"
    LINUX = "Linux"
    WINDOWS = "Windows"


# config.yaml `os` values are the lowercase platform.system() names
OS_NAMES = frozenset(s.lower() for s in SupportedSystems)
# config.yaml `base` values: the directory a dst is relative to
BASES = ("home", "documents", "local_app_data")
# Keys a dotfiles / git_repos entry may have; anything else is most likely a typo
ENTRY_KEYS = frozenset({"name", "src", "dst", "os", "base", "stub", "depth"})


# /etc/os-release ID values
@unique
class LinuxDistributions(StrEnum):
    UBUNTU = "ubuntu"


def _stub_header(src: Path) -> str:
    return f"# Managed by App-env-installer; edit {src.as_posix()} instead\n"


def _ps_quote(value: str) -> str:
    # PowerShell takes typographic single quotes for ' too, and a Windows path may have them
    return "'" + re.sub("(['\u2018-\u201b])", r"\1\1", value) + "'"


# Vimscript comments start with "
def _vim_stub(src: Path) -> str:
    path = "'" + src.as_posix().replace("'", "''") + "'"
    return (
        f'" Managed by App-env-installer; edit {src.as_posix()} instead\n'
        f"execute 'source ' . fnameescape({path})\n"
    )


# Windows dotfiles are small files that include the repo file, so no symlink privilege is needed
STUBS = {
    "gitconfig": lambda src: f'{_stub_header(src)}[include]\n    path = "{src.as_posix()}"\n',
    "powershell": lambda src: f"{_stub_header(src)}. {_ps_quote(str(src))}\n",
    "vim": _vim_stub,
}


def go_tool_binary(pkg: str, system: str) -> str:
    parts = pkg.split("@", 1)[0].split("/")
    # go install drops a major version suffix: github.com/mikefarah/yq/v4 installs yq
    name = parts[-2] if len(parts) > 1 and re.fullmatch(r"v\d+", parts[-1]) else parts[-1]
    return f"{name}.exe" if system == SupportedSystems.WINDOWS else name


def run_captured(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    # go prints UTF-8; the default on Windows is the ANSI code page, which breaks non-ASCII paths
    return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", **kwargs)


def go_bin_dir(go: str | None, home: Path) -> Path:
    # go env also sees `go env -w` settings, which never reach the environment
    if go is not None:
        result = run_captured([go, "env", "GOBIN", "GOPATH"], check=True)
        gobin, gopath = ([*result.stdout.splitlines(), "", ""])[:2]
    else:
        gobin, gopath = os.environ.get("GOBIN", ""), os.environ.get("GOPATH", "")
    if gobin:
        return Path(gobin)
    return Path(gopath.split(os.pathsep)[0] or home / "go") / "bin"


def go_version_tuple(version: str) -> tuple[int, int, int] | None:
    match = re.match(r"go(\d+)\.(\d+)(?:\.(\d+))?", version)
    if match is None:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def go_build_info(go: str, binary: Path) -> tuple[str, str, str] | None:
    """(Go version, main module path, module version) that built binary, from `go version -m`."""
    result = run_captured([go, "version", "-m", str(binary)])
    lines = result.stdout.splitlines()
    if result.returncode != 0 or not lines:
        return None
    # first line: "<binary>: go1.27.4"; then "\tmod\t<module path>\t<version>\t<sum>"
    built_with = lines[0].rsplit(": ", 1)[-1]
    for line in lines[1:]:
        fields = line.split()
        if len(fields) >= 3 and fields[0] == "mod":
            return built_with, fields[1], fields[2]
    return None


def resolve_go_modules(go: str, queries: list[str]) -> dict[str, str]:
    """Map each module@query (e.g. @latest) to the version it resolves to, in one go list call."""
    if not queries:
        return {}
    # outside any module or workspace, so nothing around the cwd changes the answer
    with tempfile.TemporaryDirectory() as cwd:
        result = run_captured(
            [go, "list", "-m", "-f", "{{.Path}} {{.Version}}", *queries],
            cwd=cwd,
            env={**os.environ, "GOWORK": "off"},
        )
    lines = [line.split() for line in result.stdout.splitlines()]
    if result.returncode != 0 or len(lines) != len(queries) or any(len(f) != 2 for f in lines):
        raise InstallerError(result.stderr.strip() or f"unexpected go list output: {result.stdout}")
    return {query: version for query, (_, version) in zip(queries, lines, strict=True)}


def run(cmd: list[str], *, dry_run: bool) -> None:
    click.echo(f"$ {' '.join(cmd)}")
    if not dry_run:
        subprocess.run(cmd, check=True)


def run_parallel(cmds: list[list[str]], *, dry_run: bool) -> None:
    """Run cmds side by side (one per CPU); each one's output is printed only if it fails."""
    for cmd in cmds:
        click.echo(f"$ {' '.join(cmd)}")
    if dry_run or not cmds:
        return

    def timed(cmd: list[str]) -> tuple[subprocess.CompletedProcess[str], float]:
        start = time.monotonic()
        result = run_captured(cmd)
        return result, time.monotonic() - start

    failed = []
    with ThreadPoolExecutor(max_workers=min(len(cmds), os.cpu_count() or 1)) as pool:
        futures = {pool.submit(timed, cmd): cmd for cmd in cmds}
        for future in as_completed(futures):
            label = futures[future][-1]
            result, seconds = future.result()
            if result.returncode == 0:
                click.echo(f"done {label} ({seconds:.0f}s)")
                continue
            # kept together, so the output of commands running side by side never interleaves
            click.echo(f"{result.stdout}{result.stderr}".rstrip(), err=True)
            click.echo(f"failed {label} (exit code {result.returncode})", err=True)
            failed.append(label)
    if failed:
        raise InstallerError(f"{len(failed)} of {len(cmds)} commands failed: {', '.join(failed)}")


def github_token() -> str:
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if token := os.environ.get(name, "").strip():
            # http.client's error for a header it cannot send would print the token
            if not re.fullmatch(r"[!-~]+", token):
                raise InstallerError(f"{name} contains characters that no GitHub token has")
            return token
    return ""


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url)
    # A token lifts GitHub's anonymous rate limit; unredirected so downloads never receive it
    if url.startswith(GITHUB_API) and (token := github_token()):
        req.add_unredirected_header("Authorization", f"Bearer {token}")

    def read() -> bytes:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    for attempt in range(1, FETCH_ATTEMPTS):
        try:
            return read()
        except (OSError, http.client.HTTPException) as e:
            # HTTPError is an OSError too; a 403 (rate limit) or 404 does not go away
            if isinstance(e, urllib.error.HTTPError) and e.code not in RETRY_STATUSES:
                raise
            click.echo(f"retry {url}: {e}", err=True)
            time.sleep(attempt)
    return read()


def font_asset(assets: dict[str, tuple[str, str]], name: str) -> tuple[str, str]:
    """Download URL and sha256 digest of the nerd-fonts release archive for font name."""
    archive = f"{name}.tar.xz"
    if archive not in assets:
        raise InstallerError(f"nerd-fonts release has no {archive}")
    url, digest = assets[archive]
    if not digest.startswith("sha256:"):
        raise InstallerError(f"nerd-fonts release has no sha256 digest for {archive}")
    return url, digest


def extract_fonts(archive: bytes, dst: Path) -> None:
    # Extract into a sibling temp dir first so a failed run never looks installed
    tmp, old = (dst.with_name(f".{dst.name}.{suffix}") for suffix in ("tmp", "old"))
    for leftover in (tmp, old):
        shutil.rmtree(leftover, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:xz") as tar:
            members = [m for m in tar.getmembers() if m.isfile() and m.name.endswith(".ttf")]
            if not members:
                raise InstallerError(f"no .ttf files in the nerd-fonts archive of {dst.name}")
            tar.extractall(tmp, members=members, filter="data")
        # Windows refuses to move a font that is in use; deleting would first remove the others
        if dst.exists():
            dst.rename(old)
        try:
            tmp.rename(dst)
        except OSError:
            if old.exists():
                old.rename(dst)
            raise
    except tarfile.TarError as e:
        raise InstallerError(f"cannot extract fonts to {dst}: {e}") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)


def font_release(dst: Path) -> str:
    """The nerd-fonts tag installed in dst; empty if the font is missing or only partly set up."""
    release_file = dst / FONT_RELEASE_FILE
    if not release_file.is_file() or not any(dst.glob("*.ttf")):
        return ""
    return release_file.read_text("utf-8").strip()


def is_wsl() -> bool:
    return "microsoft" in platform.uname().release.lower()


def windows_documents() -> Path:
    import ctypes

    guid = (ctypes.c_byte * 16).from_buffer_copy(FOLDERID_DOCUMENTS.bytes_le)
    path = ctypes.c_void_p()
    shell32 = ctypes.windll.shell32
    hresult = shell32.SHGetKnownFolderPath(
        ctypes.byref(guid), KF_FLAG_DONT_VERIFY, None, ctypes.byref(path)
    )
    try:
        if hresult != 0:
            raise InstallerError(f"cannot resolve the Documents folder (HRESULT {hresult:#x})")
        return Path(ctypes.wstring_at(path.value))
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


def register_windows_font(ttf: Path) -> None:
    import winreg

    access = winreg.KEY_SET_VALUE
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_FONTS_KEY, 0, access) as key:
        winreg.SetValueEx(key, f"{ttf.stem} (TrueType)", 0, winreg.REG_SZ, str(ttf))


def unregister_windows_font(ttf: Path) -> None:
    import winreg

    access = winreg.KEY_SET_VALUE
    with (
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_FONTS_KEY, 0, access) as key,
        contextlib.suppress(FileNotFoundError),
    ):
        winreg.DeleteValue(key, f"{ttf.stem} (TrueType)")


def default_base_dirs(home: Path, system: str) -> dict[str, Path]:
    if system != SupportedSystems.WINDOWS:
        return {"home": home, "documents": home, "local_app_data": home / ".local/share"}
    return {
        "home": home,
        "documents": windows_documents(),
        "local_app_data": Path(os.environ["LOCALAPPDATA"]),
    }


class ConfigMgr:
    LISTS = ("dotfiles", "git_repos", "nerd_fonts", "go_tools")

    def __init__(self, config_path: Path = ROOT / "config.yaml"):
        try:
            with open(config_path, encoding="utf-8") as fd:
                self.config = yaml.safe_load(fd) or {}
        except yaml.YAMLError as e:
            raise InstallerError(f"cannot parse {config_path}: {e}") from e
        self._validate(config_path)

    def _validate(self, path: Path) -> None:
        def fail(msg: str) -> NoReturn:
            raise InstallerError(f"{path}: {msg}")

        if not isinstance(self.config, dict):
            fail("top level must be a mapping")
        if unknown := sorted(set(self.config) - set(self.LISTS)):
            fail(f"unknown keys {unknown}")
        for key in self.LISTS:
            if not isinstance(self.config.get(key) or [], list):
                fail(f"{key} must be a list")

        # (base, dst) -> os sets claiming it; entries for disjoint OSes may share a dst
        dsts: dict[tuple[str, str], list[set[str]]] = {}
        for key in ("dotfiles", "git_repos"):
            for entry in self._list(key):
                valid = isinstance(entry, dict) and all(
                    isinstance(entry.get(k), str) for k in ("src", "dst")
                )
                if not valid:
                    fail(f"{key} entry needs string src and dst: {entry}")
                if unknown := sorted(set(entry) - ENTRY_KEYS):
                    fail(f"{key} entry has unknown keys {unknown}: {entry}")
                dst = Path(entry["dst"])
                # anchor, not is_absolute(): on Windows "/tmp" has a root but no drive
                if dst.anchor or ".." in dst.parts or not dst.parts:
                    fail(f"{key} dst must be a path inside $HOME: {entry['dst']!r}")

                systems = entry.get("os", sorted(OS_NAMES))
                # lists, not sets: a nested YAML list is not hashable
                names = sorted(OS_NAMES)
                if not (isinstance(systems, list) and systems and all(s in names for s in systems)):
                    fail(f"{key} os must be a non-empty list of {names}: {entry}")
                base = entry.get("base", "home")
                if base not in BASES:
                    fail(f"{key} base must be one of {list(BASES)}: {entry}")
                if "stub" in entry and (key != "dotfiles" or entry["stub"] not in list(STUBS)):
                    fail(f"stub must be a dotfile with one of {sorted(STUBS)}: {entry}")
                depth = entry.get("depth", 1)
                # bool is an int too
                if "depth" in entry and (key != "git_repos" or type(depth) is not int or depth < 1):
                    fail(f"depth must be a git_repos entry's positive integer: {entry}")

                claimed = dsts.setdefault((base, str(dst)), [])
                if any(other & set(systems) for other in claimed):
                    fail(f"duplicate dst: {dst}")
                claimed.append(set(systems))
                if key == "dotfiles" and not (ROOT / entry["src"]).exists():
                    fail(f"dotfile src not found: {entry['src']}")

        for key in ("nerd_fonts", "go_tools"):
            if not all(isinstance(item, str) for item in self._list(key)):
                fail(f"{key} entries must be strings")
        # outside a module, go install fails without pkg@version
        for pkg in self.go_tools:
            if "@" not in pkg:
                fail(f"go_tools entry needs a version, e.g. {pkg}@latest")

    def _list(self, key: str) -> list:
        return self.config.get(key) or []

    @property
    def dotfiles(self) -> list[dict]:
        return self._list("dotfiles")

    @property
    def git_repos(self) -> list[dict]:
        return self._list("git_repos")

    @property
    def go_tools(self) -> list[str]:
        return self._list("go_tools")

    @property
    def nerd_fonts(self) -> list[str]:
        return self._list("nerd_fonts")


class Installer:
    def __init__(
        self,
        *,
        home: Path,
        system: str,
        config_mgr: ConfigMgr,
        base_dirs: dict[str, Path] | None = None,
        assume_yes: bool = False,
        dry_run: bool = False,
        upgrade: bool = False,
    ):
        self.home = home
        self.system = system
        self.base_dirs = base_dirs if base_dirs is not None else default_base_dirs(home, system)
        self.config_mgr = config_mgr
        self.assume_yes = assume_yes
        self.dry_run = dry_run
        self.upgrade = upgrade

    def _confirm(self, title: str, pairs: list[tuple]) -> bool:
        click.echo(f"\n{title}:")
        for src, dst in pairs:
            click.echo(f"  {src} -> {dst}")
        return self.assume_yes or click.confirm("Do you want to continue?", default=False)

    def _entries(self, key: str) -> list[dict]:
        system = self.system.lower()
        return [e for e in getattr(self.config_mgr, key) if system in e.get("os", OS_NAMES)]

    def _dst(self, entry: dict) -> Path:
        return self.base_dirs[entry.get("base", "home")] / entry["dst"]

    def clone_git_repos(self) -> None:
        repos = self._entries("git_repos")
        pairs = [(repo["src"], self._dst(repo)) for repo in repos]
        if not pairs:
            click.echo(f"nothing to do: no git_repos for {self.system} in config.yaml")
            return
        if not self._confirm("Prepare to clone git repos", pairs):
            return

        for repo, (src, dst) in zip(repos, pairs, strict=True):
            # a file in a submodule or worktree
            if (dst / ".git").exists():
                click.echo(f"skip {dst}: already cloned")
                continue
            if not self.dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)
            shallow = (
                ["--depth", str(repo["depth"]), "--shallow-submodules"] if "depth" in repo else []
            )
            cmd = ["git", "clone", "--recurse-submodules", *shallow, src, str(dst)]
            run(cmd, dry_run=self.dry_run)

    def link_dotfiles(self) -> None:
        entries = self._entries("dotfiles")
        pairs = [(ROOT / f["src"], self._dst(f)) for f in entries]
        if not pairs:
            click.echo(f"nothing to do: no dotfiles for {self.system} in config.yaml")
            return
        if not self._confirm("Prepare to link dotfiles", pairs):
            return

        for entry, (src, dst) in zip(entries, pairs, strict=True):
            stub = STUBS[entry["stub"]](src) if "stub" in entry else None
            if stub is None:
                linked = dst.is_symlink() and dst.resolve() == src.resolve()
            else:
                linked = (
                    not dst.is_symlink()
                    and dst.is_file()
                    and dst.read_text(encoding="utf-8", errors="replace") == stub
                )
            if linked:
                click.echo(f"skip {dst}: already linked")
                continue

            click.echo(f"{'link' if stub is None else 'stub'} {src} -> {dst}")
            backup = None
            if dst.is_symlink():
                click.echo(f"replace {dst}: it linked to {dst.readlink()}")
            elif dst.exists():
                backup = dst.with_name(f"{dst.name}.bak.{datetime.now():%Y%m%d%H%M%S}")
                click.echo(f"backup {dst} -> {backup}")
            if self.dry_run:
                continue

            dst.parent.mkdir(parents=True, exist_ok=True)
            # Created under another name first, so a failure leaves the old dotfile in place
            tmp = dst.with_name(f".{dst.name}.tmp")
            tmp.unlink(missing_ok=True)
            try:
                if stub is None:
                    tmp.symlink_to(src)
                else:
                    tmp.write_text(stub, encoding="utf-8", newline="\n")
            except OSError as e:
                if getattr(e, "winerror", None) != ERROR_PRIVILEGE_NOT_HELD:
                    raise
                raise InstallerError(
                    f"cannot symlink {dst}: give the entry a stub or an os list without windows"
                ) from e
            if dst.is_symlink():
                dst.unlink()
            elif backup is not None:
                dst.rename(backup)
            tmp.rename(dst)

    def ensure_gitconfig_local(self) -> None:
        path = self.home / ".gitconfig.local"
        # a dangling symlink too: its target may be on a volume that is not mounted
        if path.is_symlink() or path.exists():
            click.echo(f"skip {path}: already exists")
            return
        click.echo(f"create {path}: set your git user.name/user.email there")
        if not self.dry_run:
            path.write_text(GITCONFIG_LOCAL_TEMPLATE, encoding="utf-8")

    def _font_dir(self) -> Path | None:
        """Where Nerd Fonts go on this system; None, after saying why, where none are installed."""
        if self.system == SupportedSystems.LINUX:
            if is_wsl():
                click.echo("skip fonts: WSL terminals use fonts installed on the Windows side")
                return None
            return self.home / ".local/share/fonts/NerdFonts"
        if self.system == SupportedSystems.WINDOWS:
            return self.base_dirs["local_app_data"] / "Microsoft/Windows/Fonts/NerdFonts"
        click.echo("skip fonts: macOS fonts come from packages/Brewfile")
        return None

    def install_fonts(self) -> None:
        font_dir = self._font_dir()
        if font_dir is None:
            return
        names = self.config_mgr.nerd_fonts
        if not self.upgrade:
            installed = [n for n in names if font_release(font_dir / n)]
            for name in installed:
                click.echo(f"skip {font_dir / name}: already installed (--upgrade to update)")
            names = [n for n in names if n not in installed]
        if not names:
            click.echo("nothing to do: all fonts installed")
            return

        # dry run stays offline: report the archives without resolving the release
        tag, assets = ("", {}) if self.dry_run else self._nerd_font_assets()
        for name in names:
            if tag and font_release(font_dir / name) == tag:
                click.echo(f"skip {font_dir / name}: nerd-fonts {tag} already installed")
                continue
            click.echo(f"download nerd-fonts {name}.tar.xz -> {font_dir / name}")
            if not self.dry_run:
                url, digest = font_asset(assets, name)
                self._install_font(font_dir / name, tag, fetch(url), digest)

        if self.system == SupportedSystems.LINUX:
            if shutil.which("fc-cache") is None and not self.dry_run:
                click.echo("skip the font cache: fc-cache not found in PATH", err=True)
                return
            run(["fc-cache", "-f", str(font_dir)], dry_run=self.dry_run)

    def _install_font(self, dst: Path, tag: str, archive: bytes, digest: str) -> None:
        """Check archive against its sha256 digest, extract it to dst and register it on Windows."""
        if f"sha256:{hashlib.sha256(archive).hexdigest()}" != digest:
            raise InstallerError(f"sha256 mismatch for {dst.name}.tar.xz")
        previous = set(dst.glob("*.ttf"))
        extract_fonts(archive, dst)
        if self.system == SupportedSystems.WINDOWS:
            current = sorted(dst.glob("*.ttf"))
            # a release may rename or drop files; their registry values would dangle
            for ttf in sorted(previous.difference(current)):
                unregister_windows_font(ttf)
            for ttf in current:
                register_windows_font(ttf)
        # written last so the next run retries a failed registration
        (dst / FONT_RELEASE_FILE).write_text(f"{tag}\n", encoding="utf-8")

    @staticmethod
    def _nerd_font_assets() -> tuple[str, dict[str, tuple[str, str]]]:
        try:
            release = json.loads(fetch(NERD_FONTS_RELEASE_API))
            tag = release["tag_name"]
            assets = {
                a["name"]: (a["browser_download_url"], a.get("digest") or "")
                for a in release["assets"]
            }
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise InstallerError(f"unexpected nerd-fonts release response: {e!r}") from e
        click.echo(f"nerd-fonts {tag}")
        return tag, assets

    def install_go_tools(self) -> None:
        go = shutil.which("go")
        if go is None and not self.dry_run:
            click.echo("skip go tools: go not found in PATH", err=True)
            return

        gobin = go_bin_dir(go, self.home)
        tools = self.config_mgr.go_tools
        binaries = {pkg: gobin / go_tool_binary(pkg, self.system) for pkg in tools}
        installed = {pkg: binary for pkg, binary in binaries.items() if binary.exists()}
        # pkg -> (needs a rebuild, why); dry run stays offline and rebuilds every installed tool
        checked = {}
        if self.upgrade and installed and go is not None and not self.dry_run:
            checked = self._check_go_tools(go, installed)
        pairs = []
        for pkg, binary in binaries.items():
            if pkg in installed and not self.upgrade:
                click.echo(f"skip {binary}: already installed (--upgrade to update)")
                continue
            if pkg in checked:
                rebuild, why = checked[pkg]
                click.echo(f"{'update' if rebuild else 'skip'} {binary}: {why}")
                if not rebuild:
                    continue
            pairs.append((pkg, gobin))
        if not pairs:
            state = "up to date" if self.upgrade else "installed"
            click.echo(f"nothing to do: all go tools {state}")
            return
        if not self._confirm("Prepare to install go tools", pairs):
            return

        # go install takes one module per call, but go commands can safely share the caches
        # (building std first, so they do not all compile it, measured only ~10% faster)
        run_parallel([[go or "go", "install", pkg] for pkg, _ in pairs], dry_run=self.dry_run)

    @staticmethod
    def _check_go_tools(go: str, installed: dict[str, Path]) -> dict[str, tuple[bool, str]]:
        """Whether each installed tool needs a rebuild, and why: newer module or older Go build."""
        current_go = run_captured([go, "env", "GOVERSION"], check=True).stdout.strip()
        builds = {pkg: go_build_info(go, binary) for pkg, binary in installed.items()}
        # module@query for every tool whose version is not one exact release, e.g. @latest
        queries = {}
        for pkg, build in builds.items():
            version = pkg.split("@", 1)[1]
            if build is not None and not GO_SEMVER.fullmatch(version):
                queries[pkg] = f"{build[1]}@{version}"
        try:
            resolved = resolve_go_modules(go, sorted(set(queries.values())))
        except InstallerError as e:
            click.echo(f"cannot look up the latest go tool versions, updating all: {e}", err=True)
            resolved = {}

        checked = {}
        for pkg, build in builds.items():
            path, version = pkg.split("@", 1)
            if build is None:
                checked[pkg] = (True, "cannot read its build info")
                continue
            built_with, module, have = build
            want = resolved.get(queries[pkg]) if pkg in queries else version
            built, now = go_version_tuple(built_with), go_version_tuple(current_go)
            if path != module and not path.startswith(f"{module}/"):
                checked[pkg] = (True, f"built from {module}, not {path}")
            elif want is None:
                checked[pkg] = (True, f"cannot tell whether {module} {have} is the latest")
            elif have != want:
                checked[pkg] = (True, f"{module} {have} -> {want}")
            elif built is not None and now is not None and built < now:
                checked[pkg] = (True, f"built with {built_with}, rebuilding with {current_go}")
            else:
                checked[pkg] = (False, f"{module} {have} is up to date")
        return checked


def run_steps(steps: list[tuple[str, Callable[[], None]]], *, mode: str, dry_run: bool) -> None:
    note = " (dry run: nothing will be changed)" if dry_run else ""
    click.secho(f"  install.py: {mode}{note}", bold=True)
    for i, (title, _) in enumerate(steps, 1):
        click.echo(f"    {i}. {title}")

    for i, (title, action) in enumerate(steps, 1):
        click.echo()
        # click drops the colors when stdout is not a terminal
        click.secho(f"  --> [{i}/{len(steps)}] {title}", fg="cyan", bold=True)
        start = time.monotonic()
        try:
            action()
        except Exception:
            click.echo(f"error: step [{i}/{len(steps)}] {title} failed", err=True)
            raise
        if not dry_run:
            minutes, seconds = divmod(int(time.monotonic() - start), 60)
            click.echo(f"  [{i}/{len(steps)}] took {minutes}m{seconds}s")

    click.echo()
    done = "Dry run finished: nothing was changed" if dry_run else "install.py done"
    click.secho(f"  {done}", bold=True)


def check_supported() -> str:
    system = platform.system()
    click.echo(f"System is {system}")

    if system not in set(SupportedSystems):
        raise NotSupportError(f"does not support {system}")

    if system == SupportedSystems.LINUX:
        try:
            os_release = platform.freedesktop_os_release()
        except OSError as e:
            raise NotSupportError(f"cannot determine Linux distribution: {e}") from e
        distro_id = os_release.get("ID", "unknown")
        click.echo(f"Linux distribution is {distro_id}:{os_release.get('VERSION_ID', '')}")
        if distro_id not in set(LinuxDistributions):
            raise NotSupportError(f"does not support {distro_id}")

    return system


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-d",
    "--dotfiles",
    "link_dotfiles",
    is_flag=True,
    help="Link dotfiles into $HOME (default when no action is given).",
)
@click.option("-g", "--git", "clone_git_repos", is_flag=True, help="Clone git repositories.")
@click.option("-f", "--fonts", "install_fonts", is_flag=True, help="Install fonts (not macOS).")
@click.option("-t", "--go-tools", "install_go_tools", is_flag=True, help="Install Go tools.")
@click.option("-a", "--all", "install_all", is_flag=True, help="Run all actions.")
@click.option("-y", "--yes", "assume_yes", is_flag=True, help="Skip confirmation prompts.")
@click.option(
    "--upgrade", is_flag=True, help="Also update installed Go tools and fonts that are outdated."
)
@click.option("--dry-run", is_flag=True, help="Print actions without changing anything.")
def cli(
    link_dotfiles: bool,
    clone_git_repos: bool,
    install_fonts: bool,
    install_go_tools: bool,
    install_all: bool,
    assume_yes: bool,
    upgrade: bool,
    dry_run: bool,
) -> None:
    if not (link_dotfiles or clone_git_repos or install_fonts or install_go_tools or install_all):
        link_dotfiles = True
    if upgrade and not (install_fonts or install_go_tools or install_all):
        click.echo("--upgrade has no effect without -f, -t or -a", err=True)

    try:
        installer = Installer(
            home=Path.home(),
            system=check_supported(),
            config_mgr=ConfigMgr(),
            assume_yes=assume_yes,
            dry_run=dry_run,
            upgrade=upgrade,
        )

        def dotfiles() -> None:
            installer.link_dotfiles()
            installer.ensure_gitconfig_local()

        # Every action goes in this list, so the plan printed up front matches what runs
        selected = [
            (install_all or link_dotfiles, "Link dotfiles", dotfiles),
            (install_all or install_fonts, "Install Nerd Fonts", installer.install_fonts),
            (install_all or clone_git_repos, "Clone git repos", installer.clone_git_repos),
            (install_all or install_go_tools, "Install Go tools", installer.install_go_tools),
        ]
        steps = [(title, action) for wanted, title, action in selected if wanted]
        run_steps(steps, mode="upgrade" if upgrade else "install", dry_run=dry_run)
    # HTTPException: e.g. IncompleteRead from a download cut short, which is not an OSError
    except (InstallerError, subprocess.CalledProcessError, OSError, http.client.HTTPException) as e:
        click.echo(f"error: {e}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    cli()
