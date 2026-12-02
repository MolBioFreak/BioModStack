#!/usr/bin/env python3
"""Emit ledger, seal runtime attestation, or finalize OpenDDE v2 CM manifests."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform" / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from services.conformational_mapping.contracts import canonical_json_bytes  # noqa: E402
from services.conformational_mapping.opendde import (  # noqa: E402
    OpenDDEMappingError,
    build_sealed_opendde_runtime_attestation,
    emit_opendde_coordinate_ledger,
    finalize_opendde,
)


def _write_sealed_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = canonical_json_bytes(payload)
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o444,
    )
    try:
        view = memoryview(raw)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write while publishing sealed JSON")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emit-ledger", action="store_true")
    parser.add_argument("--attest-runtime", action="store_true")
    parser.add_argument("--request", type=Path, default=None)
    parser.add_argument("--snapshots", type=Path, default=None)
    parser.add_argument("--context", type=Path, default=None)
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--native-root", type=Path, default=None)
    parser.add_argument("--runtime", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    # Runtime attestation mode arguments
    parser.add_argument("--registry", type=Path, default=None)
    parser.add_argument("--image-receipt", type=Path, default=None)
    parser.add_argument("--runtime-image", type=Path, default=None)
    parser.add_argument("--checkpoint", type=Path, default=None)
    parser.add_argument("--wrapper", type=Path, default=None)
    parser.add_argument("--execution-receipt", type=Path, default=None)
    parser.add_argument("--provenance", type=Path, default=None)
    parser.add_argument("--command-json", type=Path, default=None)
    parser.add_argument("--global-artifacts-json", type=Path, default=None)
    parser.add_argument("--started-at", default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    try:
        if args.emit_ledger:
            if not all((args.request, args.context, args.native_root, args.ledger)):
                raise OpenDDEMappingError(
                    "--request, --context, --native-root, and --ledger are required with --emit-ledger"
                )
            request = json.loads(args.request.read_text(encoding="utf-8"))
            context = json.loads(args.context.read_text(encoding="utf-8"))
            emit_opendde_coordinate_ledger(request, context, args.native_root, args.ledger)
            return

        if args.attest_runtime:
            required = (
                args.registry,
                args.image_receipt,
                args.runtime_image,
                args.checkpoint,
                args.wrapper,
                args.execution_receipt,
                args.provenance,
                args.command_json,
                args.global_artifacts_json,
                args.started_at,
                args.output,
            )
            if not all(required):
                raise OpenDDEMappingError("missing required arguments for --attest-runtime")
            registry = json.loads(args.registry.read_text(encoding="utf-8"))
            provenance = json.loads(args.provenance.read_text(encoding="utf-8"))
            command = json.loads(args.command_json.read_text(encoding="utf-8"))
            global_artifacts = json.loads(args.global_artifacts_json.read_text(encoding="utf-8"))
            attestation = build_sealed_opendde_runtime_attestation(
                registry=registry,
                image_receipt_path=args.image_receipt,
                runtime_image=args.runtime_image,
                checkpoint=args.checkpoint,
                build_provenance=provenance,
                wrapper=args.wrapper,
                execution_receipt_path=args.execution_receipt,
                command=command,
                global_artifacts=global_artifacts,
                started_at=args.started_at,
            )
            _write_sealed_json(args.output, attestation)
            return

        if not all((args.request, args.snapshots, args.native_root, args.runtime, args.out)):
            raise OpenDDEMappingError(
                "--request, --snapshots, --native-root, --runtime, and --out are required"
            )
        request = json.loads(args.request.read_text(encoding="utf-8"))
        snapshots = json.loads(args.snapshots.read_text(encoding="utf-8"))
        runtime = json.loads(args.runtime.read_text(encoding="utf-8"))
        finalize_opendde(request, snapshots, args.native_root, args.out, runtime)
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError, OpenDDEMappingError) as exc:
        parser.exit(2, f"OpenDDE CM finalization failed: {exc}\n")


if __name__ == "__main__":
    main()
