#!/usr/bin/env python3
"""Read one bounded peak-preserving waveform from a read-only mounted indexed BLOW5 source."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from lib.ont_runtime_common import (
    HEX64,
    downsample_minmax_envelope,
    sha256_file,
    write_json,
)


def _check_file(
    path: Path,
    *,
    expected_sha256: str | None,
    expected_size: int | None,
    verify_sha256: bool,
    label: str,
) -> dict[str, int | str]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} must be a regular file")
    size = int(path.stat().st_size)
    if expected_size is not None and size != expected_size:
        raise ValueError(f"{label} size diverged")
    digest = expected_sha256 or ""
    if verify_sha256 or not digest:
        actual_sha256 = sha256_file(path)
        if expected_sha256 and actual_sha256 != expected_sha256:
            raise ValueError(f"{label} digest diverged")
        digest = actual_sha256
    elif HEX64.fullmatch(digest) is None:
        raise ValueError(f"{label} expected SHA-256 is invalid")
    return {"sha256": digest, "bytes": size}


def _write_output(path: Path, payload: dict[str, object]) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("waveform output path cannot be a symlink")
    write_json(path, payload, indent=None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--blow5", required=True, type=Path)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--read-id", required=True)
    parser.add_argument("--max-samples", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--expected-blow5-sha256", default=None)
    parser.add_argument("--expected-blow5-size", type=int, default=None)
    parser.add_argument("--expected-index-sha256", default=None)
    parser.add_argument("--expected-index-size", type=int, default=None)
    parser.add_argument("--verify-sha256", action="store_true")
    args = parser.parse_args()
    if args.max_samples < 1 or args.max_samples > 20_000:
        raise ValueError("max-samples exceeds the bounded waveform contract")

    import pyslow5

    blow5_identity = _check_file(
        args.blow5,
        expected_sha256=args.expected_blow5_sha256,
        expected_size=args.expected_blow5_size,
        verify_sha256=args.verify_sha256,
        label="BLOW5",
    )
    index_identity = _check_file(
        args.index,
        expected_sha256=args.expected_index_sha256,
        expected_size=args.expected_index_size,
        verify_sha256=args.verify_sha256,
        label="BLOW5 index",
    )

    slow5 = None
    temp_dir: Path | None = None
    try:
        target_blow5 = args.blow5
        expected_adjacent = Path(f"{args.blow5}.idx")
        if not expected_adjacent.exists() or expected_adjacent.resolve() != args.index.resolve():
            temp_dir = Path(tempfile.mkdtemp(prefix=".ont-waveform-", dir=str(args.output.parent)))
            target_blow5 = temp_dir / "source.blow5"
            target_blow5.symlink_to(args.blow5.resolve())
            (temp_dir / "source.blow5.idx").symlink_to(args.index.resolve())
        slow5 = pyslow5.Open(str(target_blow5), "r")
        read = slow5.get_read(args.read_id, pA=True)
        if read is None:
            raise KeyError("read ID is absent from indexed BLOW5")
        signal = read.get("signal")
        if signal is None:
            raise ValueError("BLOW5 read lacks signal")
    finally:
        if slow5 is not None:
            slow5.close()
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)

    full_count = int(len(signal))
    bounded, positions, stride = downsample_minmax_envelope(signal, args.max_samples)
    receipt = {
        "schema": "bms.ont.raw-waveform.v1",
        "read_id": args.read_id,
        "sample_count": full_count,
        "returned_sample_count": len(bounded),
        "stride": stride,
        "downsampling": "minmax_envelope" if full_count > args.max_samples else "none",
        "sample_positions": positions,
        "units": "pA",
        "samples": bounded,
        "source_identity": {"blow5": blow5_identity, "index": index_identity},
    }
    _write_output(args.output, receipt)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}), file=sys.stderr)
        raise SystemExit(2)
