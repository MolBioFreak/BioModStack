"""Regression tests for R1.13 / C1.13 backend, variant, and build-receipt execution readback."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from database import Base, Design, Job  # noqa: E402
from routers import jobs as jobs_router  # noqa: E402
from services import colabfold_cuda_policy as cf_policy  # noqa: E402
from services import storage_blobs  # noqa: E402
from services.job_readback import (  # noqa: E402
    COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA,
    EXECUTION_READBACK_SCHEMA,
    IMPLEMENTATION_REVISION_UNKNOWN,
    build_preview_execution_readback,
    derive_implementation_revision_from_build_provenance,
    read_job,
)

UPSTREAM_1 = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
CPP_1 = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
PATCHES_1 = [
    {"file": "0001-af3-export.patch", "sha256": "1" * 64},
    {"file": "0002-rfd4p-seed.patch", "sha256": "2" * 64},
]

UPSTREAM_2 = "9999999999999999999999999999999999999999"
CPP_2 = "8888888888888888888888888888888888888888"
PATCHES_2 = [
    {"file": "0001-new-build.patch", "sha256": "a" * 64},
]

SYNTHETIC_CONFIDENCE_KEYS = frozenset({
    "plddt",
    "complex_plddt",
    "plddt_mean",
    "ptm",
    "iptm",
    "pae",
    "ipsae",
    "ipdae",
    "i_pdae",
    "gpde",
    "complex_pde",
    "ranking_score",
    "confidence_score",
})


def _patch_set_sha(patches: list[dict[str, str]]) -> str:
    rows = sorted((p["file"], p["sha256"].lower()) for p in patches)
    payload = "\n".join(f"{digest}  {fname}" for fname, digest in rows) + "\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _make_receipt(
    *,
    upstream: str = UPSTREAM_1,
    cpp: str = CPP_1,
    patches: list[dict[str, str]] | None = None,
    upstream_modified: bool = True,
    include_impl_rev: bool = True,
) -> tuple[dict[str, Any], str]:
    doc: dict[str, Any] = {
        "schema": COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA,
        "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
        "upstream_commit": upstream,
        "cpp_submodule_commit": cpp,
        "upstream_modified": upstream_modified,
        "ports": ["cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p"],
    }
    if upstream_modified:
        use_patches = PATCHES_1 if patches is None else patches
        patch_sha = _patch_set_sha(use_patches)
        doc["bms_patches"] = [dict(p) for p in use_patches]
        doc["bms_patch_set_sha256"] = patch_sha
        expected = f"cf-{upstream[:8]}+cpp-{cpp[:8]}+patch-{patch_sha[:12]}"
    else:
        expected = f"cf-{upstream[:8]}+cpp-{cpp[:8]}+unpatched"
    if include_impl_rev:
        doc["implementation_revision"] = expected
    return doc, expected


def _collect_keys(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.add(str(k).lower())
            found.update(_collect_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            found.update(_collect_keys(item))
    return found


@pytest_asyncio.fixture
async def db_env(tmp_path: Path):
    db_path = tmp_path / "r113_readback.sqlite"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    app = FastAPI()

    async def session_override():
        async with factory() as session:
            yield session

    app.dependency_overrides[jobs_router.get_session] = session_override
    app.include_router(jobs_router.router, prefix="/api/jobs")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        yield factory, client, engine
    await engine.dispose()


@pytest.mark.asyncio
async def test_preview_intent_readback_distinguished_from_execution_observation(db_env) -> None:
    factory, client, _ = db_env

    preview = build_preview_execution_readback(
        model_id="rfd4_proteina",
        mode="design",
        params={"refold_model": "boltz2", "model_version": "rfd4_proteina_v1"},
        stage_decisions=[
            {
                "stage_id": "rfd4_proteina",
                "model_key": "rfd4_proteina",
                "backend": "colabfold_cuda",
                "effective_variant": "rfd4p_default",
                "fallback_reason": None,
            },
            {
                "stage_id": "refold",
                "model_key": "boltz2",
                "backend": "pytorch",
                "effective_variant": "boltz2_pytorch",
                "fallback_reason": "unsupported_ligand_or_template",
            },
        ],
    )
    assert preview["schema"] == EXECUTION_READBACK_SCHEMA
    assert preview["evidence_kind"] == "preview_intent"
    assert preview["is_preview"] is True
    assert preview["implementation_revision"] is None
    assert preview["build_receipt"]["status"] == "pending"
    assert preview["has_mixed_backends"] is True
    assert preview["backends"] == ["colabfold_cuda", "pytorch"]
    assert [s["stage_id"] for s in preview["stages"]] == ["rfd4_proteina", "refold"]
    assert preview["stages"][0]["planned_backend"] == "colabfold_cuda"
    assert preview["stages"][0]["observation_kind"] == "preview_intent"
    assert preview["stages"][0]["implementation_revision"] is None
    assert preview["stages"][1]["backend"] == "pytorch"
    assert any(d["code"] == "unsupported_ligand_or_template" for d in preview["deviations"])

    async with factory() as session:
        session.add(
            Job(
                id="preview-job-1",
                name="Queued Protenix Preview",
                model_id="protenix",
                mode="predict",
                status="queued",
                params={
                    "model_version": "protenix_v1",
                    "execution_plan_approval": {
                        "colabfold_cuda_stage_decisions": [
                            {
                                "stage_id": "protenix",
                                "model_key": "protenix",
                                "backend": "colabfold_cuda",
                                "effective_variant": "protenix_cf_af3",
                                "fallback_reason": None,
                            }
                        ]
                    },
                },
                provenance={},
                created_at=datetime(2026, 12, 12, 1, 0, 0),
            )
        )
        await session.commit()

    resp = await client.get("/api/jobs/preview-job-1")
    assert resp.status_code == 200
    rb = resp.json()["provenance"]["execution_readback"]
    assert rb["evidence_kind"] == "preview_intent"
    assert rb["is_preview"] is True
    assert rb["implementation_revision"] is None
    assert rb["build_receipt"]["status"] == "pending"
    assert rb["stages"][0]["backend"] == "colabfold_cuda"
    assert rb["stages"][0]["effective_variant"] == "protenix_cf_af3"
    assert rb["stages"][0]["observation_kind"] == "preview_intent"


@pytest.mark.asyncio
async def test_completed_colabfold_cuda_readback_immutable_across_build_switches_and_zero_writes(
    db_env,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, client, engine = db_env
    receipt_1, expected_rev_1 = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1)
    receipt_2, expected_rev_2 = _make_receipt(upstream=UPSTREAM_2, cpp=CPP_2, patches=PATCHES_2)
    assert expected_rev_1 != expected_rev_2

    # Point Tier-2 blob store to isolated tmp_path for Job B.
    data_root = tmp_path / "data_root"
    monkeypatch.setenv("BMS_DATA_ROOT", str(data_root))
    monkeypatch.setenv("DATA_DIR", str(data_root))
    blob_pub_ref = storage_blobs.store_blob_json(
        {
            "runtime_backend": "colabfold_cuda",
            "producer_dialect": "colabfold_cuda_af3_v1",
            "model_version": "opendde_v2",
            "effective_variant": "opendde_v2_cf_af3",
            "implementation_revision": expected_rev_1,
            "build_provenance": receipt_1,
            "candidates": [{"id": "cand-b"}],
        },
        data_dir=data_root,
    )

    async with factory() as session:
        session.add_all([
            Job(
                id="cf-job-inline",
                name="Completed OpenDDE Inline Receipt",
                model_id="opendde",
                mode="predict",
                status="completed",
                params={"model_version": "opendde_v2"},
                provenance={
                    "core_protein_candidate_publication": {
                        "runtime_backend": "colabfold_cuda",
                        "producer_dialect": "colabfold_cuda_af3_v1",
                        "model_version": "opendde_v2",
                        "effective_variant": "opendde_v2_cf_af3",
                        "implementation_revision": expected_rev_1,
                        "build_provenance": receipt_1,
                    }
                },
                created_at=datetime(2026, 12, 12, 2, 0, 0),
            ),
            Job(
                id="cf-job-blob",
                name="Completed OpenDDE Blob Receipt",
                model_id="opendde",
                mode="predict",
                status="completed",
                params={"model_version": "opendde_v2"},
                provenance={"core_protein_candidate_publication": blob_pub_ref},
                created_at=datetime(2026, 12, 12, 2, 1, 0),
            ),
            Job(
                id="cf-job-design-receipt",
                name="Completed ESMFold2 Design Receipt",
                model_id="esmfold2",
                mode="predict",
                status="completed",
                params={"esmfold2_variant": "esmfold2_1_fast"},
                provenance={},
                created_at=datetime(2026, 12, 12, 2, 2, 0),
            ),
            Design(
                id="cf-design-1",
                job_id="cf-job-design-receipt",
                name="esm_cand_1",
                pdb_path="esm_cand_1.cif",
                provenance={
                    "native_producer": {
                        "runtime_backend": "colabfold_cuda",
                        "producer_method": "esmfold2",
                        "model_version": "esmfold2_v2.1",
                        "effective_variant": "esmfold2_1_fast",
                        "implementation_revision": expected_rev_1,
                        "build_provenance": receipt_1,
                    }
                },
                created_at=datetime(2026, 12, 12, 2, 2, 30),
            ),
        ])
        await session.commit()

    # Switch live installed build on host to Build #2 BEFORE reading historical jobs.
    live_receipt_path = tmp_path / "LIVE_BUILD_PROVENANCE.json"
    live_receipt_path.write_text(json.dumps(receipt_2, indent=2), encoding="utf-8")
    monkeypatch.setenv("BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH", str(live_receipt_path))
    monkeypatch.setattr(cf_policy, "COLABFOLD_CUDA_COMMIT", UPSTREAM_2, raising=False)
    monkeypatch.setattr(
        cf_policy,
        "COLABFOLD_CUDA_PATCH_SET_SHA256",
        receipt_2["bms_patch_set_sha256"],
        raising=False,
    )

    # Track SQL writes and confirm read_job performs ZERO mutations.
    writes: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _count_writes(_conn, _cursor, statement, _params, _ctx, _many):
        verb = statement.lstrip().split(None, 1)[0].upper() if statement.strip() else ""
        if verb in {"INSERT", "UPDATE", "DELETE"}:
            writes.append(statement)

    for job_id, expected_model_ver in (
        ("cf-job-inline", "opendde_v2"),
        ("cf-job-blob", "opendde_v2"),
        ("cf-job-design-receipt", "esmfold2_v2.1"),
    ):
        resp = await client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        rb = resp.json()["provenance"]["execution_readback"]
        assert rb["schema"] == EXECUTION_READBACK_SCHEMA
        assert rb["evidence_kind"] == "execution_observation"
        assert rb["is_preview"] is False
        assert rb["implementation_revision"] == expected_rev_1
        assert rb["implementation_revision"] != expected_rev_2
        assert rb["model_version"] == expected_model_ver
        assert rb["model_version"] != rb["implementation_revision"]
        assert rb["build_receipt"]["status"] == "verified"
        assert rb["build_receipt"]["upstream_commit"] == UPSTREAM_1
        assert rb["build_receipt"]["cpp_submodule_commit"] == CPP_1
        assert rb["build_receipt"]["patch_set_sha256"] == receipt_1["bms_patch_set_sha256"]
        assert rb["backends"] == ["colabfold_cuda"]

    assert writes == [], f"read_job must be strictly read-only, saw SQL writes: {writes}"


@pytest.mark.asyncio
async def test_mixed_backend_multistage_job_preserves_per_stage_isolation(db_env) -> None:
    factory, client, _ = db_env
    receipt_1, expected_rev_1 = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1)

    async with factory() as session:
        session.add(
            Job(
                id="mixed-rfd4-1",
                name="RFD4 Mixed Backends",
                model_id="rfd4_proteina",
                mode="design",
                status="completed",
                params={
                    "execution_plan_approval": {
                        "colabfold_cuda_stage_decisions": [
                            {
                                "stage_id": "rfd4_proteina",
                                "model_key": "rfd4_proteina",
                                "backend": "colabfold_cuda",
                                "effective_variant": "rfd4p_default",
                                "fallback_reason": None,
                            },
                            {
                                "stage_id": "refold",
                                "model_key": "boltz2",
                                "backend": "pytorch",
                                "effective_variant": "boltz2_pytorch",
                                "fallback_reason": "unsupported_ligand_or_template",
                            },
                        ]
                    }
                },
                provenance={
                    "stage_receipts": [
                        {
                            "stage_id": "rfd4_proteina",
                            "model_key": "rfd4_proteina",
                            "runtime_backend": "colabfold_cuda",
                            "model_version": "rfd4_proteina_v1",
                            "effective_variant": "rfd4p_default",
                            "implementation_revision": expected_rev_1,
                            "build_provenance": receipt_1,
                            "status": "completed",
                        },
                        {
                            "stage_id": "refold",
                            "model_key": "boltz2",
                            "runtime_backend": "pytorch",
                            "model_version": "boltz2_2.2",
                            "effective_variant": "boltz2_pytorch",
                            "fallback_reason": "unsupported_ligand_or_template",
                            "status": "completed",
                        },
                    ]
                },
                created_at=datetime(2026, 12, 12, 3, 0, 0),
            )
        )
        await session.commit()

    resp = await client.get("/api/jobs/mixed-rfd4-1")
    assert resp.status_code == 200
    rb = resp.json()["provenance"]["execution_readback"]
    assert rb["evidence_kind"] == "execution_observation"
    assert rb["has_mixed_backends"] is True
    assert rb["backends"] == ["colabfold_cuda", "pytorch"]
    by_stage = {s["stage_id"]: s for s in rb["stages"]}
    assert by_stage["rfd4_proteina"]["backend"] == "colabfold_cuda"
    assert by_stage["rfd4_proteina"]["effective_variant"] == "rfd4p_default"
    assert by_stage["rfd4_proteina"]["implementation_revision"] == expected_rev_1
    assert by_stage["rfd4_proteina"]["model_version"] == "rfd4_proteina_v1"

    assert by_stage["refold"]["backend"] == "pytorch"
    assert by_stage["refold"]["effective_variant"] == "boltz2_pytorch"
    assert by_stage["refold"]["implementation_revision"] != expected_rev_1
    assert any(d["code"] == "unsupported_ligand_or_template" and d["stage_id"] == "refold" for d in rb["deviations"])


@pytest.mark.asyncio
async def test_partial_observation_cases_boltz2_rfd4_optional_failure_and_plan_drift(db_env) -> None:
    factory, client, _ = db_env
    receipt_1, expected_rev_1 = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1)

    async with factory() as session:
        session.add_all([
            # Case A: Boltz-2 incomplete sample accounting
            Job(
                id="partial-boltz2",
                name="Partial Boltz2 Accounting",
                model_id="boltz2",
                mode="predict",
                status="completed",
                params={"diffusion_samples": 5},
                provenance={
                    "core_protein_candidate_publication": {
                        "runtime_backend": "colabfold_cuda",
                        "model_version": "boltz2_v2",
                        "effective_variant": "boltz2_cf_af3",
                        "implementation_revision": expected_rev_1,
                        "build_provenance": receipt_1,
                    },
                    "boltz2_sample_accounting": {
                        "requested_samples": 5,
                        "ingested_samples": 3,
                        "missing_samples": [3, 4],
                        "duplicate_samples": [1],
                        "extra_samples": [9],
                        "complete": False,
                    },
                },
                created_at=datetime(2026, 12, 12, 4, 0, 0),
            ),
            # Case B: RFD4 generator succeeded, optional refold failed
            Job(
                id="partial-rfd4-refold-fail",
                name="RFD4 Partial Optional Refold Failure",
                model_id="rfd4_proteina",
                mode="design",
                status="completed",
                params={},
                provenance={
                    "stage_receipts": [
                        {
                            "stage_id": "rfd4_proteina",
                            "model_key": "rfd4_proteina",
                            "runtime_backend": "colabfold_cuda",
                            "effective_variant": "rfd4p_default",
                            "implementation_revision": expected_rev_1,
                            "build_provenance": receipt_1,
                            "status": "completed",
                        },
                        {
                            "stage_id": "refold",
                            "model_key": "boltz2",
                            "runtime_backend": "pytorch",
                            "status": "failed",
                            "optional": True,
                            "error": "OOM during optional refold",
                        },
                    ]
                },
                created_at=datetime(2026, 12, 12, 4, 1, 0),
            ),
            # Case C: Planned colabfold_cuda/fast deviated to observed pytorch/standard
            Job(
                id="partial-drift-esm",
                name="ESMFold2 Planned vs Observed Deviation",
                model_id="esmfold2",
                mode="predict",
                status="completed",
                params={
                    "execution_plan_approval": {
                        "colabfold_cuda_stage_decisions": [
                            {
                                "stage_id": "esmfold2",
                                "model_key": "esmfold2",
                                "backend": "colabfold_cuda",
                                "effective_variant": "esmfold2_1_fast",
                            }
                        ]
                    }
                },
                provenance={
                    "core_protein_candidate_publication": {
                        "runtime_backend": "pytorch",
                        "model_version": "esmfold2_v2.1",
                        "effective_variant": "esmfold2_1",
                    }
                },
                created_at=datetime(2026, 12, 12, 4, 2, 0),
            ),
        ])
        await session.commit()

    rb_a = (await client.get("/api/jobs/partial-boltz2")).json()["provenance"]["execution_readback"]
    assert rb_a["evidence_kind"] == "partial_observation"
    acc_summary = rb_a["available_evidence"]["sample_accounting_summary"]
    assert rb_a["available_evidence"]["has_sample_accounting"] is True
    assert acc_summary["expected_sample_count"] == 5
    assert acc_summary["observed_sample_count"] == 3
    assert acc_summary["missing_count"] == 2
    assert acc_summary["duplicate_count"] == 1
    assert acc_summary["extra_count"] == 1
    assert acc_summary["complete"] is False
    acc_codes = {d["code"] for d in rb_a["deviations"]}
    assert {"boltz2_missing_samples", "boltz2_duplicate_occurrences", "boltz2_extra_samples"} <= acc_codes

    rb_b = (await client.get("/api/jobs/partial-rfd4-refold-fail")).json()["provenance"]["execution_readback"]
    assert rb_b["evidence_kind"] == "partial_observation"
    assert any(d["code"] == "stage_failed" and d["stage_id"] == "refold" for d in rb_b["deviations"])

    rb_c = (await client.get("/api/jobs/partial-drift-esm")).json()["provenance"]["execution_readback"]
    assert rb_c["evidence_kind"] == "partial_observation"
    codes_c = {d["code"] for d in rb_c["deviations"]}
    assert "backend_deviation" in codes_c
    assert "variant_deviation" in codes_c


@pytest.mark.asyncio
async def test_legacy_stale_and_tampered_records_return_unknown_and_never_consult_live_install(
    db_env,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, client, _ = db_env
    live_receipt, live_rev = _make_receipt(upstream=UPSTREAM_2, cpp=CPP_2, patches=PATCHES_2)
    live_path = tmp_path / "LIVE_BUILD_PROVENANCE.json"
    live_path.write_text(json.dumps(live_receipt, indent=2), encoding="utf-8")
    monkeypatch.setenv("BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH", str(live_path))
    monkeypatch.setattr(cf_policy, "COLABFOLD_CUDA_COMMIT", UPSTREAM_2, raising=False)

    # Tampered receipt: patch sha256 does not match bms_patch_set_sha256.
    tampered_receipt, _ = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1, include_impl_rev=False)
    tampered_receipt["bms_patches"][0]["sha256"] = "0" * 64

    # Unpatched receipt illegally listing patches.
    bad_unpatched, _ = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, upstream_modified=False, include_impl_rev=False)
    bad_unpatched["bms_patches"] = [dict(p) for p in PATCHES_1]

    # Missing cpp_submodule_commit.
    no_cpp, _ = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1, include_impl_rev=False)
    no_cpp.pop("cpp_submodule_commit")

    # Valid receipt whose record-level implementation_revision contradicts it.
    valid_receipt, valid_rev = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1)

    # Direct unit checks on derive_implementation_revision_from_build_provenance
    assert derive_implementation_revision_from_build_provenance(None)[0] == IMPLEMENTATION_REVISION_UNKNOWN
    assert derive_implementation_revision_from_build_provenance(tampered_receipt)[0] == IMPLEMENTATION_REVISION_UNKNOWN
    assert derive_implementation_revision_from_build_provenance(bad_unpatched)[0] == IMPLEMENTATION_REVISION_UNKNOWN
    assert derive_implementation_revision_from_build_provenance(no_cpp)[0] == IMPLEMENTATION_REVISION_UNKNOWN
    unpatched_ok, expected_unpatched = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, upstream_modified=False)
    assert derive_implementation_revision_from_build_provenance(unpatched_ok)[0] == expected_unpatched

    cases = [
        ("legacy-no-receipt", {"core_protein_candidate_publication": {"runtime_backend": "colabfold_cuda", "model_version": "protenix_v1"}}),
        ("legacy-stale-bms-v2", {"core_protein_candidate_publication": {"runtime_backend": "colabfold_cuda", "implementation_revision": "b3b5187e-bms-v2"}}),
        ("legacy-bare-commit", {"core_protein_candidate_publication": {"runtime_backend": "colabfold_cuda", "implementation_revision": UPSTREAM_1}}),
        ("legacy-tampered-patches", {"core_protein_candidate_publication": {"runtime_backend": "colabfold_cuda", "build_provenance": tampered_receipt}}),
        ("legacy-bad-unpatched", {"core_protein_candidate_publication": {"runtime_backend": "colabfold_cuda", "build_provenance": bad_unpatched}}),
        ("legacy-disagreeing-label", {"core_protein_candidate_publication": {"runtime_backend": "colabfold_cuda", "implementation_revision": "cf-00000000+cpp-00000000+unpatched", "build_provenance": valid_receipt}}),
    ]

    async with factory() as session:
        for idx, (job_id, prov) in enumerate(cases):
            session.add(
                Job(
                    id=job_id,
                    name=f"Legacy Case {job_id}",
                    model_id="protenix",
                    mode="predict",
                    status="completed",
                    params={},
                    provenance=prov,
                    created_at=datetime(2026, 12, 12, 5, idx, 0),
                )
            )
        await session.commit()

    for job_id, _ in cases:
        resp = await client.get(f"/api/jobs/{job_id}")
        assert resp.status_code == 200
        rb = resp.json()["provenance"]["execution_readback"]
        assert rb["implementation_revision"] == IMPLEMENTATION_REVISION_UNKNOWN, (job_id, rb)
        assert rb["implementation_revision"] != live_rev
        assert rb["implementation_revision"] != valid_rev
        assert rb["build_receipt"]["status"] in {"unknown", "unverified"}


@pytest.mark.asyncio
async def test_negative_invariants_no_logs_no_synthetic_confidence_and_nav_projection_untouched(
    db_env,
) -> None:
    factory, client, _ = db_env
    receipt_1, expected_rev_1 = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1)
    orig_prov = {
        "core_protein_candidate_publication": {
            "runtime_backend": "colabfold_cuda",
            "model_version": "protenix_v1",
            "effective_variant": "protenix_cf_af3",
            "implementation_revision": expected_rev_1,
            "build_provenance": receipt_1,
        }
    }

    async with factory() as session:
        session.add(
            Job(
                id="neg-inv-job",
                name="Negative Invariant Check",
                model_id="protenix",
                mode="predict",
                status="completed",
                params={},
                provenance=orig_prov,
                created_at=datetime(2026, 12, 12, 6, 0, 0),
            )
        )
        session.add(
            Design(
                id="neg-inv-design",
                job_id="neg-inv-job",
                name="cand_1",
                pdb_path="cand_1.cif",
                created_at=datetime(2026, 12, 12, 6, 0, 5),
            )
        )
        await session.commit()

    # Full readback attaches execution_readback with zero synthetic confidence and zero log links.
    full_resp = await client.get("/api/jobs/neg-inv-job")
    assert full_resp.status_code == 200
    rb = full_resp.json()["provenance"]["execution_readback"]

    all_keys = _collect_keys(rb)
    assert all_keys.isdisjoint(SYNTHETIC_CONFIDENCE_KEYS), f"Unexpected confidence keys: {all_keys & SYNTHETIC_CONFIDENCE_KEYS}"

    links = rb["available_evidence"]["links"]
    assert len(links) >= 2
    for link in links:
        href = str(link["href"]).lower()
        label = str(link["label"]).lower()
        kind = str(link["rel"]).lower()
        for forbidden in ("/logs", "stdout", "stderr", ".log", "log_viewer"):
            assert forbidden not in href, link
            assert forbidden not in label, link
            assert forbidden not in kind, link

    # Direct read_job returns identical readback without mutating Job.provenance in DB.
    async with factory() as session:
        projected = await read_job(session, "neg-inv-job")
        assert projected is not None
        assert projected.provenance["execution_readback"]["implementation_revision"] == expected_rev_1

    # binder_navigation projection remains strictly untouched.
    nav_resp = await client.get("/api/jobs/neg-inv-job", params={"projection": "binder_navigation"})
    assert nav_resp.status_code == 200
    assert "execution_readback" not in (nav_resp.json().get("provenance") or {})


@pytest.mark.asyncio
async def test_multiple_distinct_verified_revisions_report_mixed_and_zero_path_exists_calls(
    db_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, client, _ = db_env
    receipt_1, rev_1 = _make_receipt(upstream=UPSTREAM_1, cpp=CPP_1, patches=PATCHES_1)
    receipt_2, rev_2 = _make_receipt(upstream=UPSTREAM_2, cpp=CPP_2, patches=PATCHES_2)

    async with factory() as session:
        session.add(
            Job(
                id="mixed-revs-job",
                name="Multi-stage Distinct Verified Revisions",
                model_id="rfd4_proteina",
                mode="design",
                status="completed",
                params={},
                provenance={
                    "stage_receipts": [
                        {
                            "stage_id": "rfd4_proteina",
                            "model_key": "rfd4_proteina",
                            "runtime_backend": "colabfold_cuda",
                            "effective_variant": "rfd4p_default",
                            "implementation_revision": rev_1,
                            "build_provenance": receipt_1,
                            "status": "completed",
                        },
                        {
                            "stage_id": "refold",
                            "model_key": "boltz2",
                            "runtime_backend": "colabfold_cuda",
                            "effective_variant": "boltz2_cf_af3",
                            "implementation_revision": rev_2,
                            "build_provenance": receipt_2,
                            "status": "completed",
                        },
                    ]
                },
                created_at=datetime(2026, 12, 12, 7, 0, 0),
            )
        )
        await session.commit()

    exists_calls = 0
    orig_exists = Path.exists

    def _counting_exists(self: Path) -> bool:
        nonlocal exists_calls
        exists_calls += 1
        return orig_exists(self)

    monkeypatch.setattr(Path, "exists", _counting_exists)

    resp = await client.get("/api/jobs/mixed-revs-job")
    assert resp.status_code == 200
    assert exists_calls == 0, f"Completed inline readback must not touch filesystem (Path.exists called {exists_calls}x)"
    rb = resp.json()["provenance"]["execution_readback"]
    assert rb["evidence_kind"] == "execution_observation"
    assert rb["implementation_revision"] == "mixed"
    assert rb["build_receipt"]["status"] == "verified"
    assert rb["build_receipt"]["revisions"] == [rev_1, rev_2]
    assert rb["build_receipt"]["label"] == f"{rev_1} / {rev_2}"


@pytest.mark.asyncio
async def test_pointer_only_primary_publication_still_queries_design_native_producer_receipt(
    db_env,
) -> None:
    """Real ingested Protenix/OpenDDE jobs store pointer-only primary publication lists on Job.provenance
    while storing the actual colabfold_cuda build receipt on Design.provenance[native_producer]."""
    session_factory, client, _ = db_env
    upstream = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
    cpp = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
    patch_sha = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
    expected_rev = f"cf-{upstream[:8]}+cpp-{cpp[:8]}+patch-{patch_sha[:12]}"

    async with session_factory() as session:
        session.add(
            Job(
                id="protenix-pointer-pub-job",
                name="R113 Live Pointer Pub",
                model_id="protenix",
                mode="predict",
                status="completed",
                queue_status="completed",
                params={"sequence": "MQIFVKTLTG"},
                provenance={
                    "protenix_primary_publication": [
                        {
                            "producer_manifest": {"path": "/tmp/producer_candidates.json", "sha256": "a" * 64},
                            "publication": {"path": "/tmp/publication.json", "sha256": "b" * 64},
                        }
                    ],
                },
                created_at=datetime(2026, 12, 12, 7, 26, 51),
            )
        )
        session.add(
            Design(
                id="protenix-pointer-pub-design-1",
                job_id="protenix-pointer-pub-job",
                name="ubq_sample_0",
                pdb_path="bms_results/ubq_sample_0.cif",
                producer_model_id="protenix",
                provenance={
                    "native_producer": {
                        "runtime_backend": "colabfold_cuda",
                        "producer_dialect": "colabfold_cuda_af3_v1",
                        "producer_method": "protenix",
                        "implementation_revision": expected_rev,
                        "producer_runtime_commit": upstream,
                        "producer_cpp_commit": cpp,
                        "producer_patch_set_sha256": patch_sha,
                        "build_provenance_sha256": "87b2fc1f50691f57d64235b7e8930a8ecb6df54e3d5dada316c42912e9b9acb1",
                    }
                },
            )
        )
        await session.commit()

    resp = await client.get("/api/jobs/protenix-pointer-pub-job")
    assert resp.status_code == 200
    rb = resp.json()["provenance"]["execution_readback"] 
    assert rb["evidence_kind"] == "execution_observation"
    assert rb["label_basis"] == "worker_receipt"
    assert rb["backends"] == ["colabfold_cuda"] 
    assert rb["implementation_revision"] == expected_rev
    assert rb["build_receipt"]["status"] == "verified"


@pytest.mark.asyncio
async def test_multistage_complex_readback_matches_known_inference_stage_from_design_provenance(
    db_env,
) -> None:
    """Multi-stage complex jobs (e.g. PrepProtenixComplex + ProtenixFromComplex) without persisted
    stage_decisions must still map ProtenixFromComplex to model_key=protenix so Design.provenance matches."""
    session_factory, client, _ = db_env
    async with session_factory() as session:
        session.add(
            Job(
                id="protenix-complex-legacy-job",
                name="Complex Legacy CF",
                model_id="protenix",
                mode="complex",
                status="completed",
                queue_status="completed",
                params={"complex_components": []},
                provenance={
                    "execution_plan_approval": {
                        "plan": {
                            "metadata": {
                                "static_components": [
                                    {"component_key": "PrepProtenixComplex"},
                                    {"component_key": "ProtenixFromComplex"},
                                ]
                            }
                        }
                    },
                    "protenix_primary_publication": [
                        {
                            "producer_manifest": {"path": "/tmp/c.json", "sha256": "c" * 64},
                            "publication": {"path": "/tmp/p.json", "sha256": "d" * 64},
                        }
                    ],
                },
                created_at=datetime(2026, 12, 11, 8, 16, 26),
            )
        )
        session.add(
            Design(
                id="protenix-complex-legacy-design-1",
                job_id="protenix-complex-legacy-job",
                name="complex_sample_0",
                pdb_path="bms_results/complex_sample_0.cif",
                producer_model_id="protenix",
                provenance={
                    "native_producer": {
                        "producer_dialect": "colabfold_cuda_af3_v1",
                        "producer_method": "protenix",
                    }
                },
            )
        )
        await session.commit()

    resp = await client.get("/api/jobs/protenix-complex-legacy-job")
    assert resp.status_code == 200
    rb = resp.json()["provenance"]["execution_readback"]
    by_stage = {s["stage_id"]: s for s in rb["stages"]}
    assert by_stage["ProtenixFromComplex"]["model_key"] == "protenix"
    assert by_stage["ProtenixFromComplex"]["backend"] == "colabfold_cuda"
    assert by_stage["ProtenixFromComplex"]["build_receipt_status"] == "unknown"
    assert "colabfold_cuda" in rb["backends"]
