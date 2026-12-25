import json
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "packages/catalog.txt"


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def groups() -> list[tuple[str, str, bool]]:
    """(id, title, only on request) of every group."""
    lines = [line for line in read("packages/catalog.txt").splitlines() if line.startswith("[")]
    # install.sh and install.ps1 read the same format
    headers = [re.fullmatch(r"\[([a-z]+)\] (\w[^|]*\w)( \| optional)?", line) for line in lines]
    assert all(headers), lines
    return [(header[1], header[2], bool(header[3])) for header in headers]


def catalog() -> list[tuple[str, str, str, list[str]]]:
    """(group, name, description, sources) of every item."""
    items, group = [], ""
    for line in CATALOG.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            group = line[1 : line.index("]")]
        elif line and not line.startswith("#"):
            name, description, sources = (column.strip() for column in line.split("|"))
            items.append((group, name, description, sources.split()))
    return items


def brewfile_ids(path: str) -> list[str]:
    return [f"{m[1]}:{m[2]}" for m in re.finditer(r'^(brew|cask) "([^"]+)"', read(path), re.M)]


def apt_ids(path: str) -> list[str]:
    lines = [line.split("#", 1)[0] for line in read(path).splitlines()]
    return [f"apt:{package}" for line in lines for package in line.split()]


def winget_ids(path: str) -> list[str]:
    sources = json.loads(read(path))["Sources"]
    return [f"winget:{p['PackageIdentifier']}" for s in sources for p in s["Packages"]]


def install_sh_ids() -> list[str]:
    # The GitHub binaries, plus what install.sh installs with a function of its own
    binaries = re.findall(
        r'install_github_binary \S+ ".+\$" (\w+)|^    install_release_tool (\w+)',
        read("install.sh"),
        re.M,
    )
    return [f"direct:{a or b}" for a, b in binaries] + ["direct:nvim", "direct:go", "direct:uv"]


def config_ids() -> list[str]:
    config = yaml.safe_load(read("config.yaml"))
    return [
        *(f"go:{tool.split('@')[0]}" for tool in config["go_tools"]),
        *(f"font:{name}" for name in config["nerd_fonts"]),
        *(f"repo:{repo['dst']}" for repo in config["git_repos"]),
        "dotfiles:all",
    ]


@pytest.mark.parametrize("part", ["default", "cloud", "optional"])
def test_catalog_describes_exactly_what_gets_installed(part):
    if part == "optional":
        installed = brewfile_ids("packages/Brewfile.optional")
    elif part == "cloud":
        installed = [
            *brewfile_ids("packages/Brewfile.cloud"),
            *apt_ids("packages/apt-cloud-packages.txt"),
            *winget_ids("packages/winget-cloud-packages.json"),
            "direct:aws",
        ]
    else:
        installed = [
            *brewfile_ids("packages/Brewfile"),
            *apt_ids("packages/apt-packages.txt"),
            *winget_ids("packages/winget-packages.json"),
            *install_sh_ids(),
            *config_ids(),
        ]
    # cloud is optional too, but has package lists of its own
    parts = {id: "optional" for id, _, optional in groups() if optional} | {"cloud": "cloud"}
    described = [
        source
        for group, _, _, sources in catalog()
        if parts.get(group, "default") == part
        for source in sources
        # install.ps1 has no other list of these
        if not source.startswith("pwsh:")
    ]
    # Counters, so an entry that is listed twice fails too
    assert Counter(described) == Counter(installed)


def test_catalog_groups():
    ids = [id for id, _, _ in groups()]
    assert len(set(ids)) == len(ids)
    # only installed on request
    assert [id for id, _, optional in groups() if optional] == ["cloud", "apps", "pwsh"]
    assert {group for group, *_ in catalog()} == set(ids)


# The installers call these themselves, so no choice of groups may leave them out: a package that
# gets one of them belongs in the core group
@pytest.mark.parametrize(
    "source", ["direct:uv", "brew:uv", "winget:astral-sh.uv", "apt:jq", "apt:git", "winget:Git.Git"]
)
def test_catalog_core_group_has_what_the_installers_need(source):
    assert source in {
        source for group, _, _, sources in catalog() if group == "core" for source in sources
    }


def test_install_sh_knows_the_casks_whose_apps_it_leaves_alone():
    casks = set(re.findall(r"^ +(cask:\S+)\) app=", read("install.sh"), re.M))
    assert casks == {"cask:claude", "cask:docker-desktop", "cask:iterm2"}
    assert casks <= {source for *_, sources in catalog() for source in sources}


def test_catalog_fits_an_80_column_terminal():
    for _, name, description, _ in catalog():
        assert name and description, name
        # install.sh and install.ps1 indent by 8 and pad "name version" to 24 columns
        assert len(name) <= 16, name
        assert len(description) <= 46, description


def test_catalog_is_ascii():
    # Windows PowerShell 5.1 reads a file without a BOM as ANSI
    assert CATALOG.read_bytes().isascii()
