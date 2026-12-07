#!/usr/bin/env python3
"""Normalize EPI2ME Labs workflow outputs into BMS canonical adapter, manifest, and IGV contracts."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, NoReturn


ADAPTER_SCHEMA = "biomodstack.epi2me_workflow_adapter.v1"
MANIFEST_SCHEMA = "sequence_qc.manifest.v1"
MANIFEST_SCHEMA_VERSION = 2
IGV_CONFIG_SCHEMA = "sequence_qc.igv_track_config.v1"
MAX_METRIC_BYTES = 2 * 1024 * 1024


class AdapterFailure(Exception):
    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


def fail(reason_code: str, message: str) -> NoReturn:
    raise AdapterFailure(reason_code, message)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_file(root: Path, path: Path) -> Path:
    root_resolved = root.resolve()
    try:
        relative = path.relative_to(root)
    except ValueError:
        fail("ARTIFACT_PATH_ESCAPE", f"artifact is outside result root: {path}")
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            fail("ARTIFACT_SYMLINK_FORBIDDEN", f"artifact path traverses a symlink: {path}")
    resolved = path.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError:
        fail("ARTIFACT_PATH_ESCAPE", f"artifact resolves outside result root: {path}")
    if not path.is_file():
        fail("REQUIRED_ARTIFACT_MISSING", f"artifact is not a regular file: {path}")
    return path


def _discover_files(root: Path) -> list[Path]:
    if not root.is_dir():
        fail("RESULT_ROOT_MISSING", f"EPI2ME result root does not exist: {root}")
    found: list[Path] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_dir():
            continue
        found.append(safe_file(root, path))
    return found


def _parse_metrics_file(path: Path) -> Any:
    try:
        if path.stat().st_size > MAX_METRIC_BYTES:
            return {"truncated": True, "size_bytes": path.stat().st_size}
        suffix = path.suffix.lower()
        if suffix == ".json":
            return json.loads(path.read_text(encoding="utf-8"))
        if suffix in {".tsv", ".csv"}:
            delimiter = "\t" if suffix == ".tsv" else ","
            with path.open("r", encoding="utf-8", newline="") as handle:
                reader = csv.DictReader(handle, delimiter=delimiter)
                rows = []
                for index, row in enumerate(reader):
                    if index >= 200:
                        break
                    rows.append(dict(row))
            return rows
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, csv.Error):
        return None
    return None


def _file_record(root: Path, path: Path, *, rel_prefix: str = "") -> dict[str, Any]:
    rel = path.relative_to(root).as_posix()
    if rel_prefix:
        rel = f"{rel_prefix.rstrip('/')}/{rel}"
    return {
        "path": rel,
        "name": path.name,
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def adapt_epi2me_outputs(
    *,
    workflow_id: str,
    result_root: Path,
    output_dir: Path,
    runtime_provenance_path: Path | None = None,
    sample: str = "sample",
    job_id: str = "local",
    input_mode: str = "fastq",
    pod5_dir: str | None = None,
    blow5_path: str | None = None,
    slow5_path: str | None = None,
    source_bam: str | None = None,
    source_bai: str | None = None,
    reference_fasta: str | None = None,
    rel_prefix: str = "",
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    files = _discover_files(result_root)

    reports: list[dict[str, Any]] = []
    bams: list[dict[str, Any]] = []
    bais: list[dict[str, Any]] = []
    vcfs: list[dict[str, Any]] = []
    fastas: list[dict[str, Any]] = []
    metric_files: list[dict[str, Any]] = []
    parsed_metrics: dict[str, Any] = {}

    for path in files:
        low = path.name.lower()
        rec = _file_record(result_root, path, rel_prefix=rel_prefix)
        if low.endswith("-report.html") or low.endswith(".html"):
            reports.append(rec)
        elif low.endswith(".bam"):
            bams.append(rec)
        elif low.endswith(".bai"):
            bais.append(rec)
        elif low.endswith((".vcf", ".vcf.gz")):
            vcfs.append(rec)
        elif low.endswith((".fasta", ".fa", ".fna", ".fasta.gz", ".fa.gz")):
            fastas.append(rec)
        elif low.endswith((".json", ".tsv", ".csv")):
            metric_files.append(rec)
            parsed = _parse_metrics_file(path)
            if parsed is not None:
                parsed_metrics[rec["path"]] = parsed

    # Sort reports so *-report.html comes first
    reports.sort(key=lambda r: (0 if r["name"].lower().endswith("-report.html") else 1, r["path"]))

    runtime_provenance: dict[str, Any] | None = None
    if runtime_provenance_path is not None and runtime_provenance_path.is_file():
        runtime_provenance = json.loads(runtime_provenance_path.read_text(encoding="utf-8"))

    raw_signal: dict[str, Any] = {
        "input_mode": input_mode,
        "pod5_dir": str(pod5_dir).strip() if pod5_dir and str(pod5_dir).strip() else None,
        "blow5_path": str(blow5_path).strip() if blow5_path and str(blow5_path).strip() else None,
        "slow5_path": str(slow5_path).strip() if slow5_path and str(slow5_path).strip() else None,
        "source_bam": str(source_bam).strip() if source_bam and str(source_bam).strip() else None,
        "source_bai": str(source_bai).strip() if source_bai and str(source_bai).strip() else None,
        "reference_fasta": str(reference_fasta).strip() if reference_fasta and str(reference_fasta).strip() else None,
        "squiggle_ready": bool(
            (pod5_dir and str(pod5_dir).strip())
            or (blow5_path and str(blow5_path).strip())
            or (slow5_path and str(slow5_path).strip())
        ),
    }

    # Build IGV track config
    bai_by_bam = {}
    for bai in bais:
        p = bai["path"]
        if p.endswith(".bam.bai"):
            bai_by_bam[p[:-4]] = p
        elif p.endswith(".bai"):
            bai_by_bam[p[:-4] + ".bam"] = p

    igv_tracks: list[dict[str, Any]] = []
    for bam in bams:
        track: dict[str, Any] = {
            "name": bam["name"],
            "type": "alignment",
            "format": "bam",
            "url": bam["path"],
        }
        if bam["path"] in bai_by_bam:
            track["indexURL"] = bai_by_bam[bam["path"]]
        igv_tracks.append(track)
    for vcf in vcfs:
        igv_tracks.append({
            "name": vcf["name"],
            "type": "variant",
            "format": "vcf",
            "url": vcf["path"],
        })

    igv_config = {
        "schema": IGV_CONFIG_SCHEMA,
        "workflow_id": workflow_id,
        "sample": sample,
        "reference": fastas[0]["path"] if fastas else (raw_signal["reference_fasta"] or None),
        "tracks": igv_tracks,
    }
    igv_config_path = output_dir / "igv_track_config.json"
    igv_config_path.write_text(json.dumps(igv_config, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Build adapter summary
    summary = {
        "schema": ADAPTER_SCHEMA,
        "workflow_id": workflow_id,
        "job_id": job_id,
        "sample": sample,
        "input_mode": input_mode,
        "primary_report": reports[0] if reports else None,
        "reports": reports,
        "alignments": bams,
        "alignment_indexes": bais,
        "variants": vcfs,
        "assemblies": fastas,
        "metric_files": metric_files,
        "metrics": parsed_metrics,
        "raw_signal": raw_signal,
        "igv_track_config": "igv_track_config.json",
        "runtime_provenance": runtime_provenance,
    }
    summary_path = output_dir / "epi2me_adapter_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Copy local summary/igv files and build sequence_qc_manifest.json with manifest-relative paths
    # When result_root is outside output_dir, copy discovered key artifacts or keep relative if inside
    def _manifest_rel_path(record: dict[str, Any]) -> str | None:
        src = result_root / record["path"][len(rel_prefix.rstrip("/")) + 1:] if rel_prefix else result_root / record["path"]
        try:
            rel = src.resolve().relative_to(output_dir.resolve()).as_posix()
            return rel
        except ValueError:
            staged_dir = output_dir / "epi2me_artifacts"
            staged_path = staged_dir / Path(record["path"])
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            if not staged_path.exists():
                shutil.copy2(src, staged_path)
            return staged_path.relative_to(output_dir).as_posix()

    artifacts: list[dict[str, Any]] = [
        {
            "kind": "epi2me_adapter_summary",
            "schema": ADAPTER_SCHEMA,
            "path": "epi2me_adapter_summary.json",
            "required": True,
            "state": "present",
            "size_bytes": summary_path.stat().st_size,
            "sha256": sha256_file(summary_path),
        },
        {
            "kind": "igv_track_config",
            "schema": IGV_CONFIG_SCHEMA,
            "path": "igv_track_config.json",
            "required": True,
            "state": "present",
            "size_bytes": igv_config_path.stat().st_size,
            "sha256": sha256_file(igv_config_path),
        },
    ]

    if reports:
        rep_rel = _manifest_rel_path(reports[0])
        artifacts.append({
            "kind": "epi2me_report",
            "schema": "sequence_qc.epi2me_report.v1",
            "path": rep_rel,
            "required": False,
            "state": "present",
            "size_bytes": reports[0]["size_bytes"],
            "sha256": reports[0]["sha256"],
        })
    else:
        artifacts.append({
            "kind": "epi2me_report",
            "schema": "sequence_qc.epi2me_report.v1",
            "path": None,
            "required": False,
            "state": "not_produced",
        })

    if bams:
        artifacts.append({
            "kind": "alignment_bam",
            "schema": "sequence_qc.alignment_bam.v1",
            "path": _manifest_rel_path(bams[0]),
            "required": False,
            "state": "present",
            "size_bytes": bams[0]["size_bytes"],
            "sha256": bams[0]["sha256"],
        })
    if bais:
        artifacts.append({
            "kind": "alignment_bai",
            "schema": "sequence_qc.alignment_index.v1",
            "path": _manifest_rel_path(bais[0]),
            "required": False,
            "state": "present",
            "size_bytes": bais[0]["size_bytes"],
            "sha256": bais[0]["sha256"],
        })
    if vcfs:
        artifacts.append({
            "kind": "variant_vcf",
            "schema": "sequence_qc.variant_vcf.v1",
            "path": _manifest_rel_path(vcfs[0]),
            "required": False,
            "state": "present",
            "size_bytes": vcfs[0]["size_bytes"],
            "sha256": vcfs[0]["sha256"],
        })
    if fastas:
        artifacts.append({
            "kind": "assembly_fasta",
            "schema": "sequence_qc.assembly_fasta.v1",
            "path": _manifest_rel_path(fastas[0]),
            "required": False,
            "state": "present",
            "size_bytes": fastas[0]["size_bytes"],
            "sha256": fastas[0]["sha256"],
        })

    if runtime_provenance_path is not None and runtime_provenance_path.is_file():
        prov_dst = output_dir / "runtime_provenance.json"
        if runtime_provenance_path.resolve() != prov_dst.resolve():
            shutil.copy2(runtime_provenance_path, prov_dst)
        artifacts.append({
            "kind": "epi2me_runtime_provenance",
            "schema": "biomodstack.epi2me_workflow_runtime_provenance.v1",
            "path": "runtime_provenance.json",
            "required": False,
            "state": "present",
            "size_bytes": prov_dst.stat().st_size,
            "sha256": sha256_file(prov_dst),
        })

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "artifact_schema_version": MANIFEST_SCHEMA_VERSION,
        "workflow_id": workflow_id,
        "job_id": job_id,
        "sample": sample,
        "input_mode": input_mode,
        "analysis_status": "completed",
        "raw_signal": raw_signal,
        "artifacts": artifacts,
    }
    manifest_text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    (output_dir / "sequence_qc_manifest.json").write_text(manifest_text, encoding="utf-8")
    (output_dir / "qc_manifest.json").write_text(manifest_text, encoding="utf-8")
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow-id", required=True)
    parser.add_argument("--result-root", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--runtime-provenance", type=Path, default=None)
    parser.add_argument("--sample", default="sample")
    parser.add_argument("--job-id", default="local")
    parser.add_argument("--input-mode", default="fastq")
    parser.add_argument("--pod5-dir", default=None)
    parser.add_argument("--blow5-path", default=None)
    parser.add_argument("--slow5-path", default=None)
    parser.add_argument("--source-bam", default=None)
    parser.add_argument("--source-bai", default=None)
    parser.add_argument("--reference-fasta", default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        adapt_epi2me_outputs(
            workflow_id=args.workflow_id,
            result_root=args.result_root,
            output_dir=args.output_dir,
            runtime_provenance_path=args.runtime_provenance,
            sample=args.sample,
            job_id=args.job_id,
            input_mode=args.input_mode,
            pod5_dir=args.pod5_dir,
            blow5_path=args.blow5_path,
            slow5_path=args.slow5_path,
            source_bam=args.source_bam,
            source_bai=args.source_bai,
            reference_fasta=args.reference_fasta,
        )
    except AdapterFailure as exc:
        print(
            json.dumps({"schema": ADAPTER_SCHEMA, "reason_code": exc.reason_code, "reason": str(exc)}, sort_keys=True),
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
