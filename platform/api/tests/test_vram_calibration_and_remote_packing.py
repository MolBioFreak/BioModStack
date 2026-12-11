"""Unit and async DB tests for WP-3 / Slice 3 (R9-R12):
- Global PyTorch Protenix VRAM calibration & sequential knob invariance (R9)
- Backend-aware colabfold_cuda VRAM profiles and fallback routing (R10)
- SCHEDULER_RESERVATION_PROFILES for core structure/analysis models (R11)
- Remote live-VRAM packing transition off static admission_floor with all guards (R12)
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from database import Base, ExecutionTarget, Job
import services.gpu_orchestrator as scheduler
from services.gpu_orchestrator import (
    COLABFOLD_CUDA_SHORT_PAIR_VRAM_PROFILES,
    COLABFOLD_CUDA_VRAM_PROFILES,
    GPUState,
    JobInfo,
    SCHEDULER_RESERVATION_PROFILES,
    VRAM_PROFILES,
    _colabfold_cuda_late_spike_mb,
    _colabfold_cuda_vram_components,
    _pending_job_reservation_mb,
    _protenix_runtime_multiplier,
    _remote_owner_settled_for_live_packing,
    _reservation_shortfall_mb,
    _reserve_remote_capacity,
    _running_job_reservation_mb,
    estimate_protenix_tokens,
    estimate_vram,
    pack_jobs_to_gpus,
)
from services.remote_execution import targets
from services.sharded_gpu_policy import resolve_sharded_per_gpu_vram_mb


# ---------------------------------------------------------------------------
# R9: PyTorch Protenix VRAM calibration & multiplier invariance
# ---------------------------------------------------------------------------


def test_protenix_multiplier_invariant_to_sequential_samples_cycles_steps(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    base_mult = _protenix_runtime_multiplier({})
    assert base_mult == 1.0

    # Trunk recycles, diffusion samples, and denoising steps run sequentially.
    for n_sample in (1, 2, 5, 10, 20):
        for n_cycle in (4, 8, 10, 20):
            for n_step in (100, 200, 400):
                params = {
                    "protenix_n_sample": n_sample,
                    "protenix_n_cycle": n_cycle,
                    "protenix_n_step": n_step,
                }
                assert _protenix_runtime_multiplier(params) == 1.0

    v_s1_c4 = estimate_vram("protenix", 1263, {"protenix_n_sample": 1, "protenix_n_cycle": 4, "protenix_n_step": 100})
    v_s5_c10 = estimate_vram("protenix", 1263, {"protenix_n_sample": 5, "protenix_n_cycle": 10, "protenix_n_step": 200})
    v_s10_c16 = estimate_vram("protenix", 1263, {"protenix_n_sample": 10, "protenix_n_cycle": 16, "protenix_n_step": 400})
    assert v_s1_c4 == v_s5_c10 == v_s10_c16

    # Genuine memory-scaling knobs remain active and bounded to [1.0, 1.45].
    assert _protenix_runtime_multiplier({"msa_preset": "balanced"}) == pytest.approx(1.10)
    assert _protenix_runtime_multiplier({"msa_preset": "maximum"}) == pytest.approx(1.20)
    assert _protenix_runtime_multiplier({"msa_max_seqs": 5000}) == pytest.approx(1.06)
    assert _protenix_runtime_multiplier({"msa_max_seqs": 10000}) == pytest.approx(1.12)
    assert _protenix_runtime_multiplier({"protenix_use_template": True}) == pytest.approx(1.08)
    maxed = _protenix_runtime_multiplier(
        {"msa_preset": "maximum", "msa_max_seqs": 16000, "protenix_use_template": True}
    )
    assert 1.35 <= maxed <= 1.45

    # MSA disabled skips MSA depth multipliers.
    assert _protenix_runtime_multiplier(
        {"protenix_use_msa": False, "msa_preset": "maximum", "msa_max_seqs": 16000}
    ) == 1.0


def test_protenix_pytorch_calibration_matches_empirical_points_with_headroom(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    # Empirical PyTorch measurements (MiB = GiB * 1024):
    # - RTX 5060 Ti: 540 tok -> 12.1 GiB (12,390 MiB)
    # - Colab A100: 1,263 tok -> 22.5-23.3 GiB (23,040-23,859 MiB)
    # - Colab A100: 1,760 tok -> 32.8 GiB (33,587 MiB)
    calibration_points = [
        (540, int(12.1 * 1024)),
        (1263, int(22.5 * 1024)),
        (1263, int(23.3 * 1024)),
        (1760, int(32.8 * 1024)),
    ]
    for tokens, measured_mib in calibration_points:
        est = estimate_vram("protenix", tokens, {"runtime_backend": "pytorch"})
        headroom = (est - measured_mib) / measured_mib
        assert 0.0 <= headroom <= 0.15, (
            f"tokens={tokens}: est={est} MiB vs measured={measured_mib} MiB "
            f"(headroom={headroom:.3%}, expected [0%, 15%])"
        )

    # 1,760-token PyTorch job now fits within 40 GiB A100 @ 90% fill (36,864 MiB),
    # eliminating the prior +33% (44.9 GiB) overestimate.
    est_1760 = estimate_vram("protenix", 1760, {"runtime_backend": "pytorch"})
    assert est_1760 <= int(40960 * 0.90)

    # Variant calibration consistency (ESM2-3B heavier than base, mini-ESM lighter scale).
    assert VRAM_PROFILES["protenix_esm"]["base"] > VRAM_PROFILES["protenix"]["base"]
    assert VRAM_PROFILES["protenix_mini_esm"]["scale"] < VRAM_PROFILES["protenix"]["scale"]
    v_base = estimate_vram("protenix", 1200, {"runtime_backend": "pytorch"})
    v_esm = estimate_vram(
        "protenix", 1200, {"runtime_backend": "pytorch", "protenix_model_weights": "protenix_esm_v0.5.0"}
    )
    v_mini = estimate_vram(
        "protenix", 1200, {"runtime_backend": "pytorch", "protenix_model_weights": "protenix_mini_esm_v0.5.0"}
    )
    assert v_esm > v_base
    assert v_mini < v_esm


def test_protenix_recalibrated_composes_with_multigpu_sharding(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    v1 = estimate_vram("protenix", 2000, {"runtime_backend": "pytorch", "protenix_gpu_count": 1})
    v2 = estimate_vram("protenix", 2000, {"runtime_backend": "pytorch", "protenix_gpu_count": 2})
    v4 = estimate_vram("protenix", 2000, {"runtime_backend": "pytorch", "protenix_gpu_count": 4})
    v8 = estimate_vram("protenix", 2000, {"runtime_backend": "pytorch", "protenix_gpu_count": 8})
    assert v8 < v4 < v2 < v1
    assert v8 > VRAM_PROFILES["protenix"]["base"]

    expected_v4 = resolve_sharded_per_gpu_vram_mb(
        VRAM_PROFILES["protenix"]["base"],
        VRAM_PROFILES["protenix"]["scale"] * (2000 / 100) ** 2,
        4,
    )
    assert v4 == expected_v4


# ---------------------------------------------------------------------------
# R10: Backend-aware colabfold_cuda VRAM profiles
# ---------------------------------------------------------------------------


def test_colabfold_cuda_vram_profile_protenix_and_pytorch_fallback(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    # Dual-regime Protenix-2 calibration:
    # - Unconstrained / wide-card (96 GiB G4): ordinary path + native Neurosnap deep MSA
    #   (measured live: 1,411 tok SOLO -> 34,936 MiB, 1,439 tok -> 34,582 MiB).
    # - Tight-card (16 GiB RTX 5060 Ti): shortPair / row-blocked MSA preserves 16 GiB fit
    #   (measured live: 437 tok -> 7.1 GiB, 740 tok -> 9.65 GiB, 1,442 tok -> 14.8 GiB, 1,760 tok -> 14.9 GiB).
    cf_1442_wide = estimate_vram("protenix", 1442, {"use_colabfold_cuda": True})
    cf_1442_rb = estimate_vram("protenix", 1442, {"runtime_backend": "colabfold_cuda"})
    assert cf_1442_wide == cf_1442_rb
    assert cf_1442_wide == estimate_vram("protenix", 1442, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    assert 35000 <= cf_1442_wide <= 38500
    assert cf_1442_wide * 2 <= int(97887 * 0.90) - 2048  # Packs 2x cleanly on 96 GiB G4
    assert cf_1442_wide * 3 > int(97887 * 0.90) - 2048   # Blocks dangerous 3x on 96 GiB G4

    # Single-seq wide-card matches A100 dev/af3.md ordinary-path measurement (1,345 tok -> 23.2 GB / 22.1 GiB).
    cf_1345_nomsa = estimate_vram("protenix", 1345, {"use_colabfold_cuda": True, "protenix_use_msa": False})
    assert 22125 <= cf_1345_nomsa <= 23500

    # Tight 16 GiB RTX 5060 Ti enters shortPair / row-blocked MSA and still fits!
    cf_1442_16g = estimate_vram("protenix", 1442, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    cf_437_16g = estimate_vram("protenix", 437, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    cf_740_16g = estimate_vram("protenix", 740, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    cf_1760_16g = estimate_vram("protenix", 1760, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    assert int(7.1 * 1024) <= cf_437_16g <= int(8.2 * 1024)
    assert int(9.65 * 1024) <= cf_740_16g <= int(16303 * 0.90) - 2048
    assert 12000 <= cf_1442_16g <= int(16303 * 0.90) - 2048
    assert int(14.9 * 1024) <= cf_1760_16g <= 16303

    # Mid-sized cards (32 GiB RTX 5090 / 40 GiB A100): cf-af3 switches to row-blocked MSA / shortPair ->
    # 1x fits without over-blocking, while 2x dangerous co-packing is blocked.
    cf_1411_40g = estimate_vram("protenix", 1411, {"use_colabfold_cuda": True}, gpu_capacity_mb=40960)
    assert cf_1411_40g <= int(40960 * 0.90) - 2048
    assert cf_1411_40g * 2 > int(40960 * 0.90) - 2048
    cf_1411_32g = estimate_vram("protenix", 1411, {"use_colabfold_cuda": True}, gpu_capacity_mb=32607)
    assert cf_1411_32g <= int(32607 * 0.90) - 2048
    assert cf_1411_32g * 2 > int(32607 * 0.90) - 2048

    # Large-N shortPair on 96 GiB RTX PRO 6000 (Protenix-2 V3 foldFits ~12.2 MiB/(100 tok)^2):
    # 5,554-token MYO5A+12CaM holoenzyme fits solo under 0.90*97887-2048 (86,050 MiB) while blocking 2x,
    # and 4,352 tokens with 1,024-row MSA fits on a 40 GiB A100 matching upstream trunk.cuh measurements.
    cf_5554_96g = estimate_vram(
        "protenix",
        5554,
        {
            "use_colabfold_cuda": True,
            "msa_neurosnap_max_sequences": 1500,
            "complex_components": [
                {"type": "protein", "sequence": "M" * 1855, "count": 2},
                {"type": "protein", "sequence": "A" * 149, "count": 12},
            ],
        },
        gpu_capacity_mb=97887,
    )
    assert int(55.0 * 1024) <= cf_5554_96g <= int(97887 * 0.90) - 2048
    assert cf_5554_96g * 2 > int(97887 * 0.90) - 2048
    cf_4352_40g = estimate_vram(
        "protenix",
        4352,
        {"use_colabfold_cuda": True, "msa_neurosnap_max_sequences": 1024},
        gpu_capacity_mb=40960,
    )
    assert cf_4352_40g <= 40960

    # Same 1,442-token job with PyTorch fallback predicates estimates ~26-28 GiB (> 1.8x 16 GiB shortPair).
    for fallback_params in (
        {"use_colabfold_cuda": True, "constraint": [{"type": "contact"}]},
        {"use_colabfold_cuda": True, "protenix_use_template": True},
        {"use_colabfold_cuda": True, "protenix_msa_backend": "esm"},
        {"runtime_backend": "pytorch"},
        {"use_colabfold_cuda": False},
    ):
        pt_1442 = estimate_vram("protenix", 1442, fallback_params)
        assert pt_1442 > cf_1442_16g * 1.8
        if not fallback_params.get("protenix_use_template"):
            assert int(26.0 * 1024) <= pt_1442 <= int(28.5 * 1024)

    # JSON-encoded params string behaves identically to dict params.
    assert estimate_vram("protenix", 1442, '{"use_colabfold_cuda": true}') == cf_1442_wide
    assert estimate_vram("protenix", 1442, '{"use_colabfold_cuda": true, "constraint": [{"type": "contact"}]}') == (
        estimate_vram("protenix", 1442, {"runtime_backend": "pytorch"})
    )

    # Multi-GPU sharding composes cleanly with colabfold_cuda VRAM components (both MSA and non-MSA).
    cf_2000_1 = estimate_vram("protenix", 2000, {"use_colabfold_cuda": True, "protenix_gpu_count": 1})
    cf_2000_4 = estimate_vram("protenix", 2000, {"use_colabfold_cuda": True, "protenix_gpu_count": 4})
    assert cf_2000_4 < cf_2000_1
    px_b, px_a = _colabfold_cuda_vram_components("protenix", 2000, {"use_colabfold_cuda": True}, gpu_count=4)
    assert cf_2000_4 == resolve_sharded_per_gpu_vram_mb(px_b, px_a, 4)
    cf_2000_nomsa_4 = estimate_vram(
        "protenix", 2000, {"use_colabfold_cuda": True, "protenix_use_msa": False, "protenix_gpu_count": 4}
    )
    assert cf_2000_nomsa_4 == resolve_sharded_per_gpu_vram_mb(
        COLABFOLD_CUDA_VRAM_PROFILES["protenix"]["base"],
        COLABFOLD_CUDA_VRAM_PROFILES["protenix"]["scale"] * (2000 / 100) ** 2,
        4,
    )
    for mid, gpu_key in (("boltz2", "boltz_gpu_count"), ("esmfold2", "esmfold2_gpu_count")):
        s1 = estimate_vram(mid, 2000, {"use_colabfold_cuda": True, gpu_key: 1})
        s4 = estimate_vram(mid, 2000, {"use_colabfold_cuda": True, gpu_key: 4})
        assert s4 < s1
        assert s4 == resolve_sharded_per_gpu_vram_mb(
            COLABFOLD_CUDA_VRAM_PROFILES[mid]["base"],
            COLABFOLD_CUDA_VRAM_PROFILES[mid]["scale"] * (2000 / 100) ** 2,
            4,
        )


def test_colabfold_cuda_vram_profiles_all_six_models_and_auto_install_detection(tmp_path: Path, monkeypatch):
    containers = tmp_path / "containers"
    weights = tmp_path / "weights"
    containers.mkdir()
    weights.mkdir()
    monkeypatch.setattr("paths.get_container_dir", lambda: containers)
    monkeypatch.setattr("paths.get_weights_root", lambda: weights)

    # Without installed SIF/weights, plain params safely use PyTorch profiles (never underestimate).
    assert estimate_vram("protenix", 1442, {}) == estimate_vram("protenix", 1442, {"runtime_backend": "pytorch"})

    # All 6 scoped models honor explicit colabfold_cuda selection vs fallback predicates.
    for model_id, cf_key, fallback_param in (
        ("protenix", "protenix", {"constraint": [{"a": 1}]}),
        ("boltz2", "boltz2", {"boltz_predict_affinity": True}),
        ("boltz", "boltz2", {"boltz_use_potentials": True}),
        ("opendde", "opendde", {"opendde_cp_size": 2}),
        ("esmfold2", "esmfold2", {"distogram_conditioning": "x"}),
        ("bioemu2", "bioemu2", {"physicality_filter_mode": "high_quality"}),
        ("rfd4_proteina", "rfd4_proteina", {"guidance_w": 2.0}),
    ):
        cf_params = {"use_colabfold_cuda": True}
        if cf_key == "protenix":
            assert estimate_vram(model_id, 500, {**cf_params, "protenix_use_msa": False}) == int(
                COLABFOLD_CUDA_VRAM_PROFILES[cf_key]["base"]
                + COLABFOLD_CUDA_VRAM_PROFILES[cf_key]["scale"] * 25
            )
            assert estimate_vram(model_id, 500, cf_params) == int(
                COLABFOLD_CUDA_VRAM_PROFILES[cf_key]["base"] + 3.8 * 500 + 17.5 * 500
            )
        else:
            est_cf = estimate_vram(model_id, 500, cf_params)
            expected_cf = int(
                COLABFOLD_CUDA_VRAM_PROFILES[cf_key]["base"]
                + COLABFOLD_CUDA_VRAM_PROFILES[cf_key]["scale"] * 25
            )
            assert est_cf == expected_cf

        # Fallback predicate forces PyTorch profile even when use_colabfold_cuda=True.
        est_fb = estimate_vram(model_id, 500, {"use_colabfold_cuda": True, **fallback_param})
        est_pt = estimate_vram(model_id, 500, {"runtime_backend": "pytorch", **fallback_param})
        assert est_fb == est_pt

    # Wrapper workflow (structure_prediction -> protenix) uses colabfold_cuda profile when eligible.
    est_wrap_cf = estimate_vram("structure_prediction", 1442, {"pred_method": "protenix", "use_colabfold_cuda": True})
    assert est_wrap_cf == estimate_vram("protenix", 1442, {"use_colabfold_cuda": True})

    # When local colabfold_cuda.sif + protenix2 weights ARE installed, plain params auto-select cf profile.
    (containers / "colabfold_cuda.sif").write_bytes(b"sif")
    p2_dir = weights / "colabfold_cuda" / "af3am-protenix2"
    (p2_dir / "protenix2.int8.bin.zst.raw").mkdir(parents=True)
    (p2_dir / "protenix2.int8.bin.zst").write_bytes(b"zst")
    (p2_dir / "protenix2.int8.bin.zst.raw" / "done").write_text("ok")

    assert estimate_vram("protenix", 1442, {}) == estimate_vram("protenix", 1442, {"use_colabfold_cuda": True})
    # Explicit PyTorch or constraints still override even when installed locally!
    assert estimate_vram("protenix", 1442, {"runtime_backend": "pytorch"}) == estimate_vram(
        "protenix", 1442, {"constraint": [{"a": 1}]}
    )


# ---------------------------------------------------------------------------
# R11: SCHEDULER_RESERVATION_PROFILES for core structure/analysis models
# ---------------------------------------------------------------------------


def test_scheduler_reservation_profiles_populated_and_prevent_cold_overpacking(monkeypatch):
    expected_specs = {
        "protenix": (0.75, 4000, 2500, 90),
        "protenix_esm": (0.75, 4000, 2500, 90),
        "protenix_mini_esm": (0.75, 4000, 2500, 90),
        "boltz": (0.70, 3500, 2000, 60),
        "boltz2": (0.70, 3500, 2000, 60),
        "boltz_batch": (0.70, 3500, 2000, 60),
        "opendde": (0.75, 10500, 2500, 90),
        "esmfold2": (0.75, 8500, 1500, 60),
        "bioemu2": (0.70, 9500, 1500, 60),
        "pytorch_frustratometer": (0.80, 600, 500, 30),
    }
    for model_id, (frac, startup_mb, surge_mb, grace_s) in expected_specs.items():
        profile = SCHEDULER_RESERVATION_PROFILES[model_id]
        assert profile["peak_reserve_fraction"] == pytest.approx(frac)
        assert profile["startup_reserve_mb"] == startup_mb
        assert profile["live_surge_mb"] == surge_mb
        assert profile["startup_grace_seconds"] == grace_s

    now = datetime.utcnow()
    pending_px = JobInfo(
        id="px-1", name="px-1", model_type="protenix", vram_estimate_mb=27000,
        sequence_length=1263, priority=1, pinned_gpu=None, created_at=now,
    )
    # Cold pending job keeps full peak estimate (no cold-start overpacking).
    assert _pending_job_reservation_mb(pending_px, {}) == 27000
    # Warm local pending job with same-model live observations uses profile floor + surge.
    assert _pending_job_reservation_mb(pending_px, {"protenix": [21500]}) == 24000
    assert _pending_job_reservation_mb(pending_px, {"protenix": [10000]}) == 20250  # 0.75 * 27000 floor

    # Running job reservation behavior:
    running_px = SimpleNamespace(
        model_id="protenix", mode="predict", params={}, vram_estimate_mb=27000,
        started_at=now - timedelta(seconds=120),
    )
    assert _running_job_reservation_mb(running_px, None, gpu_floor_mb=0) == 27000
    assert _running_job_reservation_mb(running_px, 21500, gpu_floor_mb=0) == 24000  # 21500 + 2500
    assert _running_job_reservation_mb(running_px, 10000, gpu_floor_mb=0) == 20250  # 0.75 * 27000
    assert _running_job_reservation_mb(running_px, 26000, gpu_floor_mb=0) == 27000  # capped at peak
    assert _running_job_reservation_mb(running_px, 21500, gpu_floor_mb=30000) == 30000  # explicit hardware floor

    # 4x cold-starting Protenix jobs (24000 MB each) must NOT pile onto one 40 GiB GPU.
    monkeypatch.setattr(scheduler, "GPU_CAPABILITIES", {0: {"supports_heavy": True, "supports_protenix": True}})
    cold_jobs = [
        JobInfo(
            id=f"cold-{i}", name=f"cold-{i}", model_type="protenix", vram_estimate_mb=24000,
            sequence_length=1263, priority=1, pinned_gpu=None, created_at=now + timedelta(seconds=i),
            scheduler_reservation_mb=_pending_job_reservation_mb(
                JobInfo(
                    id=f"cold-{i}", name=f"cold-{i}", model_type="protenix", vram_estimate_mb=24000,
                    sequence_length=1263, priority=1, pinned_gpu=None, created_at=now,
                ),
                {},
            ),
        )
        for i in range(4)
    ]
    gpu = GPUState(index=0, name="A100", memory_used_mb=0, memory_total_mb=40960, memory_free_mb=40960, utilization=0, temperature=40)
    cfg = {"global": {"target_vram_fill": 0.90, "vram_safety_margin_mb": 0, "cooldown_ms": 0}, "overrides": {}, "locks": {}}
    packed = pack_jobs_to_gpus(cold_jobs, [gpu], 0.90, cfg)
    assert len(packed) == 1


# ---------------------------------------------------------------------------
# R12: Remote live-VRAM packing transition off static admission_floor
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def db_factory(tmp_path: Path):
    db_path = tmp_path / "remote-live-packing.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.execute(text("PRAGMA journal_mode=WAL"))
        await conn.execute(text("PRAGMA busy_timeout=30000"))
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        yield factory, tmp_path
    finally:
        await engine.dispose()


def _make_remote_target(
    target_id: str,
    *,
    provider: str = "colab",
    gpu_vram_mb: int = 40960,
    partition: dict[str, Any] | None = None,
) -> ExecutionTarget:
    now = datetime.utcnow()
    meta: dict[str, Any] = {
        "inventory": {
            "status": "complete",
            "present": True,
            "running": True,
            "checked_at": now.isoformat(),
        },
        "managed_boot_id": "boot-1",
    }
    if partition is not None:
        meta["partition"] = partition
    return ExecutionTarget(
        id=target_id,
        provider=provider,
        provider_instance_id=target_id.split(":", 1)[-1],
        name=target_id,
        state="ready",
        active=True,
        host="remote.example",
        port=22,
        username="root",
        remote_root="/content/bms",
        host_key_sha256="a" * 64,
        capabilities={"gpu_name": "A100", "gpu_count": 1, "gpu_vram_mb": gpu_vram_mb},
        provider_metadata=meta,
        last_seen_at=now,
        activated_at=now,
        created_at=now,
        updated_at=now,
    )


def _make_owner_job(
    job_id: str,
    *,
    target_id: str,
    model_id: str,
    queue_status: str,
    vram_estimate_mb: int,
    admission_floor_mb: int,
    started_at: datetime | None,
    output_dir: str,
) -> Job:
    job = Job(
        id=job_id,
        name=job_id,
        model_id=model_id,
        mode="predict",
        params={},
        status="running" if queue_status == "running" else "queued",
        queue_status=queue_status,
        paused=False,
        priority=1,
        vram_estimate_mb=vram_estimate_mb,
        assigned_gpu=0,
        assigned_gpus=[0],
        execution_target_id=target_id,
        remote_attempt_id=f"att-{job_id}",
        started_at=started_at,
        output_dir=output_dir,
        provenance={
            "remote_execution_assignment": {
                "policy": "vram_packing",
                "lease_id": f"lease-{job_id}",
                "execution_target_id": target_id,
                "root_job_id": job_id,
                "gpu_indices": [0],
                "admission_snapshot": {
                    "required_per_gpu_mb": admission_floor_mb,
                    "devices": [{"gpu_index": 0, "gpu_uuid": "GPU-0", "memory_total_mb": 40960}],
                },
            },
            "remote_execution_receipt": {
                "boot_id": "boot-1",
                "generation": 0,
                "continuation_lease_id": None,
            },
        },
    )
    return job


def _make_candidate_job(
    job_id: str,
    *,
    target_id: str,
    model_id: str = "boltz2",
    vram_estimate_mb: int = 12000,
    output_dir: str,
) -> Job:
    return Job(
        id=job_id,
        name=job_id,
        model_id=model_id,
        mode="predict",
        params={},
        status="queued",
        queue_status="queued",
        paused=False,
        priority=1,
        vram_estimate_mb=vram_estimate_mb,
        execution_target_id=target_id,
        output_dir=output_dir,
    )


def _gpu_telemetry(memory_total_mb: int, memory_used_mb: int, gpu_processes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "available": True,
        "observed_at": datetime.utcnow().isoformat() + "Z",
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0",
                "name": "NVIDIA A100-SXM4-40GB",
                "memory_total_mb": memory_total_mb,
                "memory_used_mb": memory_used_mb,
                "utilization": 30,
            }
        ],
        "gpu_processes": gpu_processes,
    }


def test_remote_owner_settled_predicate_checks_every_guard():
    now = datetime.utcnow()
    settled_owner = SimpleNamespace(queue_status="running", started_at=now - timedelta(seconds=120))
    assert _remote_owner_settled_for_live_packing(settled_owner, "protenix", 21500, gpu_floor_mb=0, now=now) is True
    # Timezone-aware started_at is normalized safely.
    aware_owner = SimpleNamespace(
        queue_status="running",
        started_at=(now - timedelta(seconds=120)).replace(tzinfo=timezone.utc),
    )
    assert _remote_owner_settled_for_live_packing(aware_owner, "protenix", 21500, gpu_floor_mb=0, now=now) is True
    # Guard 1: nanopore never releases fractional floor.
    assert _remote_owner_settled_for_live_packing(settled_owner, "nanopore", 21500, gpu_floor_mb=0, now=now) is False
    # Guard 2: preparing never releases admission_floor.
    prep_owner = SimpleNamespace(queue_status="preparing", started_at=now - timedelta(seconds=120))
    assert _remote_owner_settled_for_live_packing(prep_owner, "protenix", 21500, gpu_floor_mb=0, now=now) is False
    # Guard 3: unattributed (None) or zero live VRAM never releases.
    assert _remote_owner_settled_for_live_packing(settled_owner, "protenix", None, gpu_floor_mb=0, now=now) is False
    assert _remote_owner_settled_for_live_packing(settled_owner, "protenix", 0, gpu_floor_mb=0, now=now) is False
    # Guard 4: explicit gpu_floor_mb > 0 never releases.
    assert _remote_owner_settled_for_live_packing(settled_owner, "protenix", 21500, gpu_floor_mb=16000, now=now) is False
    # Guard 5: unprofiled model never releases.
    assert _remote_owner_settled_for_live_packing(settled_owner, "cpu-only", 21500, gpu_floor_mb=0, now=now) is False
    # Guard 6: missing started_at or inside startup_grace_seconds (90s for protenix) never releases.
    no_start = SimpleNamespace(queue_status="running", started_at=None)
    assert _remote_owner_settled_for_live_packing(no_start, "protenix", 21500, gpu_floor_mb=0, now=now) is False
    young_owner = SimpleNamespace(queue_status="running", started_at=now - timedelta(seconds=45))
    assert _remote_owner_settled_for_live_packing(young_owner, "protenix", 21500, gpu_floor_mb=0, now=now) is False


@pytest.mark.asyncio
async def test_remote_settled_protenix_releases_admission_floor_while_preserving_all_guards(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    cfg = {
        "global": {
            "enabled": True,
            "target_vram_fill": 0.90,
            "vram_safety_margin_mb": 0,
            "cooldown_ms": 0,
            "nanopore_vram_fraction": 0.60,
        },
        "overrides": {},
        "concurrency_limits": {},
    }
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: cfg)

    tel_state: dict[str, dict[str, Any]] = {}

    async def fake_tel(target):
        return tel_state[str(target.id)]

    monkeypatch.setattr(targets, "remote_target_telemetry", fake_tel)

    now = datetime.utcnow()
    # 40 GiB A100 @ 0.90 fill => 36,864 MB fillable.
    # Owner admission_floor = 27,000 MB, live = 21,500 MB, protenix surge = 2,500 MB => settled reserve = 24,000 MB.
    # Incoming 12,000 MB fits ONLY when settled (24,000 + 12,000 = 36,000 <= 36,864),
    # and is BLOCKED whenever static admission_floor holds (27,000 + 12,000 = 39,000 > 36,864).
    async with factory() as s:
        s.add_all([
            _make_remote_target("colab:px-main"),
            _make_remote_target("colab:px-nb", partition={"reserved_vram_mb": 4096}),
            _make_remote_target("colab:unprofiled"),
            _make_remote_target("colab:ont-guard"),
        ])
        s.add_all([
            _make_owner_job(
                "px-owner", target_id="colab:px-main", model_id="protenix",
                queue_status="preparing", vram_estimate_mb=27000, admission_floor_mb=27000,
                started_at=now - timedelta(seconds=180), output_dir=str(tmp_path / "px-owner"),
            ),
            _make_candidate_job("cand-12g", target_id="colab:px-main", vram_estimate_mb=12000, output_dir=str(tmp_path / "c12")),
            _make_candidate_job("cand-13g", target_id="colab:px-main", vram_estimate_mb=13000, output_dir=str(tmp_path / "c13")),
            _make_owner_job(
                "nb-owner", target_id="colab:px-nb", model_id="protenix",
                queue_status="running", vram_estimate_mb=27000, admission_floor_mb=27000,
                started_at=now - timedelta(seconds=180), output_dir=str(tmp_path / "nb-owner"),
            ),
            _make_candidate_job("nb-fit", target_id="colab:px-nb", vram_estimate_mb=8700, output_dir=str(tmp_path / "nbf")),
            _make_candidate_job("nb-over", target_id="colab:px-nb", vram_estimate_mb=9000, output_dir=str(tmp_path / "nbo")),
            _make_owner_job(
                "unprof-owner", target_id="colab:unprofiled", model_id="cpu-only",
                queue_status="running", vram_estimate_mb=27000, admission_floor_mb=27000,
                started_at=now - timedelta(seconds=180), output_dir=str(tmp_path / "unprof"),
            ),
            _make_candidate_job("unprof-cand", target_id="colab:unprofiled", vram_estimate_mb=12000, output_dir=str(tmp_path / "uc")),
            _make_owner_job(
                "ont-owner", target_id="colab:ont-guard", model_id="nanopore",
                queue_status="running", vram_estimate_mb=12288, admission_floor_mb=24576,
                started_at=now - timedelta(seconds=300), output_dir=str(tmp_path / "ont"),
            ),
            _make_candidate_job("ont-over", target_id="colab:ont-guard", vram_estimate_mb=13000, output_dir=str(tmp_path / "oo")),
            _make_candidate_job("ont-fit", target_id="colab:ont-guard", vram_estimate_mb=12000, output_dir=str(tmp_path / "of")),
        ])
        await s.commit()

    def _attr_proc(job_id: str, target_id: str, mb: int) -> dict[str, Any]:
        return {
            "gpu_uuid": "GPU-0",
            "memory_used_mb": mb,
            "job_id": job_id,
            "attempt_id": f"att-{job_id}",
            "execution_target_id": target_id,
            "boot_id": "boot-1",
            "generation": 0,
            "continuation_lease_id": None,
        }

    # 1. Preparing owner -> admission_floor=27000 holds -> 12000 blocked.
    tel_state["colab:px-main"] = _gpu_telemetry(40960, 0, [])
    async with factory() as s:
        res = await _reserve_remote_capacity(
            s, await s.get(Job, "cand-12g"), await s.get(ExecutionTarget, "colab:px-main"),
            vram_estimate_mb=12000, gpu_ids=[0],
        )
        assert res is None
        await s.rollback()

    # 2. Running owner with live=None (unattributed) -> admission_floor=27000 holds -> 12000 blocked.
    async with factory() as s:
        o = await s.get(Job, "px-owner")
        o.queue_status = "running"
        o.status = "running"
        await s.commit()
    tel_state["colab:px-main"] = _gpu_telemetry(40960, 21500, [])
    async with factory() as s:
        res = await _reserve_remote_capacity(
            s, await s.get(Job, "cand-12g"), await s.get(ExecutionTarget, "colab:px-main"),
            vram_estimate_mb=12000, gpu_ids=[0],
        )
        assert res is None
        await s.rollback()

    # 3. Running owner with attributed live=21500 but inside startup_grace_seconds (30s < 90s) -> blocked.
    async with factory() as s:
        o = await s.get(Job, "px-owner")
        o.started_at = datetime.utcnow() - timedelta(seconds=30)
        await s.commit()
    tel_state["colab:px-main"] = _gpu_telemetry(40960, 21500, [_attr_proc("px-owner", "colab:px-main", 21500)])
    async with factory() as s:
        res = await _reserve_remote_capacity(
            s, await s.get(Job, "cand-12g"), await s.get(ExecutionTarget, "colab:px-main"),
            vram_estimate_mb=12000, gpu_ids=[0],
        )
        assert res is None
        await s.rollback()

    # 4. Running owner with attributed live=21500 and missing started_at -> blocked.
    async with factory() as s:
        o = await s.get(Job, "px-owner")
        o.started_at = None
        await s.commit()
    async with factory() as s:
        res = await _reserve_remote_capacity(
            s, await s.get(Job, "cand-12g"), await s.get(ExecutionTarget, "colab:px-main"),
            vram_estimate_mb=12000, gpu_ids=[0],
        )
        assert res is None
        await s.rollback()

    # 5. Settled running owner (live=21500, started_at 120s ago >= 90s grace):
    #    Effective reserve drops to 21500 + 2500 = 24000 MB -> 12000 FITS, 13000 BLOCKED!
    async with factory() as s:
        o = await s.get(Job, "px-owner")
        o.started_at = datetime.now(timezone.utc) - timedelta(seconds=120)
        await s.commit()
    async with factory() as s:
        t = await s.get(ExecutionTarget, "colab:px-main")
        assert await _reserve_remote_capacity(s, await s.get(Job, "cand-12g"), t, vram_estimate_mb=12000, gpu_ids=[0]) is not None
        await s.rollback()
        t = await s.get(ExecutionTarget, "colab:px-main")
        assert await _reserve_remote_capacity(s, await s.get(Job, "cand-13g"), t, vram_estimate_mb=13000, gpu_ids=[0]) is None
        await s.rollback()

    # 6. Explicit hardware gpu_floor_mb > 0 still blocks release even when settled!
    with monkeypatch.context() as mp:
        mp.setattr(scheduler, "_running_job_gpu_floor_mb", lambda _owner: 27000)
        async with factory() as s:
            t = await s.get(ExecutionTarget, "colab:px-main")
            assert await _reserve_remote_capacity(s, await s.get(Job, "cand-12g"), t, vram_estimate_mb=12000, gpu_ids=[0]) is None
            await s.rollback()

    # 7. Notebook reserved_vram_mb (4096 MB) remains 100% protected alongside settled live packing:
    #    effective_used = 21500 + 4096 + 2500 = 28096 -> 8700 fits (36796 <= 36864), 9000 blocked (37096 > 36864).
    tel_state["colab:px-nb"] = _gpu_telemetry(40960, 23500, [_attr_proc("nb-owner", "colab:px-nb", 21500)])
    async with factory() as s:
        t = await s.get(ExecutionTarget, "colab:px-nb")
        assert await _reserve_remote_capacity(s, await s.get(Job, "nb-fit"), t, vram_estimate_mb=8700, gpu_ids=[0]) is not None
        await s.rollback()
        t = await s.get(ExecutionTarget, "colab:px-nb")
        assert await _reserve_remote_capacity(s, await s.get(Job, "nb-over"), t, vram_estimate_mb=9000, gpu_ids=[0]) is None
        await s.rollback()

    # 8. Unprofiled model retains admission_floor=27000 even when settled with live=21500.
    tel_state["colab:unprofiled"] = _gpu_telemetry(40960, 21500, [_attr_proc("unprof-owner", "colab:unprofiled", 21500)])
    async with factory() as s:
        t = await s.get(ExecutionTarget, "colab:unprofiled")
        assert await _reserve_remote_capacity(s, await s.get(Job, "unprof-cand"), t, vram_estimate_mb=12000, gpu_ids=[0]) is None
        await s.rollback()

    # 9. Nanopore unconditionally retains nanopore_floor (40960 * 0.60 = 24576) even when settled with live=10000!
    tel_state["colab:ont-guard"] = _gpu_telemetry(40960, 10000, [_attr_proc("ont-owner", "colab:ont-guard", 10000)])
    async with factory() as s:
        t = await s.get(ExecutionTarget, "colab:ont-guard")
        assert await _reserve_remote_capacity(s, await s.get(Job, "ont-over"), t, vram_estimate_mb=13000, gpu_ids=[0]) is None
        await s.rollback()
        t = await s.get(ExecutionTarget, "colab:ont-guard")
        assert await _reserve_remote_capacity(s, await s.get(Job, "ont-fit"), t, vram_estimate_mb=12000, gpu_ids=[0]) is not None
        await s.rollback()


# ---------------------------------------------------------------------------
# R20: Wide-card G4 Protenix-2 calibration, CCD ligand tokens, surge & late-spike guards
# ---------------------------------------------------------------------------


def test_ccd_ligand_token_counting_matches_myosin_g4_complexes():
    # Myosin complexes from the 96 GiB Colab G4 batch:
    # protein chains + 1x CCD_ADP (27 heavy atoms) + 1x MG (1) + 4x CA (4)
    # Previously ADP was counted as 1 token -> off by 26 tokens on every complex!
    cases = [
        (1718, [{"type": "ligand", "ccd": "CCD_ADP", "count": 1}, {"type": "ion", "ccd": "MG", "count": 1}], 1746),
        (1672, [{"type": "ligand", "ccd": "ADP", "count": 1}, {"type": "ion", "element": "MG", "count": 1}], 1700),
        (1407, [{"type": "ligand", "ccd": "ADP", "count": 1}, {"type": "ion", "ccd": "MG", "count": 1}, {"type": "ion", "ccd": "CA", "count": 4}], 1439),
        (1379, [{"type": "ligand", "ccd": "ADP", "count": 1}, {"type": "ion", "ccd": "MG", "count": 1}], 1407),
        (1379, [{"type": "ligand", "ccd": "ADP", "count": 1}, {"type": "ion", "ccd": "MG", "count": 1}, {"type": "ion", "ccd": "CA", "count": 4}], 1411),
        (1429, [{"type": "ligand", "ccd": "ADP", "count": 1}, {"type": "ion", "ccd": "MG", "count": 1}, {"type": "ion", "ccd": "CA", "count": 4}], 1461),
    ]
    for aa, extras, expected in cases:
        params = {"complex_components": [{"type": "protein", "sequence": "A" * aa, "count": 1}, *extras]}
        assert estimate_protenix_tokens(params, aa) == expected

    # Unknown organic CCD ligand falls back conservatively to 25 heavy atoms (not 1);
    # unknown ion falls back to 1.
    assert estimate_protenix_tokens(
        {"complex_components": [{"type": "protein", "sequence": "A" * 500}, {"type": "ligand", "ccd": "XYZ99"}]},
        500,
    ) == 525
    assert estimate_protenix_tokens(
        {"complex_components": [{"type": "protein", "sequence": "A" * 500}, {"type": "ion", "ccd": "UNKION"}]},
        500,
    ) == 501

    # Boltz-2 with complex_components also counts ligand heavy-atom tokens in estimate_vram.
    boltz_params = {
        "use_colabfold_cuda": True,
        "complex_components": [
            {"type": "protein", "sequence": "A" * 500},
            {"type": "ligand", "ccd": "ATP", "count": 2},
        ],
    }
    assert estimate_vram("boltz2", 500, boltz_params) == estimate_vram("boltz2", 562, {"use_colabfold_cuda": True})


def test_running_job_reservation_preserves_surge_when_live_exceeds_peak_estimate():
    now = datetime.utcnow()
    underest_job = SimpleNamespace(
        model_id="protenix",
        mode="predict",
        params={"use_colabfold_cuda": True},
        sequence_length=1746,
        vram_estimate_mb=15083,
        started_at=now - timedelta(seconds=150),
    )
    assert _running_job_reservation_mb(underest_job, 31730, gpu_floor_mb=0) == 31730 + 2500
    assert _reservation_shortfall_mb(underest_job, 31730, gpu_floor_mb=0) == 2500

    normal_job = SimpleNamespace(
        model_id="protenix",
        mode="predict",
        params={"runtime_backend": "pytorch"},
        sequence_length=1263,
        vram_estimate_mb=27000,
        started_at=now - timedelta(seconds=150),
    )
    assert _running_job_reservation_mb(normal_job, 26000, gpu_floor_mb=0) == 27000


def test_dual_regime_other_colabfold_cuda_models_and_local_16gb_packing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    # Boltz-2: wide-card matches A100 dev/af3.md (1,905 tok -> 30.3 GB, 2,000 tok -> 32.7 GB);
    # tight 16 GiB enters shortPair (2,000 tok -> 13,000 MiB).
    b2_1905_wide = estimate_vram("boltz2", 1905, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    b2_2000_wide = estimate_vram("boltz2", 2000, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    b2_2000_16g = estimate_vram("boltz2", 2000, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    assert 28896 <= b2_1905_wide <= 30500
    assert 31185 <= b2_2000_wide <= 33000
    assert b2_2000_16g == 5000 + 20 * 400

    # ESMFold2: wide-card 1,750 tok tracks ~31-33 GB; 16 GiB shortPair fits <= 15.5 GiB.
    ef2_1750_wide = estimate_vram("esmfold2", 1750, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    ef2_1750_16g = estimate_vram("esmfold2", 1750, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    assert 31500 <= ef2_1750_wide <= 34500
    assert ef2_1750_16g <= 15500

    # OpenDDE: wide-card matches 765 aa (~16.3 GB); shortPair matches 702 aa (16 GiB) & 1,450 aa (40 GiB, 30.8 GB).
    assert estimate_vram("opendde", 765, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887) >= 16500
    assert estimate_vram("opendde", 702, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303) == int(9800 + 100 * (7.02 ** 2))
    assert 29500 <= estimate_vram("opendde", 1450, {"use_colabfold_cuda": True}, gpu_capacity_mb=40960) <= 32000

    # BioEmu2: greedy condBatch (sampler.cuh:386) stays ~12 GiB on 16 GiB (meas 11.75 GiB @ 393 aa)
    # while expanding on 40/96 GiB cards to prevent concurrent greedy condBatch=200 OOM races!
    be_16g = estimate_vram("bioemu2", 393, {"use_colabfold_cuda": True}, gpu_capacity_mb=16303)
    be_40g = estimate_vram("bioemu2", 393, {"use_colabfold_cuda": True}, gpu_capacity_mb=40960)
    be_96g = estimate_vram("bioemu2", 393, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    assert 11500 <= be_16g <= int(16303 * 0.90) - 2048
    assert be_40g > 25000
    assert be_96g > 45000

    # Local 16 GiB RTX 5060 Ti packing: a 1,442-tok Protenix-2 job (submitted with unconstrained
    # vram_estimate_mb=36,514) STILL packs 1x on 16 GiB via shortPair and blocks a 2nd!
    monkeypatch.setattr(scheduler, "GPU_CAPABILITIES", {0: {"supports_heavy": False, "supports_protenix": True}})
    now = datetime.utcnow()
    unconstrained_1442 = estimate_vram("protenix", 1442, {"use_colabfold_cuda": True})
    assert unconstrained_1442 > 34000
    jobs_1442 = [
        JobInfo(
            id=f"px16-{i}",
            name=f"px16-{i}",
            model_type="protenix",
            vram_estimate_mb=unconstrained_1442,
            sequence_length=1442,
            priority=1,
            pinned_gpu=None,
            created_at=now + timedelta(seconds=i),
            scheduler_reservation_mb=unconstrained_1442,
            raw_model_id="protenix",
            params={"use_colabfold_cuda": True},
            mode="predict",
        )
        for i in range(2)
    ]
    gpu_16g = GPUState(
        index=0, name="RTX 5060 Ti", memory_used_mb=0, memory_total_mb=16303,
        memory_free_mb=16303, utilization=0, temperature=40,
    )
    cfg = {"global": {"target_vram_fill": 0.90, "vram_safety_margin_mb": 2048, "cooldown_ms": 0}, "overrides": {}, "locks": {}}
    packed = pack_jobs_to_gpus(jobs_1442, [gpu_16g], 0.90, cfg)
    assert len(packed) == 1
    assert packed[0][0].id == "px16-0"


def test_wide_card_colabfold_cuda_late_spike_blocks_premature_floor_release(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")
    now = datetime.utcnow()

    wide_px = SimpleNamespace(
        model_id="protenix",
        mode="predict",
        params={"use_colabfold_cuda": True},
        sequence_length=1746,
        queue_status="running",
        started_at=now - timedelta(seconds=180),
    )
    assert _colabfold_cuda_late_spike_mb(wide_px, "protenix", gpu_capacity_mb=97887) > 9000
    assert _remote_owner_settled_for_live_packing(
        wide_px, "protenix", 28000, gpu_floor_mb=0, now=now, gpu_capacity_mb=97887
    ) is False

    assert _colabfold_cuda_late_spike_mb(wide_px, "protenix", gpu_capacity_mb=16303) == 0

    pt_px = SimpleNamespace(
        model_id="protenix",
        mode="predict",
        params={"runtime_backend": "pytorch"},
        sequence_length=1746,
        queue_status="running",
        started_at=now - timedelta(seconds=180),
    )
    assert _colabfold_cuda_late_spike_mb(pt_px, "protenix", gpu_capacity_mb=97887) == 0
    assert _remote_owner_settled_for_live_packing(
        pt_px, "protenix", 28000, gpu_floor_mb=0, now=now, gpu_capacity_mb=97887
    ) is True

    for model_id, seq_len in (("boltz2", 1905), ("esmfold2", 1750), ("opendde", 1080), ("bioemu2", 393)):
        owner = SimpleNamespace(
            model_id=model_id,
            mode="predict",
            params={"use_colabfold_cuda": True},
            sequence_length=seq_len,
            queue_status="running",
            started_at=now - timedelta(seconds=240),
        )
        assert _remote_owner_settled_for_live_packing(
            owner, model_id, 18000, gpu_floor_mb=0, now=now, gpu_capacity_mb=97887
        ) is False


@pytest.mark.asyncio
async def test_g4_96gb_remote_packing_admits_2x_myosin_protenix_and_blocks_3rd(db_factory, monkeypatch):
    factory, tmp_path = db_factory
    monkeypatch.setattr("paths.get_container_dir", lambda: tmp_path / "no-containers")
    monkeypatch.setattr("paths.get_weights_root", lambda: tmp_path / "no-weights")

    cfg = {
        "global": {
            "enabled": True,
            "target_vram_fill": 0.90,
            "vram_safety_margin_mb": 2048,
            "cooldown_ms": 0,
            "nanopore_vram_fraction": 0.60,
        },
        "overrides": {},
        "concurrency_limits": {},
    }
    monkeypatch.setattr(scheduler, "read_scheduler_config", lambda: cfg)

    tel_state: dict[str, dict[str, Any]] = {}

    async def fake_tel(target):
        return tel_state[str(target.id)]

    monkeypatch.setattr(targets, "remote_target_telemetry", fake_tel)

    est_1411 = estimate_vram("protenix", 1411, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    est_1439 = estimate_vram("protenix", 1439, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    est_1407 = estimate_vram("protenix", 1407, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    est_1746 = estimate_vram("protenix", 1746, {"use_colabfold_cuda": True}, gpu_capacity_mb=97887)
    assert est_1411 >= 34936
    assert est_1439 >= 34582
    assert est_1407 >= 31078
    assert est_1746 >= 33218

    now = datetime.utcnow()
    tid = "colab:g4-96gb"
    async with factory() as s:
        s.add(_make_remote_target(tid, gpu_vram_mb=97887))
        for jid, seq_len, est in (
            ("g4-j1", 1411, est_1411),
            ("g4-j2", 1746, est_1746),
            ("g4-j3", 1439, est_1439),
        ):
            s.add(
                Job(
                    id=jid,
                    name=jid,
                    model_id="protenix",
                    mode="predict",
                    params={"use_colabfold_cuda": True},
                    sequence_length=seq_len,
                    status="queued",
                    queue_status="queued",
                    paused=False,
                    priority=1,
                    vram_estimate_mb=est,
                    execution_target_id=tid,
                    output_dir=str(tmp_path / jid),
                )
            )
        await s.commit()

    tel_state[tid] = _gpu_telemetry(97887, 0, [])

    async with factory() as s:
        j1 = await s.get(Job, "g4-j1")
        t = await s.get(ExecutionTarget, tid)
        a1 = await _reserve_remote_capacity(s, j1, t, vram_estimate_mb=est_1411, gpu_ids=[0])
        assert a1 is not None
        assert a1["admission_snapshot"]["required_per_gpu_mb"] == est_1411
        j1.queue_status = "preparing"
        j1.assigned_gpu = 0
        j1.assigned_gpus = [0]
        j1.remote_attempt_id = "att-g4-j1"
        j1.provenance = {
            "remote_execution_assignment": a1,
            "remote_execution_receipt": {"boot_id": "boot-1", "generation": 0, "continuation_lease_id": None},
        }
        await s.commit()

    async with factory() as s:
        j2 = await s.get(Job, "g4-j2")
        t = await s.get(ExecutionTarget, tid)
        a2 = await _reserve_remote_capacity(s, j2, t, vram_estimate_mb=est_1746, gpu_ids=[0])
        assert a2 is not None
        assert a2["admission_snapshot"]["required_per_gpu_mb"] == est_1746
        j2.queue_status = "running"
        j2.status = "running"
        j2.started_at = now - timedelta(seconds=180)
        j2.assigned_gpu = 0
        j2.assigned_gpus = [0]
        j2.remote_attempt_id = "att-g4-j2"
        j2.provenance = {
            "remote_execution_assignment": a2,
            "remote_execution_receipt": {"boot_id": "boot-1", "generation": 0, "continuation_lease_id": None},
        }
        await s.commit()

    async with factory() as s:
        j3 = await s.get(Job, "g4-j3")
        t = await s.get(ExecutionTarget, tid)
        a3 = await _reserve_remote_capacity(s, j3, t, vram_estimate_mb=est_1439, gpu_ids=[0])
        assert a3 is None
        await s.rollback()

    async with factory() as s:
        j1 = await s.get(Job, "g4-j1")
        j1.queue_status = "running"
        j1.status = "running"
        j1.started_at = now - timedelta(seconds=180)
        await s.commit()

    tel_state[tid] = _gpu_telemetry(
        97887,
        51000,
        [
            {
                "gpu_uuid": "GPU-0", "memory_used_mb": 25000, "job_id": "g4-j1",
                "attempt_id": "att-g4-j1", "execution_target_id": tid,
                "boot_id": "boot-1", "generation": 0, "continuation_lease_id": None,
            },
            {
                "gpu_uuid": "GPU-0", "memory_used_mb": 26000, "job_id": "g4-j2",
                "attempt_id": "att-g4-j2", "execution_target_id": tid,
                "boot_id": "boot-1", "generation": 0, "continuation_lease_id": None,
            },
        ],
    )
    async with factory() as s:
        j3 = await s.get(Job, "g4-j3")
        t = await s.get(ExecutionTarget, tid)
        a3_late = await _reserve_remote_capacity(s, j3, t, vram_estimate_mb=est_1439, gpu_ids=[0])
        assert a3_late is None
        await s.rollback()



@pytest.mark.asyncio
async def test_operator_vram_override_api_and_remote_capacity_admission(tmp_path: Path, monkeypatch):
    """Explicit POST /api/gpu/vram-override/{job_id} lets a queued job override heuristic VRAM admission cleanly."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from database import Base, ExecutionTarget, Job, get_session
    from routers.gpu import router as gpu_router
    from services import gpu_orchestrator as go
    from services.gpu_orchestrator import _reserve_remote_capacity, estimate_vram

    db_path = tmp_path / "vram_override.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    now = datetime.utcnow()
    tid = "colab:g4-override-test"
    big_params = {
        "use_colabfold_cuda_protenix": True,
        "protenix_use_msa": True,
        "msa_provider": "colabfold_api",
        "complex_components": [
            {"id": "A", "type": "protein", "sequence": "M" * 426, "count": 6},
            {"id": "H", "type": "protein", "sequence": "A" * 650, "count": 6},
            {"id": "R", "type": "rna", "sequence": "A" * 138, "count": 6},
            {"id": "X", "type": "dna", "sequence": "T" * 12, "count": 6},
            {"id": "Y", "type": "dna", "sequence": "C" * 17, "count": 6},
            {"id": "AJ", "type": "ion", "ion": "MG", "count": 6},
        ],
    }
    orig_est = estimate_vram("protenix", 426, big_params, mode="complex")
    assert orig_est > 97887

    async with factory() as s:
        s.add(
            ExecutionTarget(
                id=tid,
                provider="colab",
                provider_instance_id="g4-override-test",
                name="colab-g4-test",
                host="g4.example.test",
                port=443,
                username="root",
                remote_root="/opt/biomodstack",
                host_key_sha256="a" * 64,
                state="ready",
                active=True,
                capabilities={"gpu_count": 1, "gpu_vram_mb": 97887},
                provider_metadata={
                    "inventory": {
                        "status": "complete",
                        "present": True,
                        "running": True,
                        "checked_at": now.isoformat(),
                    },
                    "managed_boot_id": "boot-ovr-1",
                },
            )
        )
        s.add(
            Job(
                id="job-9z6z-ovr",
                name="EcDRT3_9Z6Z",
                model_id="protenix",
                mode="complex",
                status="queued",
                queue_status="queued",
                remote_state="waiting_remote_capacity",
                error_message="Waiting for available target placement and resource capacity",
                execution_target_id=tid,
                sequence_length=426,
                vram_estimate_mb=orig_est,
                params=dict(big_params),
                provenance={"source": "unit-test"},
                created_at=now,
            )
        )
        await s.commit()

    tel = _gpu_telemetry(97887, 0, [])

    async def fake_tel(_target):
        return tel

    monkeypatch.setattr("services.remote_execution.targets.remote_target_telemetry", fake_tel)
    monkeypatch.setattr(
        go,
        "read_scheduler_config",
        lambda: {"global": {"target_vram_fill": 0.90, "vram_safety_margin_mb": 2048}, "overrides": {}, "concurrency_limits": {}},
    )

    # 1. Without override, 7,464-token heuristic (119,188 MiB) is refused on 97,887 MiB G4
    async with factory() as s:
        j = await s.get(Job, "job-9z6z-ovr")
        t = await s.get(ExecutionTarget, tid)
        before = await _reserve_remote_capacity(s, j, t, vram_estimate_mb=orig_est, gpu_ids=[0])
        assert before is None
        await s.rollback()

    # 2. Apply explicit override via API
    app = FastAPI()
    app.include_router(gpu_router, prefix="/api/gpu")

    async def override_get_session():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = override_get_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/gpu/vram-override/job-9z6z-ovr",
            json={"vram_mb": 75000, "reason": "PDB 9Z6Z V3 shortPair"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["vram_estimate_mb"] == 75000
        assert body["operator_vram_override_mb"] == 75000

    # 3. Job state updated cleanly without touching scientific params, and remote packer now admits it
    async with factory() as s:
        j = await s.get(Job, "job-9z6z-ovr")
        t = await s.get(ExecutionTarget, tid)
        assert j.params == big_params
        assert j.remote_state == "queued"
        assert j.provenance["operator_vram_override_mb"] == 75000
        assert j.provenance["operator_vram_original_estimate_mb"] == orig_est
        admitted = await _reserve_remote_capacity(s, j, t, vram_estimate_mb=j.vram_estimate_mb, gpu_ids=[0])
        assert admitted is not None
        assert admitted["gpu_indices"] == [0]
        assert admitted["admission_snapshot"]["required_per_gpu_mb"] == 75000
        await s.rollback()

    # 4. Clearing override restores original estimate
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp2 = await client.post("/api/gpu/vram-override/job-9z6z-ovr", json={"vram_mb": None})
        assert resp2.status_code == 200, resp2.text
        assert resp2.json()["vram_estimate_mb"] == orig_est
        assert resp2.json()["operator_vram_override_mb"] is None

    await engine.dispose()
