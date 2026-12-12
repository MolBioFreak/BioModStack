"""Contract & regression test suite for ONT MinKNOW host-agent and API layers (F-01..F-25, Contract C)."""
from __future__ import annotations

import ast
import asyncio
import gzip
import importlib
import importlib.util
import json
import os
import pwd
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
SCRIPTS_ROOT = REPO_ROOT / "scripts"

for _path in (API_ROOT, SCRIPTS_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bms_host_agent  # noqa: E402
import database  # noqa: E402
from database import Base, OntInstrumentRun, OntInstrumentRunEvent  # noqa: E402
from lib import ont_minknow_host as host  # noqa: E402
from lib import ont_minknow_telemetry as telemetry  # noqa: E402
from lib.ont_start_receipts import read_start_receipt  # noqa: E402
from migrations.add_ont_instrument_run_ledger import migrate as migrate_ont_ledger  # noqa: E402
from migrations.add_ont_protocol_preflight import migrate as migrate_ont_preflight  # noqa: E402
from migrations.add_ont_terminal_artifact_manifests import migrate as migrate_ont_terminal_manifests  # noqa: E402
from migrations.sqlite_sha256 import register_sqlite_sha256  # noqa: E402
from routers import ont_devices, ont_runs  # noqa: E402
from services import ont_device_control, ont_run_control  # noqa: E402


@pytest.fixture(scope="module")
def _minknow_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build one migrated SQLite template DB per module; tests copy it in <2 ms."""
    db_path = tmp_path_factory.mktemp("ont_parity_tpl") / "template.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        json_serializer=database._canonical_sqlite_json,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _init_pragmas(dbapi_connection, _record) -> None:
        register_sqlite_sha256(dbapi_connection)
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA synchronous=OFF")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    async def _build() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    asyncio.run(_build())
    migrate_ont_ledger(str(db_path))
    migrate_ont_preflight(str(db_path))
    migrate_ont_terminal_manifests(str(db_path))
    return db_path


@pytest.fixture()
def durable_ledger(_minknow_template_db: Path, monkeypatch, tmp_path: Path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg_state"))
    db_path = tmp_path / "ont-parity-ledger.db"
    shutil.copy2(_minknow_template_db, db_path)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
        json_serializer=database._canonical_sqlite_json,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _register(dbapi_connection, _record) -> None:
        register_sqlite_sha256(dbapi_connection)
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    factory = sessionmaker(engine, class_=ont_run_control.AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(ont_run_control, "async_session", factory)
    yield factory
    asyncio.run(engine.dispose())


def _build_api_client() -> TestClient:
    app = FastAPI()
    app.include_router(ont_devices.router, prefix="/api/ont")
    app.include_router(ont_runs.router, prefix="/api/ont")
    return TestClient(app)


async def _seed_run(
    *,
    run_id: str = "ont-run-parity-1",
    position_id: str = "MD-105428",
    minknow_run_id: str | None = "mnk-run-parity-1",
    state: str = "running",
    kit: str = "SQK-RBK114-24",
    output_directories: dict[str, str] | None = None,
    output_files: dict[str, list[str]] | None = None,
) -> str:
    now = ont_run_control._utc_now()
    files = output_files or {"fastq": [], "pod5": [], "bam": []}
    async with ont_run_control.async_session() as session:
        session.add(
            OntInstrumentRun(
                id=run_id,
                position_id=position_id,
                minknow_run_id=minknow_run_id,
                state=state,
                observed_at=now,
                observed_generation=1,
                sample_id="sample-A",
                experiment_group="exp-group-1",
                kit=kit,
                output_directories=output_directories or {"output": "/tmp/minknow-out"},
                output_files=files,
                handoff_ready=False,
                last_minknow_payload={"source": "seed"},
            )
        )
        await session.commit()
    return run_id


def test_f01_f02_f03_f11_f17_f19_f22_argparse_barcoding_run_until_and_rollback(monkeypatch, tmp_path: Path) -> None:
    """Regression tests for F-01, F-02, F-03, F-11, F-17, F-19, F-22, and barcode-balance read_until splicing."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg_state"))

    # F-01: bulk_file_content formats channel keys as [[1,N]], bool keys as True, maps mux_table -> multiplex
    assert host._format_bulk_file_content_entry("raw", 512) == "raw=[[1,512]]"
    assert host._format_bulk_file_content_entry("mux_table", 126) == "multiplex=[[1,126]]"
    assert host._format_bulk_file_content_entry("read_table", 512) == "reads=[[1,512]]"
    assert host._format_bulk_file_content_entry("device_metadata", 512) == "device_metadata=True"
    assert host._format_bulk_file_content_entry("raw=[[1,128],[257,384]]", 512) == "raw=[[1,128],[257,384]]"
    with pytest.raises(ValueError):
        host._format_bulk_file_content_entry("unknown_bulk_key", 512)
    with pytest.raises(ValueError):
        host._format_bulk_file_content_entry("device_metadata=[[1,512]]", 512)

    # F-02: --barcoding uses Python boolean/list literals safe for config_argparse ast.literal_eval + single --read_until
    captured_args: list[list[str]] = []
    ok_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, has_adapter=False, product_code="FLO-MIN114", channel_count=512)),
        protocol=NS(
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle")),
            start_protocol=lambda *, identifier, args, user_info, target_run_until_criteria: (
                captured_args.append(list(args)) or NS(run_id="mnk-f02-run-1")
            ),
        ),
        instance=NS(
            get_default_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            get_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            set_output_directory=lambda *, path: None,
        ),
    )
    ok_mgr = NS(flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: ok_conn)])
    code, body = host.start_protocol(
        "MD-105428",
        {
            "confirm_start": True,
            "start_request_id": "ont-run-" + "b" * 32,
            "protocol_id": "sequencing/min114",
            "run_hours": 4.0,
            "basecalling_enabled": True,
            "simplex_model": "dna_r10.4.1_e8.2_400bps_hac@v5.2.0",
            "barcoding": {
                "enabled": True,
                "kits": ["SQK-RBK114-24"],
                "trim_barcodes": True,
                "barcodes_both_ends": True,
                "ignore_unspecified_barcodes": True,
            },
            "adaptive_sampling": {
                "mode": "barcode_balance",
                "first_channel": 1,
                "last_channel": 512,
                "barcode_balance_barcodes": ["barcode01", "barcode05", "barcode12"],
                "barcode_balance_after_seconds": 600,
                "barcode_balance_min_percent": 10,
            },
            "output": {
                "split_files_by_barcode": False,
                "generate_bulk_file": True,
                "bulk_file_content": ["raw", "device_metadata"],
            },
        },
        manager_factory=lambda _c: ok_mgr,
    )
    assert code == 201 and body["minknow_run_id"] == "mnk-f02-run-1"
    args = captured_args[0]
    assert args.count("--barcoding") == 1
    bc_idx = args.index("--barcoding")
    bc_block = []
    for tok in args[bc_idx + 1:]:
        if tok.startswith("-"):
            break
        bc_block.append(tok)
    assert "trim_barcodes=True" in bc_block
    assert "require_barcodes_both_ends=True" in bc_block
    assert "ignore_unspecified_barcodes=True" in bc_block
    assert "trim_barcodes=on" not in args and "require_barcodes_both_ends=on" not in args
    for entry in bc_block:
        _key, raw_val = entry.split("=", 1)
        ast.literal_eval(raw_val)  # proves MinKNOW 6.10 config_argparse compatibility
    assert "--split_files_by_barcode=off" in args
    assert "raw=[[1,512]]" in args and "device_metadata=True" in args

    assert args.count("--read_until") == 1
    ru_idx = args.index("--read_until")
    ru_block = []
    for tok in args[ru_idx + 1:]:
        if tok.startswith("-"):
            break
        ru_block.append(tok)
    assert "filter_type=barcode_balance" in ru_block
    assert "barcode_balance_barcodes=[1,5,12]" in ru_block
    assert "barcode_balance_after_x_s=600" in ru_block
    assert "barcode_balance_min_percent=10" in ru_block

    # F-03: mutually exclusive batching rejected at service layer
    with pytest.raises(ValueError, match="mutually exclusive"):
        ont_run_control._output_choice({"pod5_reads_per_file": 1000, "pod5_bases_per_batch": 500000})

    # F-11: build_target_run_until_criteria preserves fallback_run_hours even when pause or non-runtime stop is set
    target_with_pause = telemetry.build_target_run_until_criteria(
        {"pause_criteria": {"available_pores_percent": 15.0}},
        fallback_run_hours=12.0,
    )
    assert telemetry.unpack_criteria_values(target_with_pause.stop_criteria) == {"runtime_seconds": 43200}
    assert telemetry.unpack_criteria_values(target_with_pause.pause_criteria) == {"available_pores_percent": 15.0}

    target_with_bases = telemetry.build_target_run_until_criteria(
        {"stop_criteria": {"estimated_bases": 5_000_000_000}},
        fallback_run_hours=6.0,
    )
    assert telemetry.unpack_criteria_values(target_with_bases.stop_criteria) == {
        "estimated_bases": 5_000_000_000,
        "runtime_seconds": 21600,
    }

    # F-19: write_run_until_criteria allows explicit {} to clear stop and/or pause criteria
    written: list[dict] = []
    fake_conn = NS(run_until=NS(write_target_criteria=lambda **kw: written.append(kw)))
    res = telemetry.write_run_until_criteria(fake_conn, "acq-1", {"stop_criteria": {}, "pause_criteria": {}})
    assert res["updated"] is True and res["stop_criteria"] == {} and res["pause_criteria"] == {}
    assert len(written) == 1 and telemetry.unpack_criteria_values(written[0]["stop_criteria"]) == {}
    with pytest.raises(ValueError):
        telemetry.write_run_until_criteria(fake_conn, "acq-1", {"stop_criteria": None, "pause_criteria": None})

    # F-17: failed start_protocol rolls back global instance.set_output_directory mutation
    set_dirs: list[str] = []
    current_dir = ["/var/lib/minknow/data"]

    def _set_out(*, path: str) -> None:
        set_dirs.append(path)
        current_dir[0] = path

    fail_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, has_adapter=False, product_code="FLO-MIN114", channel_count=512)),
        protocol=NS(
            get_current_protocol_run=lambda: (_ for _ in ()).throw(RuntimeError("idle")),
            start_protocol=lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")),
        ),
        instance=NS(
            get_default_output_directories=lambda: NS(output="/var/lib/minknow/data"),
            get_output_directories=lambda: NS(output=current_dir[0]),
            set_output_directory=_set_out,
        ),
    )
    fail_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: fail_conn)],
        create_directory=lambda *, name, parent_path: f"{parent_path}/{name}",
    )
    code_fail, _body_fail = host.start_protocol(
        "MD-105428",
        {
            "confirm_start": True,
            "start_request_id": "ont-run-" + "f" * 32,
            "protocol_id": "sequencing/sequencing_MIN114_DNA:FLO-MIN114:SQK-LSK114",
            "run_hours": 4.0,
            "pool_output": True,
            "output": {"output_subdirectory": "failed_run_dir"},
        },
        manager_factory=lambda _cfg: fail_mgr,
    )
    assert code_fail == 502
    assert set_dirs == ["/var/lib/minknow/data/failed_run_dir", "/var/lib/minknow/data"]
    assert current_dir[0] == "/var/lib/minknow/data"

    # F-22: 64-char barcode alias & unified validation bounds
    long_alias = "plasmid_pUC19_clone_verification_sample_01234567890123456789"
    assert len(long_alias) == 60
    parsed = ont_run_control._barcode_samples(
        [{"barcode": "barcode01", "alias": long_alias}],
        "SQK-RBK114-24",
        snapshot={"barcoding_supported": True},
    )
    assert parsed == [{"barcode": "barcode01", "alias": long_alias}]


def test_f07_f08_f12_f13_f18_f20_f24_reconnect_telemetry_polling_and_deprecations(monkeypatch) -> None:
    """Regression tests for F-07, F-08, F-12, F-13, F-18, F-20, F-24."""
    # F-07: native reconnect helper renders bms-minknow-host-agent.service (not bns-) & active-run USB reset
    mk1d_dir = REPO_ROOT / "config" / "mk1d-reconnect"
    inst_path = mk1d_dir / "install-native-root-helper.py"
    spec = importlib.util.spec_from_file_location("install_native_root_helper", inst_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    non_root_user = pwd.getpwuid(os.getuid()).pw_name if os.getuid() != 0 else "nobody"
    rendered = mod.render_native_helper(
        mk1d_dir,
        non_root_user,
        minknow_service="minknow.service",
        host_agent_service="bms-minknow-host-agent.service",
        host_agent_scope="system",
        host_agent_url="http://127.0.0.1:8788",
    )
    rendered_helper = rendered["/usr/local/sbin/bms-reconnect-mk1d"][0]
    assert "bns-minknow-host-agent" not in rendered_helper
    assert "bms-minknow-host-agent.service" in rendered_helper
    assert "0403" in rendered_helper and "6030" in rendered_helper
    assert "probe_active_run_and_mk1d" in rendered_helper and "skipped_active_run" in rendered_helper

    # F-08: zero basecalled_n50 normalizes to None so estimated_n50 is preserved
    n50_conn = NS(statistics=NS(read_length_n50=lambda **kw: NS(n50_data=NS(estimated_n50=3400.0, basecalled_n50=0.0))))
    assert telemetry.read_length_n50(n50_conn, "acq-1", NS()) == {"estimated_n50": 3400.0, "basecalled_n50": None}
    assert ont_run_control._sanitize_read_length_n50({"estimated_n50": 3400.0, "basecalled_n50": 0.0}) == {
        "estimated_n50": 3400.0,
        "basecalled_n50": None,
    }

    # F-12: protocol_options calls list_protocols once & avoids 24x get_barcode_keys fanout
    list_proto_calls = 0
    barcode_key_calls: list[list[str]] = []

    def _list_protocols():
        nonlocal list_proto_calls
        list_proto_calls += 1
        return NS(protocols=[NS(identifier="seq:FLO-MIN114:SQK-LSK114", name="Seq", tags={
            "experiment type": NS(string_value="sequencing"),
            "flow cell": NS(string_value="FLO-MIN114"),
            "kit": NS(string_value="SQK-LSK114"),
            "barcoding kits": NS(array_value='["EXP-NBD104", "EXP-NBD114", "EXP-PBC001"]'),
        })])

    p_conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, product_code="FLO-MIN114")),
        protocol=NS(list_protocols=_list_protocols),
    )
    p_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", connect=lambda: p_conn)],
        get_sequencing_kits=lambda flow_cell_product_code=None: NS(
            barcoding_expansion_kits=[NS(product_code="EXP-NBD104"), NS(product_code="EXP-NBD114"), NS(product_code="EXP-PBC001")],
            kits=[NS(product_code="SQK-LSK114", dna=True, pcr_free=True, includes_barcoding=False, barcoding_expansion_kits=[0, 1, 2], no_sequencing_protocol=False)],
        ),
        rpc=NS(
            get_barcode_kit_info=lambda: NS(barcode_kit_info={
                "EXP-NBD104": NS(is_both_ends=True),
                "EXP-NBD114": NS(is_both_ends=True),
                "EXP-PBC001": NS(is_both_ends=False),
            }),
            get_barcode_keys=lambda *, barcode_kit_names: barcode_key_calls.append(list(barcode_kit_names)) or NS(barcode_keys=["barcode01", "barcode02"]),
            list_protocol_output_dir_files=lambda path="": NS(directories=[]),
        ),
    )
    opts = host.protocol_options(
        "MD-105428",
        kit="SQK-LSK114",
        expansion_kits="EXP-NBD104",
        basecalling_enabled=False,
        status={"implementation_status": "configured", "live_devices": [{"position": "MD-105428", "flow_cell": {"present": True, "product_code": "FLO-MIN114"}, "output_directories": {}}]},
        manager_factory=lambda _c: p_mgr,
    )
    assert opts is not None and list_proto_calls == 1 and barcode_key_calls == [["EXP-NBD104"]]
    assert len(opts["available_barcoding_kits"]) == 3

    # F-12: discover_status(include_history=False) skips list_protocol_runs & hardware checks
    d_conn = NS(
        device=NS(
            get_sample_rate=lambda: NS(sample_rate=5000),
            get_flow_cell_info=lambda: NS(has_flow_cell=True, product_code="FLO-MIN114", flow_cell_id="FC1"),
            get_device_info=lambda: NS(device_id="MD-105428", device_type="MINION_MK1D"),
            get_device_state=lambda: NS(device_state="DEVICE_READY"),
            get_temperature=lambda: NS(target_temperature=35.0),
            get_bias_voltage=lambda: NS(bias_voltage=-180.0),
        ),
        instance=NS(get_output_directories=lambda: NS(output="/data")),
        acquisition=NS(current_status=lambda: NS(status="READY"), list_acquisition_runs=lambda: (_ for _ in ()).throw(AssertionError("should skip"))),
        protocol=NS(get_current_protocol_run=lambda: None, list_protocol_runs=lambda: (_ for _ in ()).throw(AssertionError("should skip"))),
    )
    d_mgr = NS(
        flow_cell_positions=lambda: [NS(name="MD-105428", state="running", running=True, connect=lambda: d_conn)],
        hardware_check=NS(generate_hardware_check_results=lambda **kw: (_ for _ in ()).throw(AssertionError("should skip"))),
    )
    assert host.discover_status(manager_factory=lambda _c: d_mgr, include_history=False)["implementation_status"] == "configured"

    # F-13 & F-24: real temperature step timestamps + multi-frame channel map with stream.cancel()
    temp_conn = NS(
        statistics=NS(
            stream_temperature=lambda **kw: iter([
                NS(temperatures=[
                    NS(minion=NS(heatsink_temperature=35.0), target_temperature=NS(minimum=35.0, maximum=35.0)),
                    NS(minion=NS(heatsink_temperature=35.2), target_temperature=NS(minimum=35.0, maximum=35.0)),
                    NS(minion=NS(heatsink_temperature=35.4), target_temperature=NS(minimum=35.0, maximum=35.0)),
                ])
            ])
        )
    )
    temp_pts = telemetry.read_temperature_series(temp_conn, "acq-1", NS(DataSelection=lambda **kw: kw), step=60, duration_seconds=45)
    assert [p["seconds"] for p in temp_pts] == [15, 30, 45]

    cancelled = False

    class _MultiFrameMapStream:
        def __init__(self):
            self._frames = iter([
                NS(channel_states=[NS(channel=1, state_name="strand"), NS(channel=2, state_name="pore")]),
                NS(channel_states=[NS(channel=3, state_name="unavailable"), NS(channel=4, state_name="zero")]),
            ])
        def __iter__(self):
            return self
        def __next__(self):
            return next(self._frames)
        def cancel(self):
            nonlocal cancelled
            cancelled = True

    cmap = telemetry.read_channel_map(NS(data=NS(get_channel_states=lambda **kw: _MultiFrameMapStream())), channel_count=4)
    assert cmap is not None and len(cmap["channels"]) == 4 and cancelled is True

    # F-18: phase_history[-1].phase preferred over deprecated phase field; dead read_splitting rejected 422
    proto_info = NS(
        run_id="mnk-p-1",
        state="PROTOCOL_RUNNING",
        phase="PHASE_SEQUENCING",
        phase_history=[NS(phase="PHASE_SEQUENCING"), NS(phase="PHASE_PAUSED")],
    )
    assert host._extract_protocol_phase(proto_info) == "PHASE_PAUSED"
    assert host._protocol_status_from_info(proto_info) == "paused"
    assert host.normalize_protocol_run(proto_info)["phase"] == "PHASE_PAUSED"

    client = _build_api_client()
    assert client.post(
        "/api/ont/positions/MD-105428/run-intents",
        json={"option_id": "opt-1", "option_receipt_id": "rec-1", "basecalling": {"quality": "sup", "enable_read_splitting": True}},
    ).status_code == 422

    # F-20: mark_notifications_read reports 0 marked + skipped_ids for synthetic user-msg IDs
    monkeypatch.setattr(
        ont_run_control,
        "request_host_agent",
        lambda method, path, payload=None, **kw: {
            "updated": False, "marked": 0, "marked_ids": [], "skipped_ids": list(payload["ids"]),
            "detail": "Log messages cannot be dismissed in MinKNOW.",
        },
    )
    api_mark = ont_run_control.mark_notifications_read(["user-msg-1-abc"])
    assert api_mark["marked"] == 0 and api_mark["marked_ids"] == [] and api_mark["skipped_ids"] == ["user-msg-1-abc"]

    # F-24: select_histogram_series picks unfiltered entry or sums filtered entries instead of blind data[0]
    _, summed = telemetry.select_histogram_series([
        NS(filtering=[NS(barcode_name="barcode01")], bucket_values=[10, 20]),
        NS(filtering=[NS(barcode_name="barcode02")], bucket_values=[5, 15]),
    ], 2)
    assert summed == [15, 35]
    picked_entry, picked_vals = telemetry.select_histogram_series([
        NS(filtering=[NS(barcode_name="barcode01")], bucket_values=[10, 20], n50=1000.0),
        NS(filtering=[], bucket_values=[100, 200], n50=4200.0),
    ], 2)
    assert picked_vals == [100, 200] and picked_entry.n50 == 4200.0


def test_f04_f05_f06_f10_output_discovery_and_post_run_handoffs(durable_ledger, monkeypatch, tmp_path: Path) -> None:
    """Regression tests for F-04, F-05, F-06, F-10."""
    # F-04: exact_run_root preserves >=20-char barcode alias dirs & skips symlinks; fallback prunes unrelated runs
    run_id_mk = "12345678-aaaa-bbbb-cccc-1234567890ab"
    data_root = tmp_path / "minknow_data"
    run_dir = data_root / "exp1" / "sample1" / "20261210_1000_MD-105428_FAX12345_12345678"
    other_dir = data_root / "exp1" / "sample1" / "20261210_1000_MD-105428_FAX12345_ffffffff"
    long_alias = "plasmid_pUC19_clone_verification_sample_01"
    assert len(long_alias) >= 20
    (run_dir / "fastq_pass" / long_alias).mkdir(parents=True)
    (other_dir / "fastq_pass").mkdir(parents=True)
    good_fq = run_dir / "fastq_pass" / long_alias / "pass0.fastq.gz"
    other_fq = other_dir / "fastq_pass" / "other.fastq.gz"
    good_fq.write_bytes(gzip.compress(b"@r1\nACGT\n+\nIIII\n"))
    other_fq.write_bytes(gzip.compress(b"@rx\nTTTT\n+\nIIII\n"))
    (run_dir / "fastq_pass" / long_alias / "symlink.fastq.gz").symlink_to(other_fq)

    assert host._discover_run_outputs({"output": str(run_dir)}, run_id_mk, exact_run_root=True)["fastq"] == [str(good_fq)]
    assert host._discover_run_outputs({"output": str(data_root)}, run_id_mk, exact_run_root=False)["fastq"] == [str(good_fq)]

    # F-06: >128 files not truncated; POD5/BAM use O(1) stat digest (0 streaming SHA-256 reads)
    pod5_root = tmp_path / "many_pod5"
    (pod5_root / "pod5_pass").mkdir(parents=True)
    pod5_paths = []
    for idx in range(160):
        p = pod5_root / "pod5_pass" / f"chunk_{idx:04d}.pod5"
        p.write_bytes(b"POD5DATA")
        pod5_paths.append(str(p))
    admitted = ont_run_control._existing_output_files({"pod5": pod5_paths}, approved_roots=(pod5_root,))
    assert len(admitted["pod5"]) == 160

    hashed_fds = 0
    orig_sha = ont_run_control._sha256_descriptor

    def _counting_sha(fd: int):
        nonlocal hashed_fds
        hashed_fds += 1
        return orig_sha(fd)

    with monkeypatch.context() as mp:
        mp.setattr(ont_run_control, "_sha256_descriptor", _counting_sha)
        mp.setattr(ont_run_control, "MAX_INLINE_SHA256_BYTES", 4)
        manifest, manifest_sha = ont_run_control._terminal_artifact_manifest(
            run_id="ont-run-f06",
            minknow_run_id=run_id_mk,
            state="completed",
            observed_generation=2,
            output_files={"fastq": [], "pod5": admitted["pod5"], "bam": []},
            approved_roots=(pod5_root,),
        )
    assert len(manifest["artifacts"]) == 160 and hashed_fds == 0 and len(manifest_sha) == 64
    assert all(set(a) == {"kind", "path", "bytes", "sha256"} and len(a["sha256"]) == 64 for a in manifest["artifacts"])

    # F-05 & F-10: pass-only plasmid QC handoff (multi-chunk + barcode filter + fail-only rejection) + barcode expansion kit
    qc_root = tmp_path / "qc_run"
    (qc_root / "fastq_fail").mkdir(parents=True)
    (qc_root / "fastq_pass" / "barcode01").mkdir(parents=True)
    (qc_root / "fastq_pass" / "barcode02").mkdir(parents=True)
    fail_fq = qc_root / "fastq_fail" / "000_fail.fastq.gz"
    pass_fq_1 = qc_root / "fastq_pass" / "barcode01" / "001_pass.fastq.gz"
    pass_fq_2 = qc_root / "fastq_pass" / "barcode02" / "002_pass.fastq.gz"
    fail_fq.write_bytes(gzip.compress(b"@fail_read\nGGGG\n+\n!!!!\n"))
    pass_fq_1.write_bytes(gzip.compress(b"@pass_read_1\nACGT\n+\nIIII\n"))
    pass_fq_2.write_bytes(gzip.compress(b"@pass_read_2\nTGCA\n+\nIIII\n"))
    ref_fa = tmp_path / "plasmid.fasta"
    ref_fa.write_text(">pUC19\nACGTACGT\n", encoding="utf-8")
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    monkeypatch.setattr(ont_run_control, "get_inputs_dir", lambda: inputs_dir, raising=False)

    async def _run_handoffs() -> None:
        await _seed_run(run_id="ont-run-f05-qc", minknow_run_id="mnk-f05-1", output_directories={"output": str(qc_root)})
        monkeypatch.setattr(
            ont_run_control,
            "request_host_agent",
            lambda *a, **kw: {"status": "completed", "minknow_run_id": "mnk-f05-1", "output_files": {"fastq": [str(fail_fq), str(pass_fq_1), str(pass_fq_2)], "pod5": [], "bam": []}},
        )
        await ont_run_control.reconcile_instrument_run("ont-run-f05-qc")
        handoff_all = await ont_run_control.build_plasmid_qc_handoff("ont-run-f05-qc", {"reference_fasta": str(ref_fa)})
        assert handoff_all["fastq_file_count"] == 2 and len(handoff_all["fastq_files"]) == 2
        combined = gzip.decompress(Path(handoff_all["params"]["fastq_path"]).read_bytes()).decode("utf-8")
        assert "@pass_read_1" in combined and "@pass_read_2" in combined and "@fail_read" not in combined

        handoff_bc2 = await ont_run_control.build_plasmid_qc_handoff("ont-run-f05-qc", {"reference_fasta": str(ref_fa), "barcode": "barcode02"})
        bc2_text = gzip.decompress(Path(handoff_bc2["params"]["fastq_path"]).read_bytes()).decode("utf-8")
        assert handoff_bc2["fastq_file_count"] == 1 and "@pass_read_2" in bc2_text and "@pass_read_1" not in bc2_text

        # Fail-only run must NOT hand off fastq_fail
        await _seed_run(run_id="ont-run-f05-failonly", minknow_run_id="mnk-f05-fail", kit="SQK-LSK114", output_directories={"output": str(qc_root)})
        monkeypatch.setattr(
            ont_run_control,
            "request_host_agent",
            lambda *a, **kw: {"status": "completed", "minknow_run_id": "mnk-f05-fail", "output_files": {"fastq": [str(fail_fq)], "pod5": [], "bam": []}},
        )
        fail_res = await ont_run_control.reconcile_instrument_run("ont-run-f05-failonly")
        assert fail_res["handoff_ready"] is False
        with pytest.raises(ValueError, match="no passing FASTQ"):
            await ont_run_control.build_plasmid_qc_handoff("ont-run-f05-failonly", {"reference_fasta": str(ref_fa)})

        # F-10: expansion kit preserved & pod5_pass/skip/fail separated
        p5_run = tmp_path / "f10_run"
        for sub in ("pod5_pass", "pod5_skip", "pod5_fail"):
            (p5_run / sub).mkdir(parents=True)
            (p5_run / sub / "chunk.pod5").write_bytes(b"P5")
        async with ont_run_control.async_session() as session:
            session.add(
                OntInstrumentRun(
                    id="ont-run-f10-exp",
                    position_id="MD-105428",
                    minknow_run_id="mnk-f10-1",
                    kit="SQK-LSK114",
                    state="completed",
                    observed_at=ont_run_control._utc_now(),
                    observed_generation=2,
                    output_directories={"output": str(p5_run)},
                    output_files={
                        "fastq": [],
                        "bam": [],
                        "pod5": [str(p5_run / sub / "chunk.pod5") for sub in ("pod5_pass", "pod5_skip", "pod5_fail")],
                    },
                )
            )
            session.add(
                OntInstrumentRunEvent(
                    id="evt-f10-armed",
                    run_id="ont-run-f10-exp",
                    event_type="preflight_armed",
                    state="armed",
                    observed_at=ont_run_control._utc_now(),
                    observed_generation=1,
                    minknow_payload={
                        "barcoding": {"enabled": True, "kits": ["EXP-NBD104"]},
                        "barcode_samples": [{"barcode": "barcode01", "alias": "clone_A"}],
                    },
                    output_files={"fastq": [], "pod5": [], "bam": []},
                )
            )
            await session.commit()
        bc_handoff = await ont_run_control.build_barcode_basecall_handoff("ont-run-f10-exp")
        assert bc_handoff["barcode_kit"] == "EXP-NBD104" and bc_handoff["barcode_kits"] == ["EXP-NBD104"]
        assert bc_handoff["pod5_dir"].endswith("/pod5_pass")
        assert bc_handoff["pod5_skip_dir"].endswith("/pod5_skip")
        assert bc_handoff["pod5_fail_dir"].endswith("/pod5_fail")
        assert bc_handoff["pod5_root"].endswith("/f10_run") and bc_handoff["sample_sheet"] is not None

    asyncio.run(_run_handoffs())


def test_f15_f16_f23_contract_c_sim_flow_cell_browser_end_reasons_introspection_and_molbio(
    durable_ledger, monkeypatch, tmp_path: Path
) -> None:
    """Regression tests for F-15, F-16, F-23, and Contract C (MolBio reference picker)."""
    connected_calls: list[dict] = []
    disconnected_calls: list[int] = []
    fc_present = [False]
    run_out_dir = tmp_path / "minknow-run-out"
    (run_out_dir / "fastq_pass" / "barcode01").mkdir(parents=True)
    (run_out_dir / "fastq_pass" / "barcode01" / "reads_0.fastq.gz").write_bytes(b"@r\nACGT\n+\nIIII\n")
    (run_out_dir / "pod5_pass").mkdir(parents=True)
    (run_out_dir / "pod5_pass" / "batch_0.pod5").write_bytes(b"POD5DATA")
    outside_file = tmp_path / "outside_secret.txt"
    outside_file.write_text("secret", encoding="utf-8")
    os.symlink(outside_file, run_out_dir / "escape_link.txt")

    def _make_pos(name: str, *, is_sim: bool):
        conn = NS(
            debug=NS(
                connect_flow_cell=lambda **kw: (connected_calls.append(kw), fc_present.__setitem__(0, True)),
                disconnect_flow_cell=lambda: (disconnected_calls.append(1), fc_present.__setitem__(0, False)),
                get_basecaller_server_state=lambda: NS(server_state='{"status":"ready","queued_reads":0}'),
                get_basecall_clients_states=lambda: NS(client_state=['{"client":"live-1"}']),
            ),
            device=NS(
                get_device_info=lambda: NS(device_id=name, device_type="MINION", is_simulated=is_sim, channel_count=512),
                get_sample_rate=lambda: NS(sample_rate=5000),
                get_flow_cell_info=lambda: NS(has_flow_cell=fc_present[0], flow_cell_id="SIM99999" if fc_present[0] else "", product_code="FLO-MIN114" if fc_present[0] else ""),
                get_calibration=lambda **kw: NS(has_calibration=True, digitisation=8192, offsets=[-10.0, 0.0, 12.5], pa_ranges=[1400.0, 1450.0, 1500.0]),
            ),
            protocol=NS(
                get_run_info=lambda run_id: NS(run_id=run_id, output_path=str(run_out_dir)) if run_id == "mk-run-browse" else (_ for _ in ()).throw(KeyError(run_id)),
            ),
            analysis_workflows=NS(
                proxy=lambda **kw: iter([NS(status_code=200, response_body='{"workflows":[{"id":"wf-clone","name":"Clone QC","version":"1.2.0"}]}')]),
            ),
        )
        return NS(name=name, is_simulated=is_sim, state="POS_RUNNING", running=True, connect=lambda: conn)

    fake_manager = NS(
        rpc=NS(
            basecaller_api=lambda: NS(secure=9502),
            get_guppy_info=lambda: NS(version="7.13.13", port=5555),
            describe_host=lambda: NS(
                type_of_host_device="HOST_OTHER",
                can_basecall="BASECALLING_AVAILABLE",
                can_connect_to_usb_device="HOST_USB_SEQUENCER_AVAILABLE",
                current_basecalling_hardware=NS(is_gpu=True, gpus=["RTX 5090"]),
            ),
            get_basecaller_features=lambda: NS(is_live_basecalling_with_adaptive_sampling_recommended=True),
            find_basecall_configurations=lambda: NS(configurations=[NS(name="dna_r10.4.1_e8.2_400bps_sup@v5.0.0")]),
        ),
        guppy_version="7.13.13",
        basecaller=lambda: NS(rpc=NS(
            get_info=lambda **kw: iter([NS(runs=[NS(id="bc-job-1", state="STATE_RUNNING", progress=0.45)])]),
            list_post_processing_protocols=lambda **kw: NS(protocols=[NS(identifier="pp-1", name="Post Basecall")]),
        )),
        flow_cell_positions=lambda: [_make_pos("MS12345", is_sim=True), _make_pos("MD-105428", is_sim=False)],
    )

    # F-23: Physical position MUST be refused for simulated flow-cell attach; simulated attaches/detaches cleanly
    code_phys, body_phys = host.manage_simulated_flow_cell("MD-105428", {"action": "connect"}, manager_factory=lambda _c: fake_manager)
    assert code_phys == 400 and "simulated" in body_phys["detail"].lower()
    code_conn, body_conn = host.manage_simulated_flow_cell(
        "MS12345", {"action": "connect", "flow_cell_id": "SIM99999", "product_code": "FLO-MIN114"}, manager_factory=lambda _c: fake_manager
    )
    assert code_conn == 200 and body_conn["connected"] is True and connected_calls[-1]["flow_cell_id"] == "SIM99999"
    code_disc, body_disc = host.manage_simulated_flow_cell("MS12345", {"action": "disconnect"}, manager_factory=lambda _c: fake_manager)
    assert code_disc == 200 and body_disc["connected"] is False and len(disconnected_calls) == 1

    # F-16: Confined output browser ignores symlinks and blocks ../ traversal
    monkeypatch.setattr(
        host,
        "_call_discover_status",
        lambda **kw: {"implementation_status": host.MINKNOW_STATUS_CONFIGURED, "live_devices": [{"position": "MS12345"}]},
    )
    code_root, root_listing = host.browse_run_output_files("mk-run-browse", manager_factory=lambda _c: fake_manager)
    assert code_root == 200 and [d["name"] for d in root_listing["directories"]] == ["fastq_pass", "pod5_pass"]
    assert all(f["name"] != "escape_link.txt" for f in root_listing["files"])
    code_sub, sub_listing = host.browse_run_output_files("mk-run-browse", "fastq_pass/barcode01", manager_factory=lambda _c: fake_manager)
    assert code_sub == 200 and sub_listing["parent_subpath"] == "fastq_pass" and sub_listing["files"][0]["kind"] == "fastq"
    assert host.browse_run_output_files("mk-run-browse", "../escape", manager_factory=lambda _c: fake_manager)[0] == 400

    # F-16: 12-reason adaptive sampling end-reason breakdown
    end_reason_conn = NS(statistics=NS(stream_acquisition_output=lambda **kw: iter([
        NS(snapshots=[
            NS(filtering=[NS(read_end_reason=5)], snapshots=[NS(seconds=60, yield_summary=NS(read_count=700, basecalled_pass_read_count=650, basecalled_fail_read_count=50, basecalled_pass_bases=3_000_000, basecalled_fail_bases=100_000, estimated_selected_bases=3_100_000))]),
            NS(filtering=[NS(read_end_reason=7)], snapshots=[NS(seconds=60, yield_summary=NS(read_count=250, basecalled_pass_read_count=200, basecalled_fail_read_count=50, basecalled_pass_bases=200_000, basecalled_fail_bases=50_000, estimated_selected_bases=250_000))]),
            NS(filtering=[NS(read_end_reason=3)], snapshots=[NS(seconds=60, yield_summary=NS(read_count=30, basecalled_pass_read_count=20, basecalled_fail_read_count=10, basecalled_pass_bases=50_000, basecalled_fail_bases=10_000, estimated_selected_bases=60_000))]),
            NS(filtering=[NS(read_end_reason=9)], snapshots=[NS(seconds=60, yield_summary=NS(read_count=20, basecalled_pass_read_count=0, basecalled_fail_read_count=20, basecalled_pass_bases=0, basecalled_fail_bases=15_000, estimated_selected_bases=15_000))]),
        ])
    ])))
    breakdown = telemetry.read_end_reason_breakdown(end_reason_conn, "acq-1", NS(AcquisitionOutputSplit=lambda **kw: kw))
    assert len(breakdown) == 4 and breakdown[0]["key"] == "signal_positive" and breakdown[0]["fraction_of_reads"] == 0.7
    assert breakdown[1]["key"] == "data_service_unblock_mux_change" and breakdown[1]["category"] == "adaptive_unblock"
    assert len(ont_run_control._sanitize_end_reason_breakdown(breakdown)) == 4

    # F-15: Basecaller, analysis_workflows, and calibration introspection
    code_bc, bc_info = host.inspect_basecaller_runtime(manager_factory=lambda _c: fake_manager)
    assert code_bc == 200 and bc_info["api_port"] == 9502 and bc_info["hardware"]["gpus"] == ["RTX 5090"]
    code_wf, wf_info = host.inspect_analysis_workflows(manager_factory=lambda _c: fake_manager)
    assert code_wf == 200 and wf_info["workflows"][0]["id"] == "wf-clone"
    code_cal, cal_info = host.get_position_calibration("MS12345", manager_factory=lambda _c: fake_manager)
    assert code_cal == 200 and cal_info["digitisation"] == 8192

    # Contract C: MolBio library reference resolution (U->T) & opt-in auto-handoff on completion
    assert ont_runs.OntRunAlignmentChoice(reference_molbio_sequence_id="seq-pUC19", filter_unaligned=True).reference_molbio_sequence_id == "seq-pUC19"

    async def _test_molbio_and_auto_handoff() -> None:
        import molbio_database
        import paths as bms_paths
        from molbio_models import MolBioBase, NucleotideSequence

        mb_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'molbio_c.db'}")
        async with mb_engine.begin() as conn:
            await conn.run_sync(MolBioBase.metadata.create_all)
        mb_factory = sessionmaker(mb_engine, class_=AsyncSession, expire_on_commit=False)
        async with mb_factory() as msession:
            msession.add(NucleotideSequence(id="seq-rna-1", name="pRNA Control", sequence="AUGCGAUCGUAA", sequence_type="rna", is_circular=True, length=12))
            await msession.commit()

        @asynccontextmanager
        async def _fake_molbio_session():
            async with mb_factory() as s:
                yield s

        monkeypatch.setattr(molbio_database, "molbio_session", _fake_molbio_session)
        monkeypatch.setattr(bms_paths, "get_inputs_dir", lambda: tmp_path / "inputs")
        staged_path, meta = await ont_run_control.resolve_molbio_reference_fasta("seq-rna-1", label="adaptive sampling")
        fasta_text = Path(staged_path).read_text(encoding="ascii")
        assert fasta_text.startswith(">pRNA_Control\n") and "ATGCGATCGTAA" in fasta_text and "U" not in fasta_text.splitlines()[1]
        assert meta["sequence_id"] == "seq-rna-1" and meta["length"] == 12

        ah_root = tmp_path / "ah-output" / "run_ah"
        (ah_root / "pod5_pass").mkdir(parents=True)
        p5 = ah_root / "pod5_pass" / "chunk0.pod5"
        p5.write_bytes(b"POD5_AUTO_HANDOFF")
        await _seed_run(run_id="ont-run-ah", position_id="MS12345", minknow_run_id="mk-ah-1", kit="SQK-LSK114", output_directories={"output": str(tmp_path / "ah-output")})
        async with ont_run_control.async_session() as session:
            session.add(OntInstrumentRunEvent(
                id="evt-ah-1", run_id="ont-run-ah", event_type="preflight_armed", state="armed",
                observed_at=ont_run_control._utc_now(), observed_generation=1,
                minknow_payload={"barcoding": {"enabled": True, "kits": ["EXP-NBD104"]}, "auto_handoff": {"enabled": True, "mode": "barcode_basecall"}},
                output_files={"fastq": [], "pod5": [], "bam": []},
            ))
            await session.commit()
        monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *a, **kw: {"status": "completed", "minknow_run_id": "mk-ah-1", "output_files": {"fastq": [], "pod5": [str(p5)], "bam": []}})
        reconciled = await ont_run_control.reconcile_instrument_run("ont-run-ah")
        assert reconciled["state"] == "completed" and reconciled["auto_handoff"]["status"] == "ready"
        assert reconciled["auto_handoff"]["handoff_summary"]["barcode_kit"] == "EXP-NBD104"
        await mb_engine.dispose()

    asyncio.run(_test_molbio_and_auto_handoff())


def test_f14_f21_f25_debloat_retired_routes_confirm_validators_and_rpc_warnings(monkeypatch) -> None:
    """Regression tests for F-14, F-21, F-25."""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("services.ont_minknow_client")

    monkeypatch.setenv("BMS_ONT_MINKNOW_ENABLED", "1")
    monkeypatch.setattr(ont_device_control, "host_agent_enabled", lambda: False)
    disabled_status = ont_device_control.get_device_control_status()
    assert disabled_status["implementation_status"] == "host_agent_unavailable" and disabled_status["live_devices"] == []

    class _FakeGrpcErr(Exception):
        def __init__(self, code_name: str):
            super().__init__(code_name)
            self._code_name = code_name
        def code(self):
            return NS(name=self._code_name)

    warnings_list: list[str] = []
    telemetry.log_rpc_error("live.charts", _FakeGrpcErr("UNIMPLEMENTED"), warnings=warnings_list)
    telemetry.log_rpc_error("live.channels", _FakeGrpcErr("FAILED_PRECONDITION"), warnings=warnings_list)
    assert warnings_list == []
    telemetry.log_rpc_error("live.charts", _FakeGrpcErr("DEADLINE_EXCEEDED"), warnings=warnings_list)
    assert warnings_list == ["live.charts: deadline_exceeded"]

    fake_mgr = NS(
        rpc=NS(
            get_version_info=lambda: NS(minknow=NS(full="6.10.3"), bream="8.10.0"),
            get_disk_space_info=lambda: (_ for _ in ()).throw(_FakeGrpcErr("DEADLINE_EXCEEDED")),
        ),
        flow_cell_positions=lambda: [],
    )
    st = host.discover_status(manager_factory=lambda _c: fake_mgr, include_history=False)
    assert "manager.get_disk_space_info: deadline_exceeded" in (st.get("warnings") or [])

    client = _build_api_client()
    assert client.post("/api/ont/positions/MD-105428/start", json={"confirm_start": True}).status_code in {404, 405}
    assert client.post("/api/ont/runs/ont-run-1/handoff/plasmid-qc", json={}).status_code in {404, 405}
    for bad_confirm in (False, 1, "true"):
        assert client.post("/api/ont/runs/ont-run-1/pause", json={"confirm_pause": bad_confirm}).status_code == 422
        assert client.post("/api/ont/positions/MD-105428/restart", json={"confirm_restart": bad_confirm}).status_code == 422


def test_security_report_scrubber_grpc_redaction_and_path_confinement(durable_ledger, monkeypatch, tmp_path: Path) -> None:
    """Report path scrubbing (JSON/HTML/JS regex), gRPC/port redaction, and path confinement without oracle."""
    from services.host_agent_client import HostAgentRequestError

    raw_json = json.dumps({
        "output_path": "/var/lib/minknow/data/./exp1/run",
        "nested": [{"note": "From /home/example/refs/p.fa"}, {"url": "https://nanoporetech.com/support/docs"}],
    })
    parsed = json.loads(telemetry.scrub_report_content(raw_json, report_format="json"))
    assert parsed["output_path"] == "<redacted-path>" and parsed["nested"][1]["url"] == "https://nanoporetech.com/support/docs"
    assert "/var/lib/minknow" not in json.dumps(parsed) and "/home/example" not in json.dumps(parsed)

    raw_html = (
        '<!doctype html><html><head><link href="https://fonts.googleapis.com/css2?family=Noto+Sans" rel="stylesheet" />'
        '<script>/* license */var re=/var/g;const d={"p":"/var/lib/minknow/data/r1"};</script></head>'
        '<body>Saved in /etc/minknow/conf</body></html>'
    )
    scrubbed_html = telemetry.scrub_report_content(raw_html, report_format="html")
    assert "/var/lib/minknow" not in scrubbed_html and "/etc/minknow" not in scrubbed_html
    assert "/* license */var re=/var/g;" in scrubbed_html and "https://fonts.googleapis.com" in scrubbed_html

    class _InactiveRpcError(Exception):
        def details(self) -> str:
            return "UNKNOWN: ipv4:127.0.0.1:9502: /var/lib/minknow/data/run"
        def __str__(self) -> str:
            return "<_InactiveRpcError status=StatusCode.UNAVAILABLE debug_error_string='ipv4:127.0.0.1:9502'>"

    raw_exc = _InactiveRpcError()
    forbidden = ("_InactiveRpcError", "StatusCode.", "debug_error_string", "127.0.0.1", "9502", "/var/lib/minknow")
    code, body = host.stop_protocol("mnk-1", {"confirm_stop": True}, manager_factory=lambda _c: (_ for _ in ()).throw(raw_exc))
    assert code == 503 and all(tok not in body["detail"] for tok in forbidden)

    run_id = asyncio.run(_seed_run(run_id="ont-run-grpc-1", minknow_run_id="mnk-grpc-1", state="running"))
    host_err = HostAgentRequestError(status_code=502, url="http://127.0.0.1/ont/runs/mnk-grpc-1/stop", detail={"detail": f"MinKNOW: {raw_exc}"})
    monkeypatch.setattr(ont_run_control, "request_host_agent", lambda *a, **kw: (_ for _ in ()).throw(host_err))
    stop_res = _build_api_client().post(f"/api/ont/runs/{run_id}/stop", json={"confirm_stop": True})
    assert stop_res.status_code == 409 and all(tok not in stop_res.text for tok in forbidden)

    allowed = tmp_path / "allowed_inputs"
    outside = tmp_path / "outside_secret"
    allowed.mkdir()
    outside.mkdir()
    secret = outside / "secret.fa"
    secret.write_text(">s\nAAAA\n")
    link = allowed / "escape.fa"
    link.symlink_to(secret)
    monkeypatch.setenv("BMS_HOST_AGENT_ALLOWED_INPUT_ROOTS", str(allowed))
    monkeypatch.setenv("BMS_ONT_ADAPTIVE_SAMPLING_DIR", str(tmp_path / "staging"))
    for probe in (str(secret), str(outside / "missing.fa"), str(allowed / ".." / "outside_secret" / "secret.fa"), str(link), "/etc/passwd"):
        c, b = host.validate_reference({"reference_path": probe})
        assert c == 400 and b == {"detail": "Path is outside allowed input directories", "fake_or_demo_devices": False}


def test_start_receipts_idempotency_lost_reply_barcoding_and_flow_cell_wrapper(monkeypatch, tmp_path: Path) -> None:
    """Start-receipt idempotency, lost-reply non-retry, barcoding args, failed barcode stream, and MessageWrapper resilience."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    req_id = "ont-run-" + "a" * 32
    calls: list[dict[str, Any]] = []
    conn = NS(
        device=NS(get_flow_cell_info=lambda: NS(has_flow_cell=True, product_code="FLO-MIN114")),
        protocol=NS(get_current_protocol_run=lambda: None, list_protocols=lambda: NS(protocols=[])),
    )
    monkeypatch.setattr(host, "_connect_position", lambda *a, **kw: (NS(), conn))
    tools = NS(
        start_protocol=lambda *a, **kw: (calls.append(kw) or "minknow-run-one"),
        OutputArgs=lambda **kw: kw,
        BasecallingArgs=lambda **kw: kw,
        BarcodingArgs=lambda **kw: kw,
        BarcodeUserData=lambda **kw: kw,
    )
    monkeypatch.setattr(host, "_protocols_module", lambda: tools)
    payload = {"confirm_start": True, "start_request_id": req_id, "protocol_id": "proto-1", "run_hours": 2, "basecalling_enabled": False}

    # Missing request identity never calls MinKNOW
    assert host.start_protocol("X1", {k: v for k, v in payload.items() if k != "start_request_id"})[0] == 400 and not calls

    # Receipt replay is idempotent; conflicting payload returns 409; read-only receipt route skips discovery
    code, resp = host.start_protocol("X1", payload)
    assert code == 201 and read_start_receipt("X1", req_id) == resp
    assert host.start_protocol("X1", dict(payload)) == (code, resp) and len(calls) == 1
    assert host.start_protocol("X1", {**payload, "run_hours": 3})[0] == 409
    monkeypatch.setattr(bms_host_agent, "discover_ont_status", lambda: pytest.fail("receipt read must not discover"))
    assert bms_host_agent.ont_route_payload(f"/ont/positions/X1/start-requests/{req_id}") == resp

    # Barcoding kits + barcode sample aliases pass cleanly to MinKNOW
    req_bc = "ont-run-" + "c" * 32
    bc_code, _ = host.start_protocol("X1", {
        **payload, "start_request_id": req_bc, "basecalling_enabled": True, "simplex_model": "model",
        "barcoding_kits": ["SQK-RBK114-24"], "barcode_samples": [{"barcode": "barcode01", "alias": "plasmid_A"}],
    })
    assert bc_code == 201
    assert calls[-1]["basecalling"]["barcoding"]["kits"] == ["SQK-RBK114-24"]
    assert calls[-1]["barcode_info"] == [{"barcode_name": "barcode01", "alias": "plasmid_A"}]

    # Lost transport reply records unknown and never retries
    req_lost = "ont-run-" + "d" * 32
    lost_calls = 0

    def _lost(*a, **kw):
        nonlocal lost_calls
        lost_calls += 1
        raise TimeoutError("RPC reply lost")

    tools.start_protocol = _lost
    c_lost, r_lost = host.start_protocol("X1", {**payload, "start_request_id": req_lost})
    assert c_lost == 502 and r_lost["start_outcome"] == "unknown"
    assert host.start_protocol("X1", {**payload, "start_request_id": req_lost}) == (c_lost, r_lost) and lost_calls == 1

    # MessageWrapper raising TypeError for absent optional fields still normalizes flow cell
    class _StrictWrapper:
        has_flow_cell = True
        flow_cell_id = "FAX00001"
        product_code = "FLO-MIN114"
        def __getattr__(self, name):
            raise TypeError(f"no attribute {name!r}")

    fc_info = host.normalize_flow_cell_info(_StrictWrapper())
    assert fc_info["present"] is True and fc_info["product_code"] == "FLO-MIN114" and fc_info["sample_rate"] is None
