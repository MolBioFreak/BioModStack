"""Lean Contract B, bounds, symlink-confinement, expired-lease, and two-session SQLite CAS tests for signal comparison."""
from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.sql.dml import Update

from routers import ont_signal_workbench as router_module
from routers.ont_signal_workbench import ComparisonCreate, ComparisonJobResponse, ComparisonPreviewCreate
from services import ont_signal_workbench as service
from services.ont_signal_worker import OntSignalWorker


def _request() -> dict[str, object]:
    return {
        "viewer_session_id": "viewer-1", "expected_viewer_revision": 3,
        "mapping_artifact_id": "mapping-artifact-1", "selected_read_id": "read-1",
        "reference_contig": "plasmid", "reference_start": 10, "reference_end": 40,
        "simulation_settings": {"profile_id": "dna-r10-min", "seed": 7},
        "render_params": {
            "scale": "none", "point_size": 0.5, "fixed_width": False, "base_width": 10,
            "base_limit": 1000, "signal_sample_limit": 100000, "show_samples": True,
            "show_base_colours": True, "remove_signal_outliers": False,
        },
    }


def _comparison_job(*, job_id: str, state: str, attempt: int = 1, predecessor: str | None = None):
    now = datetime.now(UTC).replace(tzinfo=None)
    return service.OntSignalComparisonJob(
        id=job_id, viewer_session_id="viewer-1", viewer_session_revision=3, run_id="run-1", observed_generation=1,
        raw_representation_id="raw-1", mapping_artifact_id="mapping-1", reference_revision_id="reference-1",
        selected_read_id="read-1", reference_contig="plasmid", reference_start=10, reference_end=40,
        simulation_orientation="forward", simulation_settings={"profile_id": "dna-r10-min", "seed": 7},
        sequence_basis="managed_reference", render_params=_request()["render_params"],
        preview_digest="a" * 64, request_fingerprint=(job_id.encode().hex() * 64)[:64],
        attempt_number=attempt, predecessor_job_id=predecessor, state=state, reason_code=f"comparison_{state}",
        resource_snapshot={}, stage_receipts={}, output_manifest={}, created_at=now, updated_at=now,
    )


@pytest.fixture(scope="module")
def _cmp_template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db_path = tmp_path_factory.mktemp("ont_cmp_tpl") / "template.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async def _build():
        async with engine.begin() as conn:
            for model in (service.OntSignalComparisonJob, service.OntSignalComparisonEvent, service.OntSignalComparisonArtifact, service.OntSignalManualReview):
                await conn.run_sync(lambda sync, m=model: m.__table__.create(sync, checkfirst=True))
        await engine.dispose()
    asyncio.run(_build())
    return db_path


@pytest.fixture()
def cmp_factory(_cmp_template_db: Path, tmp_path: Path):
    db_path = tmp_path / "cmp.db"
    shutil.copy2(_cmp_template_db, db_path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield engine, factory
    asyncio.run(engine.dispose())


def test_closed_comparison_request_bounds_and_contract_b_router_projection() -> None:
    req = ComparisonPreviewCreate.model_validate(_request())
    assert req.simulation_settings.seed == 7 and req.simulation_settings.profile_id == "dna-r10-min"
    for bad in ({**_request(), "command": ["squigulator"]}, {**_request(), "simulation_settings": {"profile_id": "dna-r10-min", "seed": 0}}):
        with pytest.raises(ValidationError):
            ComparisonPreviewCreate.model_validate(bad)
    with pytest.raises(ValidationError):
        ComparisonCreate.model_validate({**_request(), "preview_digest": "not-a-digest"})

    narrow = {**_request()["render_params"], "base_limit": 1}
    effective = service.compile_ideal_comparison_settings({"profile_id": "dna-r10-min", "seed": 7}, narrow)
    with pytest.raises(service.OntSignalError, match="effective base limit"):
        service._require_comparison_interval_within_base_limit(10, 40, effective)

    # Contract B quantitative metrics surface on public projection & ComparisonJobResponse
    metrics = {"aligned_events": 42, "pearson_r": 0.9125, "spearman_r": 0.895, "rmse_pa": 3.25, "mad_pa": 2.1, "mean_offset_pa": -0.45, "scale_mode": "medmad", "strand": "+"}
    now = datetime.now(UTC).replace(tzinfo=None)
    compiled = service.compile_ideal_comparison_settings({"profile_id": "dna-r10-min", "seed": 1}, _request()["render_params"])
    sim_settings = {
        **compiled, "compatibility_disposition": "matched_profile",
        "compatibility_evidence": {"disposition": "matched_profile", "evidence": {
            "mapping_profile_molecule_type": "dna", "mapping_profile_basecall_model_id": "dna_r10.4.1_e8.2_400bps_sup@v5.0.0", "mapping_profile_kmer_length": 9,
            "move_source_molecule_type": "dna", "move_source_basecall_model_id": "dna_r10.4.1_e8.2_400bps_sup@v5.0.0", "move_source_runtime_authority": "dorado",
            "raw_sample_rate": 5000, "raw_digitisation": 8192, "raw_range": 1536.6, "run_flow_cell_generation": "R10.4.1", "run_device_class": "MinION",
        }, "missing_authorities": [], "mismatches": []},
    }
    fake_job = SimpleNamespace(
        id="comp-1", viewer_session_id="v1", viewer_session_revision=1, run_id="r1", observed_generation=1,
        raw_representation_id="raw-1", mapping_artifact_id="m1", reference_revision_id="ref-1", selected_read_id="read-1",
        reference_contig="chr1", reference_start=10, reference_end=50, simulation_orientation="forward",
        simulation_settings=sim_settings, sequence_basis="managed_reference", generated_read_id="sim-1",
        render_params=_request()["render_params"], preview_digest="a" * 64, request_fingerprint="b" * 64,
        attempt_number=1, predecessor_job_id=None, state="ready", reason_code="ideal_comparison_ready",
        resource_snapshot={}, stage_receipts={}, output_manifest={"schema": "bms.ont-signal-comparison-manifest.v1", "comparison_metrics": metrics, "artifacts": []},
        failure_code=None, failure_message=None, created_at=now, updated_at=now, completed_at=now,
    )
    public = service._comparison_job_public(fake_job, [])
    validated = ComparisonJobResponse.model_validate(public)
    assert validated.comparison_metrics is not None and validated.comparison_metrics.pearson_r == pytest.approx(0.9125)
    assert validated.comparison_metrics.aligned_events == 42 and validated.comparison_metrics.strand == "+"


@pytest.mark.asyncio
async def test_comparison_expired_leases_and_artifact_symlink_confinement(cmp_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _engine, factory = cmp_factory
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    job = _comparison_job(job_id="job-expiry", state="running")
    job.claim_token, job.lease_expires_at = "claim-1", now
    async with factory() as s:
        s.add(job)
        await s.commit()
    worker = OntSignalWorker(factory, factory)
    for attempt in range(1, 4):
        rec_at = now + timedelta(seconds=attempt)
        await worker._recover_expired_table(service.OntSignalComparisonJob, "state", rec_at)
        async with factory() as s:
            cur = await s.get(service.OntSignalComparisonJob, "job-expiry")
            assert cur.state == ("failed" if attempt == 3 else "requested")
            if attempt < 3:
                cur.state, cur.claim_token, cur.lease_expires_at = "running", f"claim-{attempt + 1}", rec_at
                await s.commit()
    async with factory() as s:
        cur = await s.get(service.OntSignalComparisonJob, "job-expiry")
        assert cur.reason_code == "expired_lease_retry_exhausted" and cur.completed_at == now + timedelta(seconds=3)

    # Artifact download rejects symlinked intermediate directory and resolves confined relative path
    root = tmp_path / "results" / "ont_signal_workbench"
    real = root / "real"
    real.mkdir(parents=True)
    payload = b"<html>governed</html>"
    (real / "comparison.html").write_bytes(payload)
    (root / "alias").symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(service, "get_results_dir", lambda: tmp_path / "results")
    sha = service.hashlib.sha256(payload).hexdigest()
    async with factory() as s:
        s.add_all([_comparison_job(job_id="job-art-sym", state="ready"), _comparison_job(job_id="job-art-ok", state="ready")])
        s.add_all([
            service.OntSignalComparisonArtifact(id="art-sym", comparison_job_id="job-art-sym", kind="comparison_html", authority_class="comparison_derived", managed_relative_path="alias/comparison.html", media_type="text/html", sha256=sha, size_bytes=len(payload), parent_identities={}, validation_receipt={}, created_at=now),
            service.OntSignalComparisonArtifact(id="art-ok", comparison_job_id="job-art-ok", kind="comparison_html", authority_class="comparison_derived", managed_relative_path="real/comparison.html", media_type="text/html", sha256=sha, size_bytes=len(payload), parent_identities={}, validation_receipt={}, created_at=now),
        ])
        await s.commit()
        with pytest.raises(service.OntSignalError, match="symbolic links"):
            await service.resolve_signal_comparison_artifact(s, "job-art-sym", "art-sym")
        resolved, meta = await service.resolve_signal_comparison_artifact(s, "job-art-ok", "art-ok")
        assert resolved == payload and meta["sha256"] == sha


@pytest.mark.asyncio
async def test_two_session_sqlite_cas_for_reviews_create_cancel_claim_race_and_fresh_attempt(cmp_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, factory = cmp_factory
    now = datetime.now(UTC).replace(tzinfo=None)
    async with factory() as s:
        s.add_all([
            _comparison_job(job_id="job-rev", state="ready"),
            service.OntSignalComparisonArtifact(id="art-rev", comparison_job_id="job-rev", kind="comparison_html", authority_class="comparison_derived", managed_relative_path="c/comparison.html", media_type="text/html", sha256="c" * 64, size_bytes=10, parent_identities={}, validation_receipt={}, created_at=now),
            _comparison_job(job_id="job-cancel-race", state="requested"),
            _comparison_job(job_id="job-fresh", state="failed"),
        ])
        await s.commit()

    # 1. Concurrent root reviews: exactly 1 succeeds
    async def _review(note: str):
        async with factory() as s:
            try:
                res = await service.create_signal_comparison_review(s, "job-rev", reviewer_identity="rev", predecessor_review_id=None, review_question="q", required_outcome="record_only", note=note, reviewed_start=10, reviewed_end=40)
                await s.commit()
                return res
            except service.OntSignalError as exc:
                return exc
    outcomes = await asyncio.gather(_review("a"), _review("b"))
    assert sum(isinstance(x, dict) for x in outcomes) == 1 and sum(isinstance(x, service.OntSignalError) for x in outcomes) == 1

    # 2. Cancel loses race to worker claim -> sets cancel_requested_at without terminal event
    class _ClaimWinningSession(AsyncSession):
        injected = False
        async def execute(self, statement, params=None, **kwargs):
            if isinstance(statement, Update) and not self.injected:
                self.injected = True
                async with factory() as comp:
                    await comp.execute(update(service.OntSignalComparisonJob).where(service.OntSignalComparisonJob.id == "job-cancel-race", service.OntSignalComparisonJob.state == "requested").values(state="running", reason_code="worker_claimed", claim_token="claim-1"))
                    await comp.commit()
            return await super().execute(statement, params=params, **kwargs)

    racing = async_sessionmaker(engine, class_=_ClaimWinningSession, expire_on_commit=False)
    async with racing() as s:
        res = await service.cancel_signal_comparison(s, "job-cancel-race")
        await s.commit()
    assert res["state"] == "running"
    async with factory() as s:
        row = await s.get(service.OntSignalComparisonJob, "job-cancel-race")
        assert row is not None and row.cancel_requested_at is not None

    # 3. Concurrent fresh attempts replay one successor
    async def _fresh():
        async with factory() as s:
            r = await service.fresh_signal_comparison_attempt(s, "job-fresh")
            await s.commit()
            return r
    f1, f2 = await asyncio.gather(_fresh(), _fresh())
    assert f1["comparison_job_id"] == f2["comparison_job_id"]
