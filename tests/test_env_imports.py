"""Check the installed package, runtime dependencies and console script."""

import subprocess
import sysconfig
from importlib import import_module
from importlib.metadata import version
from shutil import which

import pytest


@pytest.mark.parametrize(
    "name", ["powerpilot", "numpy", "scipy", "control", "plotly", "litellm", "pydantic"]
)
def test_env_import(name, monkeypatch):
    # Imports must work without a model account or a cost-map download.
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "true")
    monkeypatch.setenv("LITELLM_OFFLINE_MODE", "true")
    monkeypatch.setenv("MPLBACKEND", "Agg")
    module = import_module(name)
    assert module.__name__ == name
    print(f"{name} {version(name)}")


def test_installed_cli():
    executable = which("powerpilot", path=sysconfig.get_path("scripts"))
    assert executable, "Install PowerPilot in the active environment first"
    result = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, check=True, timeout=30
    )
    assert result.stdout.strip() == f"powerpilot {version('powerpilot')}"
