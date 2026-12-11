"""Regression & static AST guard tests for portable $BMS_DATA_DIR-relative DB paths.

All behavioral tests intentionally chdir() into an unrelated scratch directory so
any bare Path(job.output_dir) / Path(design.pdb_path) / Path(artifact.storage_path)
regression immediately fails instead of silently passing from CWD.
"""
from __future__ import annotations

import ast
import gzip
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Design, Job, JobArtifact, MdRun


# ---------------------------------------------------------------------------
# 1. Static AST + Regex Regression Guard across Lane A services & routers
# ---------------------------------------------------------------------------

_PORTABLE_PATH_ATTRS = frozenset({
    "output_dir",
    "child_output_dir",
    "source_selection_manifest_path",
    "pdb_path",
    "json_path",
    "source_pdb_path",
    "aligned_error_path",
    "storage_path",
})

# Files owned by parallel Lane B (excluded from Lane A static gate until merged).
_LANE_B_EXACT = frozenset({
    "platform/api/services/job_control.py",
    "platform/api/services/job_readback.py",
    "platform/api/services/project_job_cards.py",
    "platform/api/services/binder_round.py",
    "platform/api/services/experiment_services.py",
    "platform/api/routers/jobs.py",
    "platform/api/routers/job_results.py",
})

_DANGEROUS_FS_FUNCS = frozenset({
    "Path",
    "open",
    "os.path.exists",
    "os.path.isfile",
    "os.path.isdir",
    "os.path.join",
    "os.path.abspath",
    "os.path.realpath",
    "os.path.getsize",
    "os.path.getmtime",
    "os.path.islink",
    "os.path.relpath",
    "os.listdir",
    "os.walk",
    "os.scandir",
    "os.stat",
    "os.lstat",
    "os.remove",
    "os.unlink",
    "os.makedirs",
    "shutil.rmtree",
    "shutil.copy",
    "shutil.copy2",
    "shutil.copyfile",
    "shutil.copytree",
    "shutil.move",
})

_SAFE_PATH_WRAPPERS = frozenset({
    "resolve_runtime_data_path",
    "resolve_storage_path",
    "resolve_lexical_storage_path",
    "rebase_legacy_path",
    "to_relative_storage_path",
    "same_storage_path",
    "_same_storage_path",
    "_resolve_design_path",
    "_resolve_structure_path",
    "_resolve_path_or_none",
    "resolve_output_dir",
    "_same_bc2_path",
    "_same_ppiflow_path",
    "_same_cm_path",
})

_BARE_REGEX_GUARD = re.compile(
    r"\b(?:Path|open|os\.path\.(?:exists|isfile|isdir|join|abspath|realpath)|os\.listdir)\s*\("
    r"\s*(?:str\s*\(\s*)?[A-Za-z_][A-Za-z0-9_]*\."
    r"(?:output_dir|child_output_dir|source_selection_manifest_path|pdb_path|json_path|source_pdb_path|aligned_error_path|storage_path)\b"
)


def _is_lane_b(rel_posix: str) -> bool:
    if rel_posix in _LANE_B_EXACT:
        return True
    if rel_posix.startswith("platform/api/services/frustrampnn") and rel_posix.endswith(".py"):
        return True
    if rel_posix.startswith("platform/api/services/family_msa/"):
        return True
    if rel_posix.startswith("platform/api/services/global_experiments/"):
        return True
    if rel_posix.startswith("platform/api/routers/projects") and rel_posix.endswith(".py"):
        return True
    return False


def _ast_full_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _ast_full_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _expr_taint_source(node: ast.AST, tainted_vars: set[str]) -> str | None:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr in _PORTABLE_PATH_ATTRS:
            return f".{sub.attr}"
        if isinstance(sub, ast.Name) and sub.id in tainted_vars:
            return f"var:{sub.id}"
        if isinstance(sub, ast.Call) and _ast_full_name(sub.func) == "getattr" and len(sub.args) >= 2:
            if isinstance(sub.args[1], ast.Constant) and sub.args[1].value in _PORTABLE_PATH_ATTRS:
                return f"getattr({sub.args[1].value})"
    return None


def _expr_uses_safe_wrapper(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and _ast_full_name(sub.func) in _SAFE_PATH_WRAPPERS:
            return True
    return False


class _BarePortablePathVisitor(ast.NodeVisitor):
    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.violations: list[str] = []
        self._scopes: list[set[str]] = [set()]
        self._call_stack: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_func(node)

    def _visit_func(self, node: ast.AST) -> None:
        self._scopes.append(set())
        self.generic_visit(node)
        self._scopes.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        if not _expr_uses_safe_wrapper(node.value):
            hit = _expr_taint_source(node.value, self._scopes[-1])
            if hit and (
                not isinstance(node.value, ast.Call)
                or _ast_full_name(node.value.func) in ("str", "getattr")
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self._scopes[-1].add(target.id)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        fn = _ast_full_name(node.func)
        inside_safe = any(caller in _SAFE_PATH_WRAPPERS for caller in self._call_stack)
        if fn in _DANGEROUS_FS_FUNCS and not inside_safe:
            for arg in list(node.args) + [kw.value for kw in node.keywords]:
                if not _expr_uses_safe_wrapper(arg):
                    hit = _expr_taint_source(arg, self._scopes[-1])
                    if hit:
                        src_line = self.lines[node.lineno - 1].strip()
                        self.violations.append(f"L{node.lineno} [{fn} <- {hit}]: {src_line}")
                        break
        self._call_stack.append(fn)
        self.generic_visit(node)
        self._call_stack.pop()


def test_static_ast_and_regex_guard_no_bare_path_on_portable_columns():
    repo_root = Path(__file__).resolve().parents[3]
    api_root = repo_root / "platform" / "api"
    roots = [api_root / "services", api_root / "routers"]
    scanned_files: set[str] = set()
    ast_violations: list[str] = []
    regex_violations: list[str] = []

    for root in roots:
        for py_file in sorted(root.rglob("*.py")):
            rel = py_file.relative_to(repo_root).as_posix()
            if _is_lane_b(rel):
                continue
            scanned_files.add(rel)
            src = py_file.read_text(encoding="utf-8")
            lines = src.splitlines()
            tree = ast.parse(src, filename=rel)
            visitor = _BarePortablePathVisitor(lines)
            visitor.visit(tree)
            for msg in visitor.violations:
                ast_violations.append(f"{rel}:{msg}")
            for lineno, line in enumerate(lines, 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if _BARE_REGEX_GUARD.search(line) and not any(
                    safe in line for safe in _SAFE_PATH_WRAPPERS
                ):
                    regex_violations.append(f"{rel}:L{lineno}: {stripped}")

    # Verify critical Lane A modules were covered
    required_lane_a = {
        "platform/api/services/remote_execution/_executor_results.py",
        "platform/api/services/remote_execution/_executor_continuations.py",
        "platform/api/services/remote_execution/bundle.py",
        "platform/api/services/remote_stage_receipts.py",
        "platform/api/services/boltz_launch_authority.py",
        "platform/api/services/boltzgen_candidate_publication.py",
        "platform/api/services/bindcraft2_publication.py",
        "platform/api/services/binder_selected_round.py",
        "platform/api/services/binder_native_selection.py",
        "platform/api/services/binder_blind_pose_selected.py",
        "platform/api/services/ligandmpnn_interface_publication.py",
        "platform/api/services/ppiflow_generation.py",
        "platform/api/services/declared_job_expansion.py",
        "platform/api/services/external_imports/protenix.py",
        "platform/api/services/external_imports/boltz_api.py",
        "platform/api/services/md/starting_structures.py",
        "platform/api/services/md/state.py",
        "platform/api/services/md/reconcile.py",
        "platform/api/services/result_state_integrity.py",
        "platform/api/services/cohort_structural_analytics.py",
        "platform/api/services/analysis_registry.py",
        "platform/api/services/stage_review.py",
        "platform/api/routers/ont_runs.py",
    }
    assert required_lane_a <= scanned_files
    assert not ast_violations, "Bare Path/os.path traps found:\n" + "\n".join(ast_violations)
    assert not regex_violations, "Regex bare Path traps found:\n" + "\n".join(regex_violations)


# ---------------------------------------------------------------------------
# 2. Shared helpers: same_storage_path & resolve_lexical_storage_path
# ---------------------------------------------------------------------------

def test_storage_path_equality_and_lexical_symlink_preservation(tmp_path, monkeypatch):
    from services.storage_paths import resolve_lexical_storage_path, same_storage_path

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    (data_dir / "bms_results" / "job1").mkdir(parents=True)
    other_cwd.mkdir()
    target = data_dir / "bms_results" / "job1" / "model.pdb"
    target.write_text("ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 50.00           C\n")

    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setenv("BMS_LEGACY_DATA_DIRS", "/legacy/old_host/bms_data")
    monkeypatch.chdir(other_cwd)

    assert same_storage_path("bms_results/job1/model.pdb", str(target))
    assert same_storage_path(str(target), "bms_results/job1/model.pdb")
    assert same_storage_path("/legacy/old_host/bms_data/bms_results/job1/model.pdb", "bms_results/job1/model.pdb")
    assert not same_storage_path("bms_results/job1/model.pdb", "bms_results/job2/model.pdb")

    outside = tmp_path / "outside"
    outside.mkdir()
    evil_link = data_dir / "bms_results" / "evil_link"
    evil_link.symlink_to(outside)
    anchored = resolve_lexical_storage_path("bms_results/evil_link")
    assert anchored == evil_link
    assert anchored.is_symlink()

    with pytest.raises(ValueError):
        resolve_lexical_storage_path("../../escape")


# ---------------------------------------------------------------------------
# 3. Remote result generation, pull, continuations, stage receipts & .a3m.gz bundle
# ---------------------------------------------------------------------------

def test_remote_result_generation_and_continuations_with_relative_output_dir(tmp_path, monkeypatch):
    from services.remote_execution import executor, result_generation
    from services.remote_execution import _executor_continuations

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    rel_out = "bms_results/remote_job_1"
    job_dir = data_dir / rel_out
    job_dir.mkdir(parents=True)

    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setattr(executor, "get_data_root", lambda: data_dir)
    monkeypatch.chdir(other_cwd)

    job = SimpleNamespace(
        id="job-rel-1",
        output_dir=rel_out,
        child_output_dir=None,
        execution_target_id="target-1",
        remote_attempt_id="att-1",
        execution_source_revision="a" * 40,
        execution_source_tree="b" * 40,
        execution_bundle_sha256="c" * 64,
        provenance={},
    )
    resolved_out = result_generation.output_path(job)
    assert resolved_out == job_dir.resolve()
    staged = result_generation.staging_path(job, "d" * 64)
    assert staged.is_relative_to(data_dir / "bms_results")

    # Symlink trap must still be rejected for relative output_dir
    outside = tmp_path / "outside_link_target"
    outside.mkdir()
    (data_dir / "bms_results" / "link_job").symlink_to(outside)
    bad_job = SimpleNamespace(**{**job.__dict__, "output_dir": "bms_results/link_job"})
    with pytest.raises(result_generation.GenerationError, match="symlink"):
        result_generation.output_path(bad_job)

    # _completed_optional_md_retry reads .bms-components.json under BMS_DATA_DIR, not CWD
    from component_runtime import ComponentRequest
    comp_req = ComponentRequest.capture(
        parent_job_id="job-rel-1",
        stage="md_analysis",
        child_key="c1",
        payload={"model_id": "molecular_dynamics", "mode": "analyze"},
        required=False,
    )
    comp_pub = {
        "schema_name": "bms.component-projection.v1",
        "generation": 0,
        "root_job_id": "job-rel-1",
        "target_id": "target-1",
        "attempt_id": "att-1",
        "lease_id": "lease-1",
        "source_identity": "src-1",
        "plan_sha256": "e" * 64,
        "current_plan_sha256": "e" * 64,
        "components": [
            {
                "component_id": comp_req.component_id,
                "request": {
                    "parent_job_id": "job-rel-1",
                    "stage": "md_analysis",
                    "child_key": "c1",
                    "payload": {"model_id": "molecular_dynamics", "mode": "analyze"},
                    "required": False,
                },
            }
        ],
    }
    (job_dir / ".bms-components.json").write_text(json.dumps(comp_pub), encoding="utf-8")
    job.provenance = {
        "remote_execution_receipt": {
            "generation": 0,
            "plan_sha256": "e" * 64,
            "component_context_identity": {
                "root_job_id": "job-rel-1",
                "target_id": "target-1",
                "attempt_id": "att-1",
                "lease_id": "lease-1",
                "source_identity": "src-1",
                "plan_sha256": "e" * 64,
            },
        }
    }
    assert _executor_continuations._completed_optional_md_retry(job, comp_req.component_id) is True


@pytest.mark.asyncio
async def test_remote_stage_receipts_matches_relative_job_output_dir(tmp_path, monkeypatch):
    from services.remote_stage_receipts import (
        RECEIPT_DIRECTORY,
        SCHEMA,
        _filename,
        apply_remote_stage_receipts,
        canonical_bytes,
    )

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    rel_out = "bms_results/receipt_job"
    out_dir = data_dir / rel_out
    out_dir.mkdir(parents=True)

    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.chdir(other_cwd)

    attempt_id = "11111111-1111-4111-8111-111111111111"
    out_bytes = b"stage-output"
    (out_dir / "backbone.pdb").write_bytes(out_bytes)

    receipt_dir = out_dir / RECEIPT_DIRECTORY
    receipt_dir.mkdir()
    receipt_doc = {
        "schema": SCHEMA,
        "job_id": "job-rcpt",
        "attempt_id": attempt_id,
        "stage": "backbone",
        "status": "complete",
        "outputs": ["backbone.pdb"],
    }
    receipt_bytes = canonical_bytes(receipt_doc)
    receipt_rel = f"{RECEIPT_DIRECTORY}/{_filename(receipt_doc)}"
    (out_dir / receipt_rel).write_bytes(receipt_bytes)

    manifest = SimpleNamespace(
        job_id="job-rcpt",
        attempt_id=attempt_id,
        exit_code=0,
        directories=[],
        artifacts=[
            SimpleNamespace(
                relative_path=receipt_rel,
                sha256=hashlib.sha256(receipt_bytes).hexdigest(),
                size_bytes=len(receipt_bytes),
                link_target=None,
            ),
            SimpleNamespace(
                relative_path="backbone.pdb",
                sha256=hashlib.sha256(out_bytes).hexdigest(),
                size_bytes=len(out_bytes),
                link_target=None,
            ),
        ],
    )

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rcpt.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            job = Job(
                id="job-rcpt",
                name="rcpt",
                model_id="template_antibody_denovo",
                mode="antibody_refinement_pipeline",
                status="running",
                output_dir=rel_out,
                execution_target_id="target-1",
                remote_attempt_id=attempt_id,
                remote_state="returning",
                nextflow_run_id=f"remote:{attempt_id}",
                params={},
                provenance={},
            )
            session.add(job)
            await session.flush()
            # Pass resolved absolute output_root while DB row has portable relative output_dir
            applied = await apply_remote_stage_receipts(
                session=session,
                job=job,
                attempt_id=attempt_id,
                output_root=out_dir,
                manifest=manifest,
            )
            assert applied == 1
            assert "backbone" in (job.completed_stages or [])
    finally:
        await engine.dispose()


def test_remote_bundle_handles_gzipped_tier2_a3m_gz_in_msa_paths(tmp_path, monkeypatch):
    import sys
    from services.remote_execution import bundle
    from services.remote_execution.bundle import (
        RemoteBundleError,
        TransferPlan,
        _input_assets,
        _record_file,
        _rewrite,
        _rewrite_opendde_complex_components_json,
        _write_portable_bindings,
    )

    scripts_root = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts_root not in sys.path:
        sys.path.insert(0, scripts_root)
    from lib import portable_inputs

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    job_dir = data_dir / "bms_results" / "protenix_msa_job"
    job_dir.mkdir(parents=True)
    staging = (tmp_path / "staging").resolve()
    staging.mkdir()

    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.setattr(bundle, "get_data_root", lambda: data_dir)
    monkeypatch.setattr(bundle, "get_inputs_dir", lambda: data_dir / "inputs")
    monkeypatch.setattr(bundle, "get_results_dir", lambda: data_dir / "bms_results")
    monkeypatch.setattr(bundle, "get_weights_root", lambda: data_dir / "weights")
    monkeypatch.setattr(bundle, "get_container_dir", lambda: data_dir / "containers")
    monkeypatch.chdir(other_cwd)

    unpaired_text = ">query\nACDEFGHIK\n>hit1\nACDEFGHIK\n"
    paired_text = ">query\nACDEFGHIK\n"
    unpaired_rel = "blobs/sha256/aa/unpaired_test.a3m.gz"
    unpaired_gz = data_dir / unpaired_rel
    unpaired_gz.parent.mkdir(parents=True, exist_ok=True)
    unpaired_gz.write_bytes(gzip.compress(unpaired_text.encode("utf-8")))

    paired_gz = data_dir / "blobs" / "sha256" / "bb" / "paired_test.a3m.gz"
    paired_gz.parent.mkdir(parents=True, exist_ok=True)
    paired_gz.write_bytes(gzip.compress(paired_text.encode("utf-8")))

    complex_json = job_dir / "complex_definition.json"
    complex_json.write_text(
        json.dumps({
            "components": [
                {
                    "type": "protein",
                    "sequence": "ACDEFGHIK",
                    "unpairedMsaPath": unpaired_rel,
                    "pairedMsaPath": str(paired_gz),
                }
            ]
        }),
        encoding="utf-8",
    )

    invocation = SimpleNamespace(
        model_id="protenix",
        mode="complex",
        execution_plan=None,
        generated_inputs=(),
        requested_json="{}",
    )
    params = {
        "complex_json_path": str(complex_json),
        "unpairedMsaPath": unpaired_rel,
        "pairedMsaPath": str(paired_gz),
    }
    references: list[dict] = []
    aliases: dict = {}
    assets = _input_assets(
        params,
        native_invocation=invocation,
        repo_root=Path(__file__).resolve().parents[3],
        runtime_paths=set(),
        output_dir=job_dir,
        references=references,
        selected_staging=staging,
        selected_remote_attempt="/remote/att-1",
        decompressed_msa_aliases=aliases,
    )

    # Both .a3m.gz files should be staged as plain .a3m with decompressed text
    staged_a3m_paths = [p for p, rel in assets if rel.endswith(".a3m")]
    assert len(staged_a3m_paths) == 2
    assert not any(rel.endswith(".a3m.gz") for _, rel in assets)
    decompressed_contents = {p.read_text(encoding="utf-8") for p in staged_a3m_paths}
    assert decompressed_contents == {unpaired_text, paired_text}

    # Aliases retain compressed sha256/size for approval verification and map to remote .a3m
    remote_attempt = str(tmp_path / "worker_attempt")
    input_transfers = []
    input_records = []
    path_map = {}
    for path, relative in assets:
        prefix = f"inputs/{relative}"
        remote_dest = f"{remote_attempt}/bundle/{prefix}"
        # Materialize worker copy so resolve_input_path can verify bytes on disk
        worker_file = Path(remote_dest)
        worker_file.parent.mkdir(parents=True, exist_ok=True)
        worker_file.write_bytes(path.read_bytes())
        input_records.append(_record_file(path, prefix, "input"))
        if path in aliases:
            orig_gz, gz_sha, gz_size, rel_keys = aliases[path]
            assert gz_sha == hashlib.sha256(orig_gz.read_bytes()).hexdigest()
            assert gz_size == orig_gz.stat().st_size
            input_transfers.append(TransferPlan(path, remote_dest, origin=orig_gz))
            path_map[str(orig_gz.resolve())] = remote_dest
            for rk in rel_keys:
                path_map[rk] = remote_dest
        else:
            input_transfers.append(TransferPlan(path, remote_dest))
            path_map[str(path.resolve())] = remote_dest

    # Rewrite handles BOTH relative Tier-2 blobs/sha256/...a3m.gz and absolute .a3m.gz
    assert _rewrite(unpaired_rel, path_map).endswith("unpaired_test.a3m")
    assert _rewrite(str(paired_gz), path_map).endswith("paired_test.a3m")
    rewritten_inline = json.loads(
        _rewrite_opendde_complex_components_json(
            json.dumps([{"unpairedMsaPath": unpaired_rel, "pairedMsaPath": str(paired_gz)}]),
            path_map,
        )
    )
    assert rewritten_inline[0]["unpairedMsaPath"].endswith("unpaired_test.a3m")
    assert rewritten_inline[0]["pairedMsaPath"].endswith("paired_test.a3m")

    # Portable bindings resolve BOTH relative and absolute .a3m.gz references to verified remote .a3m
    bindings_transfer, _ = _write_portable_bindings(
        staging_root=staging,
        remote_attempt=remote_attempt,
        references=references,
        input_transfers=input_transfers,
        input_records=input_records,
        remote_runtime=remote_attempt + "/runtime",
        remote_results=remote_attempt + "/results",
    )
    monkeypatch.setenv(portable_inputs.ENV, str(bindings_transfer.source))
    resolved_unpaired = portable_inputs.resolve_input_path(unpaired_rel, owner=str(complex_json))
    resolved_paired = portable_inputs.resolve_input_path(str(paired_gz), owner=str(complex_json))
    assert resolved_unpaired.name == "unpaired_test.a3m"
    assert resolved_unpaired.read_text(encoding="utf-8") == unpaired_text
    assert resolved_paired.name == "paired_test.a3m"
    assert resolved_paired.read_text(encoding="utf-8") == paired_text

    # Corrupt non-gzip .a3m.gz fails closed
    corrupt_gz = data_dir / "blobs" / "sha256" / "cc" / "corrupt.a3m.gz"
    corrupt_gz.parent.mkdir(parents=True, exist_ok=True)
    corrupt_gz.write_bytes(b"not-gzip-data")
    with pytest.raises(RemoteBundleError, match="not valid gzip"):
        bundle._stage_decompressed_a3m(corrupt_gz, staging)


# ---------------------------------------------------------------------------
# 4. MD starting_structures, reconcile, results & state with relative paths
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_md_reconcile_results_and_starting_structures_with_relative_paths(tmp_path, monkeypatch):
    from services.md import reconcile, results as md_results, starting_structures

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.chdir(other_cwd)

    # MD reconcile + results
    md_rel = "bms_results/md_parent_1"
    md_dir = data_dir / md_rel
    rep_dir = md_dir / "replicas" / "replica_0"
    rep_dir.mkdir(parents=True)
    (rep_dir / "manifest.json").write_text(
        json.dumps({
            "schema": "bms.md.run.v1",
            "job_id": "md-parent-1",
            "replica_index": 0,
            "config": {"schema": "bms.md.job.v3", "stages": [{"name": "production"}]},
            "stages": {"production": {"status": "completed"}},
            "final_stage": "production",
            "native_endpoints": {"production": {"step": 5000, "time_ps": 10.0}},
        }),
        encoding="utf-8",
    )
    parent = SimpleNamespace(id="md-parent-1", model_id="molecular_dynamics", output_dir=md_rel, child_output_dir=None)
    replica = SimpleNamespace(replica_index=0)
    assert reconcile._completed_segment_bounds(parent, replica) == (5000, 10.0)
    assert md_results._job_root(parent) == md_dir.resolve()

    # MD starting structures: design source + prior_md_input with relative DB paths
    pdb_rel = "bms_results/pred_job/cand.pdb"
    pdb_file = data_dir / pdb_rel
    pdb_file.parent.mkdir(parents=True, exist_ok=True)
    pdb_text = (
        "ATOM      1  N   ALA A   1       1.000   1.000   1.000  1.00 90.00           N\n"
        "ATOM      2  CA  ALA A   1       2.000   1.000   1.000  1.00 90.00           C\n"
        "END\n"
    )
    pdb_file.write_text(pdb_text, encoding="utf-8")

    prior_input_rel = f"{md_rel}/inputs/start.pdb"
    prior_input = data_dir / prior_input_rel
    prior_input.parent.mkdir(parents=True, exist_ok=True)
    prior_input.write_text(pdb_text, encoding="utf-8")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'md.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            pred_job_id = "11111111-1111-1111-1111-111111111111"
            design_id = "22222222-2222-2222-2222-222222222222"
            md_job_id = "33333333-3333-3333-3333-333333333333"
            session.add_all([
                Job(id=pred_job_id, name="pred", model_id="boltz2", mode="predict", status="completed", output_dir="bms_results/pred_job", params={}, provenance={}),
                Design(id=design_id, job_id=pred_job_id, name="cand", pdb_path=pdb_rel),
                Job(id=md_job_id, name="prior-md", model_id="molecular_dynamics", mode="md", status="completed", output_dir=md_rel, params={}, provenance={}),
                MdRun(
                    job_id=md_job_id,
                    phase="completed",
                    request_sha256="a" * 64,
                    chemistry_profile_id="openmm_default",
                    chemistry_profile_sha256="b" * 64,
                    chemistry_assurance="standard",
                    normalized_request={"input": {"structure": prior_input_rel}},
                ),
            ])
            await session.commit()

            ref_design = starting_structures.StartingStructureSourceRef(kind="design", id=design_id)
            resolved_design = await starting_structures.resolve_source(ref_design, session)
            assert resolved_design.path == pdb_file.resolve()

            ref_prior = starting_structures.StartingStructureSourceRef(kind="prior_md_input", id=md_job_id)
            resolved_prior = await starting_structures.resolve_source(ref_prior, session)
            assert resolved_prior.path == prior_input.resolve()
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 5. Binder publications, Boltz launch authority & external imports
# ---------------------------------------------------------------------------

def test_binder_publications_and_boltz_authority_with_relative_paths(tmp_path, monkeypatch):
    from services.bindcraft2_publication import _SCHEMA as BC2_SCHEMA, published_campaign_immutable
    from services.boltz_launch_authority import build_authority
    from services.core_protein_result_contract import native_page_root
    from services.external_imports.protenix import PROVIDER_ID as PROTENIX_IMPORT_PROVIDER, verify_imported_publication

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.chdir(other_cwd)

    # BindCraft2 published_campaign_immutable: relative job.output_dir vs absolute receipt['root']
    bc2_rel = "bms_results/bc2_job"
    bc2_abs = data_dir / bc2_rel
    (bc2_abs / "bindcraft2" / "campaign").mkdir(parents=True)
    bc2_job = SimpleNamespace(
        id="bc2-1",
        model_id="bindcraft2",
        status="completed",
        awaiting_input=False,
        paused=False,
        output_dir=bc2_rel,
        params={},
        retry_count=0,
        remote_attempt_id=None,
        provenance={
            "bindcraft2_native_publication": {
                "schema": BC2_SCHEMA,
                "root": str(bc2_abs),
                "campaign_root": "bindcraft2/campaign",
                "attempt": 0,
                "remote_attempt_id": None,
            }
        },
    )
    assert published_campaign_immutable(bc2_job) is True

    # core_protein_result_contract.native_page_root: relative job.output_dir vs absolute receipt['root']
    pub = {
        "schema": "ppiflow.generation-publication.v1",
        "job_id": "bc2-1",
        "campaign_root": "bindcraft2/campaign",
        "root": str(bc2_abs),
        "attempt": 0,
        "remote_attempt_id": None,
    }
    assert native_page_root(bc2_job, pub, schema="ppiflow.generation-publication.v1", campaign_root="bindcraft2/campaign") == bc2_abs / "bindcraft2" / "campaign"

    # Boltz launch authority: relative job.output_dir vs absolute --out_dir
    boltz_rel = "bms_results/boltz_job"
    boltz_abs = data_dir / boltz_rel
    boltz_abs.mkdir(parents=True)
    boltz_job = SimpleNamespace(
        id="boltz-1",
        model_id="boltz2",
        mode="predict",
        output_dir=boltz_rel,
        retry_count=0,
        params={"sequence": "ACDEFGHIK", "core_protein_scientific_contract": 1},
        provenance={"core_protein_scientific_contract": 1},
    )
    authority = build_authority(
        boltz_job,
        ["nextflow", "run", "main.nf", "--out_dir", str(boltz_abs), "--job_id", "boltz-1", "--sequence_input", "ACDEFGHIK"],
    )
    assert authority is not None
    assert authority["result_root"] == str(boltz_abs.resolve())

    # External import protenix: relative design.pdb_path vs root / sample['structure_path']
    imp_rel = "external_imports/protenix_native/run1"
    imp_root = data_dir / imp_rel
    (imp_root / "normalized").mkdir(parents=True)
    (imp_root / "source").mkdir(parents=True)
    cif_bytes = b"data_test\n#\n"
    cif_rel_in_root = "source/sample_0.cif"
    (imp_root / cif_rel_in_root).write_bytes(cif_bytes)
    manifest_bytes = json.dumps({
        "provider": {"provider_version": "2.0"},
        "samples": [{"sample_id": "s0", "structure_path": cif_rel_in_root, "summary_path": "sum.json", "aligned_error_path": "pae.json"}],
        "artifacts": [{"path": cif_rel_in_root, "sha256": hashlib.sha256(cif_bytes).hexdigest(), "size_bytes": len(cif_bytes)}],
    }).encode("utf-8")
    (imp_root / "normalized" / "import-manifest.json").write_bytes(manifest_bytes)
    imp_job = SimpleNamespace(
        id="imp-1",
        model_id="protenix",
        mode="external_import",
        output_dir=imp_rel,
        provenance={"external_import": {"provider": PROTENIX_IMPORT_PROVIDER, "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest()}},
    )
    imp_design = SimpleNamespace(
        id="imp-d0",
        job_id="imp-1",
        pdb_path=f"{imp_rel}/{cif_rel_in_root}",
        provenance={"external_import": {"sample_id": "s0"}},
    )
    verified = verify_imported_publication(imp_job, imp_design, imp_root, confidence=False)
    assert verified["design_id"] == "imp-d0"


# ---------------------------------------------------------------------------
# 6. result_state_integrity, stage_review, analysis_registry, job_result_roots
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_integrity_stage_review_analysis_and_result_roots_with_relative_paths(tmp_path, monkeypatch):
    from services import analysis_registry, job_result_roots, result_state_integrity, stage_review

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.chdir(other_cwd)

    job_rel = "bms_results/integrity_job"
    job_dir = data_dir / job_rel
    job_dir.mkdir(parents=True)
    pdb_rel = f"{job_rel}/d0.pdb"
    pae_rel = f"{job_rel}/pae.json"
    (data_dir / pdb_rel).write_text(
        "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00 85.00           C\nEND\n",
        encoding="utf-8",
    )
    (data_dir / pae_rel).write_text("{\"pae\": [[0.0]]}", encoding="utf-8")

    # job_result_roots resolves portable bms_results/<job> without double bms_results/
    assert job_result_roots.resolve_persisted_job_result_root(
        SimpleNamespace(output_dir=job_rel, child_output_dir=None)
    ) == job_dir.resolve()

    # analysis_registry.build_confornets_mds_job_signature reads CSV under BMS_DATA_DIR
    csv_file = job_dir / "evaluation" / "pairwise_rmsd_matrix.csv"
    csv_file.parent.mkdir(parents=True, exist_ok=True)
    csv_file.write_text("a,b\n0,0.0\n", encoding="utf-8")

    # stage_review candidate folder under relative job.output_dir
    cand_dir = job_dir / "rfantibody_out"
    cand_dir.mkdir()
    cand_pdb = cand_dir / "c0.pdb"
    cand_pdb.write_text(
        "ATOM      1  CA  ALA H   1       0.000   0.000   0.000  1.00 88.00           C\nEND\n",
        encoding="utf-8",
    )

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'integ.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            job = Job(
                id="integ-1",
                name="integ",
                model_id="boltz2",
                mode="complex",
                status="completed",
                output_dir=job_rel,
                params={},
                provenance={},
            )
            design = Design(
                id="integ-d0",
                job_id="integ-1",
                name="d0",
                pdb_path=pdb_rel,
                review_profile_id="binder_design_v1",
                artifact_class="validated_binder_complex",
                ipsae=0.82,
                aligned_error_format="json",
                aligned_error_path=pae_rel,
            )
            review_job = Job(
                id="review-1",
                name="review",
                model_id="protein_modification_experimental",
                mode="region_redesign",
                status="awaiting_input",
                queue_status="completed",
                awaiting_input=True,
                awaiting_stage="post_structure_validation",
                output_dir=job_rel,
                awaiting_payload={
                    "component_checkpoint": {
                        "artifacts": [{"schema": "bms.stage-review.candidate.v1", "relative_path": "rfantibody_out/c0.pdb"}]
                    },
                },
                params={},
                provenance={},
            )
            existing_review = Design(
                id="retained-review-id",
                job_id="review-1",
                name="c0",
                source_stage="post_structure_validation",
                artifact_group="candidate",
                pdb_path=f"{job_rel}/rfantibody_out/c0.pdb",
            )
            session.add_all([job, design, review_job, existing_review])
            await session.commit()

            assert await result_state_integrity._existing_designs_are_usable(session, "integ-1", job_rel) is True
            assert await result_state_integrity._binder_design_rows_are_authoritative(session, "integ-1", job_rel) is True

            sig = await analysis_registry.build_confornets_mds_job_signature(job, {}, session)
            assert sig == hashlib.sha256(csv_file.read_bytes()).hexdigest()

            assert stage_review.resolve_output_dir(job_rel) == job_dir.resolve()
            count = await stage_review.publish_local_checkpoint_review_rows(session, "review-1")
            assert count == 1
            # Existing Design.id is preserved when DB row stored portable relative pdb_path
            kept = await session.get(Design, "retained-review-id")
            assert kept is not None
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 7. ONT barcode source & cohort structural analytics with relative paths
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ont_barcode_source_and_cohort_analytics_with_relative_paths(tmp_path, monkeypatch):
    from routers import ont_runs
    from services import cohort_structural_analytics
    from services.ont_ngs_contract import accepted_barcode_kits

    data_dir = (tmp_path / "data").resolve()
    other_cwd = (tmp_path / "other_cwd").resolve()
    other_cwd.mkdir()
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA", str(data_dir))
    monkeypatch.chdir(other_cwd)

    # cohort_structural_analytics.parse_seed_and_sample parses portable relative pdb_path
    seed, sample = cohort_structural_analytics.parse_seed_and_sample(
        SimpleNamespace(
            name="d0",
            pdb_path="bms_results/job1/seed_42/sample_3.cif",
            provenance={},
            confidence_metrics={},
        )
    )
    assert (seed, sample) == (42, 3)

    # ont_runs._authorized_barcode_source resolves portable relative job.output_dir
    ont_rel = "bms_results/ont_dorado_1"
    ont_dir = data_dir / ont_rel
    ont_dir.mkdir(parents=True)
    kit = sorted(accepted_barcode_kits())[0]
    digest = "a" * 64

    monkeypatch.setattr(ont_runs.alignment_access, "request_is_authorized", lambda *a, **kw: True)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ont.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with Session() as session:
            session.add(
                Job(
                    id="ont-src-1",
                    name="ont-src",
                    model_id="nanopore",
                    mode="basecall_dna",
                    status="completed",
                    output_dir=ont_rel,
                    completed_stages=["dorado_demux"],
                    stage_outputs={"dorado_demux": [f"{ont_rel}/demux/demux_manifest.json"]},
                    params={"barcode_kit": kit},
                    provenance={
                        "ont_dorado_terminal_products": {
                            "schema": "biomodstack.ont_dorado_terminal_products.v1",
                            "products": {
                                "demux_manifest": {"sha256": digest},
                                "barcode_units_manifest": {"sha256": digest},
                                "dorado_preflight": {"sha256": digest},
                                "dorado_runtime_provenance": {"sha256": digest},
                            },
                        }
                    },
                )
            )
            await session.commit()

            job, resolved_dir, manifest_sha = await ont_runs._authorized_barcode_source(
                "ont-src-1", SimpleNamespace(), session
            )
            assert job.id == "ont-src-1"
            assert resolved_dir == ont_dir.resolve()
            assert manifest_sha == digest
    finally:
        await engine.dispose()
