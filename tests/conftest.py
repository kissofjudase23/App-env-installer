import pytest
from xdist.scheduler import LoadGroupScheduling

PWSH_TESTS = "tests/test_powershell.py::"


class PwshGroupScheduling(LoadGroupScheduling):
    # pytest 9.2 made Item.nodeid read-only, so pytest-xdist can no longer apply xdist_group marks
    def _split_scope(self, nodeid: str) -> str:
        if nodeid.startswith(PWSH_TESTS):
            return "pwsh"
        return super()._split_scope(nodeid)


# One worker runs every pwsh test: pwsh processes started at the same time crash on macOS, and
# install.ps1 tests share fixed temp file names
@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config, log):
    if config.getvalue("dist") == "loadgroup":
        return PwshGroupScheduling(config, log)
    return None
