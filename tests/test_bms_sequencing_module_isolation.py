"""Verification of the optional bms-sequencing module boundary (R19, R22, D3)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "platform" / "api"


def _isolated_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    home = tmp_path / "home"
    xdg_config = tmp_path / "xdg-config"
    xdg_data = tmp_path / "xdg-data"
    data_dir = tmp_path / "bms-data"
    for d in (home, xdg_config, xdg_data, data_dir):
        d.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(xdg_config),
        "XDG_DATA_HOME": str(xdg_data),
        "BMS_DATA": str(data_dir),
        "BMS_DATA_DIR": str(data_dir),
        "BMS_CONTAINER_DIR": str(data_dir / "apptainer"),
        "BMS_WEIGHTS": str(data_dir / "weights"),
        "PYTHONPATH": f"{REPO_ROOT}:{API_ROOT}:{REPO_ROOT / 'scripts'}",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    env.update(extra)
    return env


def test_cold_boot_core_only_zero_sequencing_imports_routes_db_or_workers(tmp_path: Path) -> None:
    """Cold boot with BMS_FEATURE_NGS_ONT=0 must not import or open sequencing components."""
    probe = """
import asyncio
import json
import os
import sqlite3
import sys
from pathlib import Path

import database
from migrations import runner as migration_runner

# Prepare a fresh core-only SQLite database with the migration ledger populated
# (intentionally omitting ONT-only SQLite triggers from migrations 33/34/38/39/40
# so startup proves sequencing attestations are truly skipped when ngs_ont=0).
db_file = Path(os.environ['BMS_DATA']) / 'biomodstack.db'
async def _bootstrap_core_schema():
    async with database.engine.begin() as conn:
        await conn.run_sync(database.Base.metadata.create_all)

asyncio.run(_bootstrap_core_schema())
with sqlite3.connect(str(db_file)) as conn:
    migration_runner._ensure_migrations_table(conn)
    for mig in migration_runner.MIGRATIONS:
        conn.execute(
            'INSERT OR REPLACE INTO schema_migrations (version, name, applied_at, content_sha256) VALUES (?, ?, ?, ?)',
            (mig.version, mig.name, '2026-01-01T00:00:00Z', migration_runner._migration_content_sha256(mig)),
        )
    conn.commit()

# Spy on sequencing-only SQLite startup attestations to prove they are skipped.
seq_attest_calls = []
for attr in (
    '_attest_sqlite_migration_33',
    '_attest_sqlite_migration_34',
    '_attest_sqlite_migration_38',
    '_attest_sqlite_migration_39',
    '_attest_sqlite_migration_40',
):
    orig = getattr(database, attr, None)
    if orig is not None:
        def _make_spy(name, fn):
            def _spy(*args, **kwargs):
                seq_attest_calls.append(name)
                return fn(*args, **kwargs)
            return _spy
        setattr(database, attr, _make_spy(attr, orig))

import main
from fastapi.testclient import TestClient

forbidden_modules = [
    'routers.molbio_ngs_experiments',
    'routers.ngs_alignment_sessions',
    'routers.ngs_molbio_n5',
    'routers.ont_devices',
    'routers.ont_runs',
    'routers.ont_signal_workbench',
    'routers.sequence_qc',
    'services.ont_raw_signal_worker',
    'services.ont_signal_worker',
]
loaded_before = [m for m in forbidden_modules if m in sys.modules]

with TestClient(main.app) as client:
    health = client.get('/api/health')
    features = client.get('/api/system/features')
    projects = client.get('/api/projects')
    tools = client.get('/api/tools')
    ont_missing = client.get('/api/ont/runs')
    ngs_missing = client.get('/api/ngs/jobs')

loaded_after = [m for m in forbidden_modules if m in sys.modules]
ngs_db_mod = sys.modules.get('molbio_ngs_database')
ngs_engine_created = bool(
    ngs_db_mod is not None and (
        getattr(ngs_db_mod, '_molbio_ngs_engine', None) is not None
        or getattr(ngs_db_mod, '_molbio_ngs_session_factory', None) is not None
    )
)
route_paths = sorted(main.app.openapi().get('paths', {}).keys())
seq_routes = [
    p for p in route_paths
    if p.startswith(('/api/ont', '/api/ngs', '/api/sequence-qc', '/api/molbio-ngs'))
    or (p.startswith('/api/molbio') and ('/ngs-' in p or '/from-ngs-' in p))
]
data_dir = Path(os.environ['BMS_DATA'])
ngs_db_files = [str(p) for p in data_dir.rglob('*molbio_ngs*')]

print(json.dumps({
    'loaded_before': loaded_before,
    'loaded_after': loaded_after,
    'seq_attest_calls': seq_attest_calls,
    'health_status': health.status_code,
    'health_body': health.json(),
    'features_status': features.status_code,
    'features_ngs_ont': features.json().get('features', {}).get('ngs_ont'),
    'projects_status': projects.status_code,
    'tools_status': tools.status_code,
    'ont_missing_status': ont_missing.status_code,
    'ngs_missing_status': ngs_missing.status_code,
    'seq_routes': seq_routes,
    'has_projects_route': any(p.startswith('/api/projects') for p in route_paths),
    'has_sequences_route': any(p.startswith('/api/sequences') for p in route_paths),
    'has_molbio_route': any(p.startswith('/api/molbio') for p in route_paths),
    'ngs_db_files': ngs_db_files,
    'ngs_engine_created': ngs_engine_created,
}))
"""
    env = _isolated_env(
        tmp_path,
        BMS_FEATURE_NGS_ONT="0",
        BMS_ONT_MINKNOW_ENABLED="0",
        DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path / 'bms-data' / 'biomodstack.db'}",
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, f"Cold boot failed:\nSTDOUT:\n{done.stdout}\nSTDERR:\n{done.stderr}"
    # Last JSON line is our probe payload
    payload = json.loads(done.stdout.strip().splitlines()[-1])
    assert payload["loaded_before"] == []
    assert payload["loaded_after"] == []
    assert payload["ngs_engine_created"] is False
    assert payload["seq_attest_calls"] == []
    assert payload["ngs_db_files"] == []
    assert payload["seq_routes"] == []
    assert payload["health_status"] == 200
    assert payload["health_body"]["molbio_ngs"]["status"] == "disabled"
    assert payload["health_body"]["molbio_ngs"]["enabled"] is False
    assert payload["features_status"] == 200
    assert payload["features_ngs_ont"] is False
    assert payload["projects_status"] == 200
    assert payload["tools_status"] == 200
    assert payload["ont_missing_status"] == 404
    assert payload["ngs_missing_status"] == 404
    assert payload["has_projects_route"] is True
    assert payload["has_sequences_route"] is True
    assert payload["has_molbio_route"] is True


def test_unified_feature_and_tools_module_toggle_and_legacy_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """install_profile features.ngs_ont, BMS_FEATURE_NGS_ONT, and tools select ont stay unified."""
    import biomodstack_runtime_profile as profiles
    import biomodstack_tools as tools

    for var in (
        "BMS_FEATURE_NGS_ONT", "BMS_FEATURE_SEQUENCING",
        "BMS_INSTALL_PROFILE", "BMS_CONFIG_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("BMS_DATA", str(tmp_path / "data"))

    where = tools.locations(REPO_ROOT)
    # Selecting via alias canonicalizes to 'ont' and mirrors features.ngs_ont=True
    tools.select_modules(where, ["bms-sequencing"])
    assert tools.selected_modules(where) == ["ont"]
    assert (where["state_dir"] / "selection.json").is_file()
    assert (where["manifest_dir"] / "selection.json").is_file()
    assert profiles.install_feature_enabled("ngs_ont") is True
    assert profiles.install_feature_enabled("sequencing") is True
    assert profiles.install_feature_enabled("ont") is True

    # Deselecting mirrors features.ngs_ont=False
    tools.select_modules(where, [])
    assert tools.selected_modules(where) == []
    assert profiles.install_feature_enabled("ngs_ont") is False

    # Explicit env override wins across both modules
    monkeypatch.setenv("BMS_FEATURE_NGS_ONT", "1")
    assert profiles.install_feature_enabled("ngs_ont") is True
    assert tools.selected_modules(where) == ["ont"]

    monkeypatch.delenv("BMS_FEATURE_NGS_ONT", raising=False)
    monkeypatch.setenv("BMS_FEATURE_SEQUENCING", "0")
    tools.select_modules(where, ["ont"])
    assert profiles.install_feature_enabled("ngs_ont") is False
    assert tools.selected_modules(where) == []

    # Backward-compatible legacy tools-v1/selection.json fallback when install_profile.json is absent
    monkeypatch.delenv("BMS_FEATURE_SEQUENCING", raising=False)
    profiles.get_install_profile_path().unlink(missing_ok=True)
    (where["manifest_dir"] / "selection.json").unlink(missing_ok=True)
    (where["state_dir"] / "selection.json").write_text(json.dumps({"modules": []}), encoding="utf-8")
    assert profiles.install_feature_enabled("ngs_ont") is False
    (where["state_dir"] / "selection.json").write_text(json.dumps({"modules": ["ont"]}), encoding="utf-8")
    assert profiles.install_feature_enabled("ngs_ont") is True


def test_core_compose_and_api_dockerfile_decoupled_from_sequencing_host_stack() -> None:
    """Core runtime compose & API Dockerfile stay clean of MinKNOW/Mk1D/pLannotate coupling."""
    core_raw = (REPO_ROOT / "compose.core-runtime.yml").read_text(encoding="utf-8")
    core_doc = yaml.safe_load(core_raw)
    assert "bms-host-agent" not in core_doc["services"]
    for forbidden in ("/var/lib/minknow", "/run/biomodstack", "BMS_MK1D_RECONNECT_", "BMS_MK1D_RECOVERY_GID"):
        assert forbidden not in core_raw, f"Found host-specific sequencing coupling in compose.core-runtime.yml: {forbidden}"
    api_env = core_doc["services"]["bms-api"]["environment"]
    assert api_env["BMS_ONT_MINKNOW_ENABLED"] == "${BMS_ONT_MINKNOW_ENABLED:-0}"

    ont_doc = yaml.safe_load((REPO_ROOT / "compose.ont-instrument.yml").read_text(encoding="utf-8"))
    assert "bms-ont-minknow" in ont_doc["services"]
    assert "bms-ont-host-agent-native" in ont_doc["services"]
    devices = ont_doc["services"]["bms-ont-minknow"]["deploy"]["resources"]["reservations"]["devices"]
    assert devices[0]["driver"] == "cdi"
    assert "gpu" in devices[0]["capabilities"]

    api_df = (REPO_ROOT / "docker" / "api.Dockerfile").read_text(encoding="utf-8")
    api_df_code = "\n".join(line for line in api_df.splitlines() if not line.lstrip().startswith("#")).lower()
    assert "micromamba" not in api_df_code
    assert "plannotate" not in api_df_code

    plannotate_df = (REPO_ROOT / "docker" / "bms-plannotate.Dockerfile").read_text(encoding="utf-8")
    assert "plannotate-conda-linux-64.lock" in plannotate_df
    assert "/weights/plannotate" in plannotate_df


def test_frontend_sequencing_decoupling_contract() -> None:
    """Frontend lazy-loads sequencing hub and gates MolBio sequencing workups on features.ngs_ont."""
    app_tsx = (REPO_ROOT / "platform/frontend/src/App.tsx").read_text(encoding="utf-8")
    assert "import { NgsMolBioProjectHub }" not in app_tsx
    assert "lazy(" in app_tsx and "NgsMolBioProjectHub" in app_tsx

    layout_tsx = (REPO_ROOT / "platform/frontend/src/components/layout/Layout.tsx").read_text(encoding="utf-8")
    assert "bmsFeatureState.features.ngs_ont" in layout_tsx

    molbio_ws = (REPO_ROOT / "platform/frontend/src/components/MolBioToolkit/workspace/MolBioWorkspace.tsx").read_text(encoding="utf-8")
    assert "useResolvedBmsFeatures" in molbio_ws
    assert "sequencingEnabled ? tabs.selectedSequenceId : null" in molbio_ws
