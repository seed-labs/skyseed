"""Agents run with flat imports inside the container.

The package is bind-mounted at ``/opt/skyseed-ut`` and started with
``PYTHONPATH=/opt/skyseed-ut``, so ``import assignment`` must work *without* a
package around it.  A relative import inside one of these modules passes every
unit test (which imports ``skyseed.ut.x``) and then kills the agent at start-up
in the container — this test closes that gap by importing each module the way
the container does.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import skyseed.ut as ut_package

PACKAGE_DIR = Path(ut_package.__file__).resolve().parent

# Modules an agent may import flat.  Keep this list to what the container
# actually needs; build-time modules (configs/build) are host-only.
CONTAINER_MODULES = (
    "protocol",
    "transport",
    "signing",
    "logfmt",
    "geometry",
    "assignment",
    "routing",
)


@pytest.mark.parametrize("module", CONTAINER_MODULES)
def test_module_imports_flat_like_in_the_container(module):
    environment = dict(os.environ, PYTHONPATH=str(PACKAGE_DIR))
    result = subprocess.run(
        [sys.executable, "-c", "import " + module],
        env=environment, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, "{}: {}".format(module, result.stderr)


def test_agents_import_flat_too():
    """The agents live one level down; PYTHONPATH still points at the package."""
    environment = dict(os.environ, PYTHONPATH=str(PACKAGE_DIR))
    for agent in ("ut_client", "sat_agent", "gs_service"):
        result = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, {!r}); import {}".format(
                 str(PACKAGE_DIR / "agents"), agent)],
            env=environment, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, "{}: {}".format(agent, result.stderr)
