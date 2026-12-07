"""Root tests/ safety defaults: prevent tests from mutating live workstation state."""
from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_root_test_runtime_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect scientific artifact writes and default Nextflow state into tmp_path."""
    monkeypatch.setenv("BMS_SCIENTIFIC_ARTIFACT_ROOT", str(tmp_path / "scientific_artifacts"))
    if not os.environ.get("NXF_HOME"):
        monkeypatch.setenv("NXF_HOME", str(tmp_path / ".nextflow"))
    if not os.environ.get("NXF_OFFLINE"):
        monkeypatch.setenv("NXF_OFFLINE", "true")
    if not os.environ.get("NXF_DISABLE_CHECK_LATEST"):
        monkeypatch.setenv("NXF_DISABLE_CHECK_LATEST", "true")
