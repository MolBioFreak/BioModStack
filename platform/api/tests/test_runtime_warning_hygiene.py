from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
import subprocess
import sys
import warnings

from pydantic.warnings import PydanticDeprecatedSince20

API_ROOT = Path(__file__).resolve().parents[1]


PYDANTIC_SCHEMA_MODULES = [
    "schemas",
    "routers.designs",
    "routers.molbio_ops",
    "routers.nucleotide_sequences",
    "routers.user_sequences",
    "routers.user_templates",
]


def test_schema_modules_do_not_emit_pydantic_v2_config_deprecations() -> None:
    # Run in a fresh interpreter so prior tests' sys.modules cache cannot mask import warnings.
    code = (
        "import importlib, warnings; "
        "from pydantic.warnings import PydanticDeprecatedSince20; "
        "warnings.simplefilter('error', PydanticDeprecatedSince20); "
        f"mods = {json.dumps(PYDANTIC_SCHEMA_MODULES)}; "
        "[importlib.import_module(m) for m in mods]"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(API_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_missing_nvidia_smi_is_optional_gpu_metadata_info(monkeypatch, caplog) -> None:
    from services import gpu_metadata

    def missing_nvidia_smi(*args, **kwargs):  # noqa: ANN002, ANN003
        raise FileNotFoundError("nvidia-smi")

    monkeypatch.setattr(gpu_metadata.subprocess, "run", missing_nvidia_smi)

    with caplog.at_level(logging.WARNING, logger=gpu_metadata.__name__):
        discovered = gpu_metadata.discover_gpus()

    assert discovered == {}
    assert "nvidia-smi not found" not in caplog.text
    assert "No GPUs discovered" not in caplog.text
