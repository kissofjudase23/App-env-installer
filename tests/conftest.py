from pathlib import PurePosixPath

import pytest
from xdist.scheduler import LoadGroupScheduling


class PwshGroupScheduling(LoadGroupScheduling):
    # pytest 9.2 made Item.nodeid read-only, so pytest-xdist can no longer apply xdist_group marks
    def _split_scope(self, nodeid: str) -> str:
        if PurePosixPath(nodeid.split("::", 1)[0]).name == "test_powershell.py":
            return "pwsh"
        return super()._split_scope(nodeid)


# One worker for the pwsh tests: parallel pwsh crashes on macOS; install.ps1 uses fixed temp names
@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config, log):
    if config.getvalue("dist") == "loadgroup":
        return PwshGroupScheduling(config, log)
    return None
