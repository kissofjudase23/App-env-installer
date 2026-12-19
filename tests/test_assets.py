import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parent.parent / "assets"


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)


# These files are live config through ~/.assets; a syntax error breaks git/tmux/the prompt
def test_gitconfig_parses():
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    result = run(["git", "config", "--file", str(ASSETS / "git/gitconfig"), "--list"])
    assert result.returncode == 0, result.stderr


def test_starship_toml_parses():
    with open(ASSETS / "starship/starship.toml", "rb") as fd:
        assert tomllib.load(fd)


def test_tmux_conf_parses():
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("tmux is not installed")
    # A private server socket; -n parses the file without applying it
    socket = f"assets-test-{os.getpid()}"
    conf = str(ASSETS / "tmux/tmux.conf")
    try:
        result = run(
            [tmux, "-L", socket, "-f", os.devnull, "start-server", ";", "source-file", "-n", conf]
        )
    finally:
        run([tmux, "-L", socket, "kill-server"])
    assert (result.returncode, result.stderr) == (0, ""), result.stderr


# vim-plug stand-in: the real one is downloaded on the first launch, which tests must not do
PLUG_STUB = """\
function! plug#begin(...) abort
endfunction
function! plug#end() abort
endfunction
command! -nargs=+ -bar Plug :
"""


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows nvim is checked by install-windows.yml"
)
@pytest.mark.parametrize("editor", ["vim", "nvim"])
def test_vimrc_loads_without_errors(tmp_path, editor):
    exe = shutil.which(editor)
    if exe is None:
        pytest.skip(f"{editor} is not installed")
    home = tmp_path / "home"
    data = tmp_path / "data"
    # Where the vimrc looks for plug.vim: ~/.vim/autoload (vim), stdpath('data') (nvim)
    for autoload in (home / ".vim/autoload", data / "nvim/site/autoload"):
        autoload.mkdir(parents=True)
        (autoload / "plug.vim").write_text(PLUG_STUB)
    # A curl that fails, so a stub in the wrong place shows up as an error, not a download
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "curl").chmod(0o755)
    env = {
        "HOME": str(home),
        "PATH": os.pathsep.join([str(bin_dir), os.environ["PATH"]]),
        "TERM": "dumb",
        **{f"XDG_{d}_HOME": str(tmp_path / d.lower()) for d in ("CONFIG", "STATE", "CACHE")},
        "XDG_DATA_HOME": str(data),
    }
    vimrc = str(ASSETS / "editor/vimrc.vim")
    # vim -es exits 1 on an error; nvim prints errors to stderr and still exits 0
    if editor == "vim":
        cmd = [exe, "-N", "-u", vimrc, "-i", "NONE", "-es", "-c", "qa!"]
    else:
        cmd = [exe, "--headless", "-u", vimrc, "-i", "NONE", "+qa"]
    result = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "", ""), result.stderr
