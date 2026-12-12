"""Regression tests for R1.17 colabfold_cuda build/asset closure and R1.13 build-receipt labels."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
API_DIR = REPO_ROOT / "platform" / "api"
for _p in (str(API_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import write_structure_producer_manifest as wspm  # noqa: E402
from services import colabfold_cuda_policy as cf_policy  # noqa: E402

DEF_PATH = REPO_ROOT / "apptainer" / "colabfold_cuda.def"
PATCH_DIR = REPO_ROOT / "apptainer" / "patches" / "colabfold_cuda"
EXPECTED_UPSTREAM = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
EXPECTED_CPP = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
EXPECTED_PATCH_SET_SHA256 = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
EXPECTED_IMPL_REV = "cf-b3b5187e+cpp-f7a6a02f+patch-b0beef8af34d"
EXPECTED_STEERING_SHA256 = "834b6b89cb2765102a3105ed189fbb1435eeafee6a47c7310b3ee5aff03efc64"


def _sample_patches() -> list[dict[str, str]]:
    return [
        {"file": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(PATCH_DIR.glob("*.patch"))
    ]


def _sample_provenance(
    *,
    upstream_commit: str = EXPECTED_UPSTREAM,
    cpp_commit: str = EXPECTED_CPP,
    upstream_modified: bool = True,
    patch_set_sha256: str | None = EXPECTED_PATCH_SET_SHA256,
    bms_patches: list[dict[str, str]] | None = None,
    include_impl_rev: bool = True,
) -> dict:
    doc: dict = {
        "schema": wspm.COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA,
        "upstream_repo": "https://github.com/sokrypton/colabfold-cuda",
        "upstream_commit": upstream_commit,
        "cpp_submodule_commit": cpp_commit,
        "upstream_modified": upstream_modified,
        "ports": ["cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p"],
    }
    if upstream_modified:
        if patch_set_sha256 is not None:
            doc["bms_patch_set_sha256"] = patch_set_sha256
        if bms_patches is not None:
            doc["bms_patches"] = bms_patches
        if include_impl_rev and patch_set_sha256:
            doc["implementation_revision"] = (
                f"cf-{upstream_commit[:8]}+cpp-{cpp_commit[:8]}+patch-{patch_set_sha256[:12]}"
            )
    elif include_impl_rev:
        doc["implementation_revision"] = f"cf-{upstream_commit[:8]}+cpp-{cpp_commit[:8]}+unpatched"
    return doc


def _parse_labels_section(def_text: str) -> dict[str, str]:
    marker = "%labels\n"
    idx = def_text.rfind(marker)
    assert idx != -1, "Missing %labels section in colabfold_cuda.def"
    labels: dict[str, str] = {}
    for raw_line in def_text[idx + len(marker):].splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, value = line.split(None, 1)
        labels[key] = value
    return labels


def _extract_fetch_stage_source(def_text: str) -> str:
    start_marker = "cat > /opt/colabfold-cuda/bin/bms-cf-fetch-stage <<'BMS_STAGE_EOF'\n"
    end_marker = "\nBMS_STAGE_EOF\n"
    start = def_text.index(start_marker) + len(start_marker)
    end = def_text.index(end_marker, start)
    return def_text[start:end]


def test_patch_set_on_disk_matches_pinned_sha256_recipe_and_policy() -> None:
    def_text = DEF_PATH.read_text(encoding="utf-8")
    patches = _sample_patches()
    assert len(patches) == 6
    computed = wspm.compute_colabfold_cuda_patch_set_sha256(patches)
    assert computed == EXPECTED_PATCH_SET_SHA256
    assert cf_policy.COLABFOLD_CUDA_PATCH_SET_SHA256 == EXPECTED_PATCH_SET_SHA256
    assert cf_policy.COLABFOLD_CUDA_COMMIT == EXPECTED_UPSTREAM
    assert wspm.COLABFOLD_CUDA_COMMIT == EXPECTED_UPSTREAM
    assert f'UPSTREAM_COMMIT="{EXPECTED_UPSTREAM}"' in def_text
    assert f'EXPECTED_CPP_COMMIT="{EXPECTED_CPP}"' in def_text
    assert EXPECTED_PATCH_SET_SHA256 in def_text

    for entry in patches:
        fname = entry["file"]
        digest = entry["sha256"]
        assert f"apptainer/patches/colabfold_cuda/{fname} /opt/bms-patches/{fname}" in def_text
        assert digest in def_text
        assert f'git -C /build/colabfold-cuda apply --check "/opt/bms-patches/{fname}"' in def_text
        assert f'git -C /build/colabfold-cuda apply --reverse --check "/opt/bms-patches/{fname}"' in def_text


def test_colabfold_cuda_def_has_no_stale_bms_v2_and_derives_immutable_labels() -> None:
    def_text = DEF_PATH.read_text(encoding="utf-8")
    assert "bms-v2" not in def_text, "Stale bms-v2 label must not remain in colabfold_cuda.def"

    labels = _parse_labels_section(def_text)
    assert labels["Version"] == EXPECTED_IMPL_REV
    assert labels["ImplementationRevision"] == EXPECTED_IMPL_REV
    assert labels["UpstreamCommit"] == EXPECTED_UPSTREAM
    assert labels["CppSubmoduleCommit"] == EXPECTED_CPP
    assert labels["PatchSetSha256"] == EXPECTED_PATCH_SET_SHA256

    assert "APPTAINER_LABELS" in def_text
    assert "implementation_revision" in def_text
    assert "/.singularity.d/labels.json" in def_text
    assert 'patch_dir = Path("/opt/bms-patches")' in def_text


def test_colabfold_cuda_def_executable_asset_and_python_closure_for_all_six_keys(tmp_path: Path) -> None:
    def_text = DEF_PATH.read_text(encoding="utf-8")

    py_blocks = re.findall(r"python3 - <<'PY'.*?\n(.*?)\nPY\n", def_text, re.S)
    assert len(py_blocks) == 3
    for blk in py_blocks:
        ast.parse(blk)

    stage_src = _extract_fetch_stage_source(def_text)
    ast.parse(stage_src)

    for binary in ("cf-af3", "cf-ef2", "cf-bioemu2", "cf-rfd4p", "featurise", "rfd4p-featurise"):
        assert binary in def_text
    for alias in (
        "af3-featurise",
        "ef2-featurise",
        "bioemu2-featurise",
        "fetch-weights",
        "chem-probe",
        "resolve-templates",
        "msa-search",
    ):
        assert alias in def_text
    assert "python3-biopython" in def_text
    assert "python3-jsonschema" in def_text
    assert "import Bio.PDB" in def_text
    assert "import jsonschema" in def_text
    assert "Draft202012Validator" in def_text
    assert "stereo_chemistry.7846769.yaml" in def_text
    assert EXPECTED_STEERING_SHA256 in def_text
    assert "BMS_CF_BIOEMU2_STEERING_TABLE" in def_text
    assert "BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH" in def_text

    ns: dict = {"__name__": "bms_cf_fetch_stage_test"}
    exec(compile(stage_src, "bms-cf-fetch-stage", "exec"), ns)
    assert set(ns["MODEL_SPECS"].keys()) == set(cf_policy.WEIGHT_MARKERS.keys())

    seen_cmds: list[list[str]] = []

    def fake_run(cmd, check=False, **kwargs):
        seen_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0)

    weights_root = tmp_path / "weights"
    with patch.object(ns["subprocess"], "run", side_effect=fake_run), patch.dict(ns, {"_download": lambda url, dest: None}):
        for model_key, expected_alias in (
            ("esmfold2_1", "ef2.1"),
            ("esmfold2_1_fast", "ef2.1-fast"),
            ("esmc", "ef2.1-fast"),
        ):
            ns["stage_model"](
                weights_root,
                model_key,
                fetch=True,
                fetch_weights_bin="/opt/colabfold-cuda/bin/fetch-weights",
            )
            assert seen_cmds[-1] == [
                "/opt/colabfold-cuda/bin/fetch-weights",
                f"--weights-dir={weights_root}",
                expected_alias,
            ]

    baked_steering = tmp_path / "baked_stereo_chemistry.7846769.yaml"
    baked_steering.write_text("bonds: []\n", encoding="utf-8")
    ns["BIOEMU2_STEERING_TABLE_BAKED"] = baked_steering
    ns["stage_model"](weights_root, "bioemu2", fetch=False)
    staged_steering = weights_root / "af3am-bioemu2" / "stereo_chemistry.7846769.yaml"
    assert staged_steering.is_file()
    assert staged_steering.read_text(encoding="utf-8") == "bonds: []\n"


def test_derive_implementation_revision_patched_unpatched_and_tampered_receipts() -> None:
    patches = _sample_patches()

    v3_receipt = _sample_provenance(bms_patches=patches, include_impl_rev=False)
    v4_receipt = _sample_provenance(bms_patches=patches, include_impl_rev=True)
    assert wspm.derive_colabfold_cuda_implementation_revision(v3_receipt) == EXPECTED_IMPL_REV
    assert wspm.derive_colabfold_cuda_implementation_revision(v4_receipt) == EXPECTED_IMPL_REV

    unpatched = _sample_provenance(upstream_modified=False, patch_set_sha256=None, include_impl_rev=False)
    assert wspm.derive_colabfold_cuda_implementation_revision(unpatched) == "cf-b3b5187e+cpp-f7a6a02f+unpatched"

    tampered_patches = [dict(p) for p in patches]
    tampered_patches[0]["sha256"] = "0" * 64
    tampered = _sample_provenance(bms_patches=tampered_patches, include_impl_rev=False)
    assert wspm.derive_colabfold_cuda_implementation_revision(tampered) == "unknown"

    stale = dict(v3_receipt, implementation_revision="b3b5187e-bms-v2")
    assert wspm.derive_colabfold_cuda_implementation_revision(stale) == "unknown"

    no_cpp = dict(v3_receipt)
    no_cpp.pop("cpp_submodule_commit")
    assert wspm.derive_colabfold_cuda_implementation_revision(no_cpp) == "unknown"

    no_patch_sha = dict(v3_receipt)
    no_patch_sha.pop("bms_patch_set_sha256")
    assert wspm.derive_colabfold_cuda_implementation_revision(no_patch_sha) == "unknown"

    bad_unpatched = dict(unpatched, bms_patches=patches)
    assert wspm.derive_colabfold_cuda_implementation_revision(bad_unpatched) == "unknown"

    wrong_schema = dict(v3_receipt, schema="other.v1")
    assert wspm.derive_colabfold_cuda_implementation_revision(wrong_schema) == "unknown"
    assert wspm.derive_colabfold_cuda_implementation_revision(None) == "unknown"


def test_manifest_and_publication_derive_labels_and_separate_model_version(tmp_path: Path) -> None:
    pred_root = tmp_path / "predictions"
    pred_root.mkdir()
    cif = pred_root / "task_sample0.cif"
    cif.write_text("data_task\n#\n", encoding="utf-8")
    receipt_path = tmp_path / "BUILD_PROVENANCE.json"
    receipt_doc = _sample_provenance(bms_patches=_sample_patches(), include_impl_rev=True)
    receipt_bytes = (json.dumps(receipt_doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    receipt_path.write_bytes(receipt_bytes)
    expected_receipt_sha = hashlib.sha256(receipt_bytes).hexdigest()

    manifest = wspm.build_manifest(
        predictions_root=pred_root,
        producer_method="protenix",
        producer_sample="sample0",
        formats=["mmcif"],
        producer_dialect=wspm.COLABFOLD_CUDA_AF3_DIALECT,
        producer_runtime_commit=EXPECTED_UPSTREAM,
        runtime_backend="colabfold_cuda",
        fp8_enabled=True,
        model_version="opendde_v2",
        build_provenance=receipt_path,
    )
    cand = manifest["candidates"][0]
    assert cand["producer_runtime_commit"] == EXPECTED_UPSTREAM
    assert cand["model_version"] == "opendde_v2"
    assert cand["implementation_revision"] == EXPECTED_IMPL_REV
    assert cand["implementation_revision"] != cand["model_version"]
    assert cand["producer_cpp_commit"] == EXPECTED_CPP
    assert cand["producer_patch_set_sha256"] == EXPECTED_PATCH_SET_SHA256
    assert cand["build_provenance_sha256"] == expected_receipt_sha

    seq_manifest = wspm.sequence_manifest(
        manifest,
        {
            "producer_artifact_id": "art-1",
            "producer_artifact_key": "art-1",
            "producer_sample": "art-1",
            "producer_sequence": "ACDE",
            "producer_fold": "fold-1",
            "producer_rank": 0,
            "producer_submission_id": "sub-1",
            "producer_submission_name": "sub-name",
            "original_submission_identity": "orig-1",
        },
    )
    seq_cand = seq_manifest["candidates"][0]
    assert seq_cand["model_version"] == "opendde_v2"
    assert seq_cand["implementation_revision"] == EXPECTED_IMPL_REV
    assert seq_cand["producer_patch_set_sha256"] == EXPECTED_PATCH_SET_SHA256

    pub_dir = tmp_path / "pub"
    manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    wspm.write_publication(
        manifest_bytes=manifest_bytes,
        native_candidates=manifest["candidates"],
        manifest=manifest,
        predictions_root=pred_root,
        publication_dir=pub_dir,
        published_structure_root="run/protenix/structures",
        producer_dialect=wspm.COLABFOLD_CUDA_AF3_DIALECT,
        producer_runtime_commit=EXPECTED_UPSTREAM,
        runtime_backend="colabfold_cuda",
        fp8_enabled=True,
    )
    digest = hashlib.sha256(manifest_bytes).hexdigest()
    pub_doc = json.loads((pub_dir / digest / "publication.json").read_text(encoding="utf-8"))
    assert pub_doc["model_version"] == "opendde_v2"
    assert pub_doc["implementation_revision"] == EXPECTED_IMPL_REV
    assert pub_doc["producer_cpp_commit"] == EXPECTED_CPP
    assert pub_doc["producer_patch_set_sha256"] == EXPECTED_PATCH_SET_SHA256
    assert pub_doc["build_provenance_sha256"] == expected_receipt_sha
    assert pub_doc["bindings"][0]["implementation_revision"] == EXPECTED_IMPL_REV
    assert pub_doc["bindings"][0]["model_version"] == "opendde_v2"

    with pytest.raises(ValueError, match="implementation_revision disagrees"):
        wspm.build_manifest(
            predictions_root=pred_root,
            producer_method="protenix",
            producer_sample="sample0",
            formats=["mmcif"],
            runtime_backend="colabfold_cuda",
            implementation_revision="b3b5187e-bms-v2",
            build_provenance=receipt_path,
        )


def test_missing_historical_evidence_is_unknown_and_switching_builds_preserves_old_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pred_root = tmp_path / "predictions"
    pred_root.mkdir()
    (pred_root / "task_sample0.cif").write_text("data_task\n#\n", encoding="utf-8")

    patch_a = "a" * 64
    patch_b = "b" * 64
    prov_a = tmp_path / "BUILD_PROVENANCE_A.json"
    prov_b = tmp_path / "BUILD_PROVENANCE_B.json"
    prov_a.write_text(
        json.dumps(_sample_provenance(patch_set_sha256=patch_a, include_impl_rev=False)),
        encoding="utf-8",
    )
    prov_b.write_text(
        json.dumps(_sample_provenance(patch_set_sha256=patch_b, include_impl_rev=False)),
        encoding="utf-8",
    )

    monkeypatch.setenv(wspm.COLABFOLD_CUDA_BUILD_PROVENANCE_ENV, str(prov_a))
    out_a = tmp_path / "manifest_a.json"
    assert wspm.main([
        "--predictions-root", str(pred_root),
        "--producer-method", "protenix",
        "--format", "mmcif",
        "--output", str(out_a),
        "--runtime-backend", "colabfold_cuda",
        "--producer-dialect", wspm.COLABFOLD_CUDA_AF3_DIALECT,
        "--producer-runtime-commit", EXPECTED_UPSTREAM,
        "--model-version", "protenix_v1",
    ]) == 0
    doc_a = json.loads(out_a.read_text(encoding="utf-8"))
    assert doc_a["candidates"][0]["implementation_revision"] == "cf-b3b5187e+cpp-f7a6a02f+patch-aaaaaaaaaaaa"
    assert doc_a["candidates"][0]["model_version"] == "protenix_v1"

    monkeypatch.setenv(wspm.COLABFOLD_CUDA_BUILD_PROVENANCE_ENV, str(prov_b))
    out_b = tmp_path / "manifest_b.json"
    assert wspm.main([
        "--predictions-root", str(pred_root),
        "--producer-method", "protenix",
        "--format", "mmcif",
        "--output", str(out_b),
        "--runtime-backend", "colabfold_cuda",
        "--producer-dialect", wspm.COLABFOLD_CUDA_AF3_DIALECT,
        "--producer-runtime-commit", EXPECTED_UPSTREAM,
        "--model-version", "protenix_v1",
    ]) == 0
    doc_b = json.loads(out_b.read_text(encoding="utf-8"))
    assert doc_b["candidates"][0]["implementation_revision"] == "cf-b3b5187e+cpp-f7a6a02f+patch-bbbbbbbbbbbb"
    assert wspm.resolve_implementation_revision_from_record(doc_a["candidates"][0]) == "cf-b3b5187e+cpp-f7a6a02f+patch-aaaaaaaaaaaa"
    assert wspm.resolve_implementation_revision_from_record(doc_b["candidates"][0]) == "cf-b3b5187e+cpp-f7a6a02f+patch-bbbbbbbbbbbb"

    legacy_record = {
        "producer_method": "protenix",
        "runtime_backend": "colabfold_cuda",
        "producer_dialect": wspm.COLABFOLD_CUDA_AF3_DIALECT,
        "producer_runtime_commit": EXPECTED_UPSTREAM,
        "model_version": "opendde_v2",
    }
    assert wspm.resolve_implementation_revision_from_record(legacy_record) == "unknown"

    no_receipt = wspm.build_manifest(
        predictions_root=pred_root,
        producer_method="protenix",
        producer_sample=None,
        formats=["mmcif"],
        runtime_backend="colabfold_cuda",
        producer_dialect=wspm.COLABFOLD_CUDA_AF3_DIALECT,
        producer_runtime_commit=EXPECTED_UPSTREAM,
    )
    assert no_receipt["candidates"][0]["implementation_revision"] == "unknown"

    monkeypatch.setenv(wspm.COLABFOLD_CUDA_BUILD_PROVENANCE_ENV, "")
    out_missing = tmp_path / "manifest_missing.json"
    assert wspm.main([
        "--predictions-root", str(pred_root),
        "--producer-method", "protenix",
        "--format", "mmcif",
        "--output", str(out_missing),
        "--runtime-backend", "colabfold_cuda",
    ]) == 0
    doc_missing = json.loads(out_missing.read_text(encoding="utf-8"))
    assert doc_missing["candidates"][0]["implementation_revision"] == "unknown"


def test_non_colabfold_cuda_manifests_remain_unmodified(tmp_path: Path) -> None:
    pred_root = tmp_path / "boltz_preds"
    pred_root.mkdir()
    (pred_root / "target_model_0.pdb").write_text("ATOM      1  CA  ALA A   1       0.000   0.000   0.000\nEND\n", encoding="utf-8")
    manifest = wspm.build_manifest(
        predictions_root=pred_root,
        producer_method="boltz",
        producer_sample="target",
        formats=["pdb"],
    )
    cand = manifest["candidates"][0]
    assert set(cand.keys()) == {
        "producer_method",
        "producer_sample",
        "producer_rank",
        "producer_output_key",
        "producer_artifact_sha256",
        "source_format",
    }
