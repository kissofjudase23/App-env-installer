import json
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "packages/catalog.txt"
CLOUD_GROUP = "Cloud CLIs"


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def catalog() -> list[tuple[str, str, str, list[str]]]:
    """(group, name, description, sources) of every item."""
    items, group = [], ""
    for line in CATALOG.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            group = line.strip("[]")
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
    binaries = re.findall(r'install_github_binary \S+ ".+" (\w+)$', read("install.sh"), re.M)
    return [f"direct:{name}" for name in [*binaries, "nvim", "go", "uv"]]


def install_ps1_ids() -> list[str]:
    modules = re.search(r"foreach \(`\$m in ([^)]+)\)", read("install.ps1"))[1]
    return [f"pwsh:{name}" for name in re.findall(r"'(\w+)'", modules)]


def config_ids() -> list[str]:
    config = yaml.safe_load(read("config.yaml"))
    return [
        *(f"go:{tool.split('@')[0]}" for tool in config["go_tools"]),
        *(f"font:{name}" for name in config["nerd_fonts"]),
        *(f"repo:{repo['dst']}" for repo in config["git_repos"]),
        "dotfiles:all",
    ]


@pytest.mark.parametrize("cloud", [False, True], ids=["default", "cloud"])
def test_catalog_describes_exactly_what_gets_installed(cloud):
    if cloud:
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
            *install_ps1_ids(),
            *config_ids(),
        ]
    described = [
        source
        for group, _, _, sources in catalog()
        if (group == CLOUD_GROUP) is cloud
        for source in sources
    ]
    # Counters, so an entry that is listed twice fails too
    assert Counter(described) == Counter(installed)


def test_catalog_fits_an_80_column_terminal():
    for _, name, description, _ in catalog():
        assert name and description, name
        # install.sh and install.ps1 pad names to 16 columns after an indent of 8
        assert len(name) <= 16, name
        assert len(description) <= 53, description


def test_catalog_is_ascii():
    # Windows PowerShell 5.1 reads a file without a BOM as ANSI
    assert CATALOG.read_bytes().isascii()
