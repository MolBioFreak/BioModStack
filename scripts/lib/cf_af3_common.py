#!/usr/bin/env python3
"""Shared two-stage colabfold-cuda (cf-af3) helper for Protenix v2 and OpenDDE v2.

Enforces untouched upstream colabfold-cuda safety and scientific invariants:
- Read-only (:ro) weight mount safety: NEVER invokes standalone `cf-af3 --job=...`
  (which touches `.fetch.lock` / `.localfold-fetch.lock`). Always uses direct
  two-stage execution:
    1) `af3-featurise <work-dir> --no-weights --family=<family> --job=<ephemeral.json> --ccd=<components.cif>`
    2) `cf-af3 <work-dir> --bundle=<pre-decompressed-dir> --family=<family> --fold --fast ...`
- Authors' recommended sampler defaults (`--update=exponential --schedule=geometric`,
  churn ON, FP8 enabled by default on sm_89/sm_120 unless `--no-fp8`).
- Off-by-one `--recycles`: `max(0, n_cycle - 1)` (e.g. `n_cycle=10` -> `--recycles=9`).
- Always passes `--seeds=<csv>` on the CLI because `af3-featurise` ignores `modelSeeds[1:]`.
- Multi-GPU multi-seed trap (`af3.cu:528`): when `family == "protenix2"` and
  `gpus > 1` and `len(seeds) > 1`, invokes `cf-af3` once per seed so each seed
  retains independent trunk MSA draws and MC dropout, then merges outputs cleanly
  into `<out_dir>/<task>/seed_<seed>/predictions/`.
- Ephemeral task-local A3M sanitization ONLY (never mutating sealed controller files).
- Explicit `"templates": []` on every protein entity (NEVER templates).
"""
from __future__ import annotations

import copy
import csv
import gzip
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

COLABFOLD_CUDA_UPSTREAM_REPO = "https://github.com/sokrypton/colabfold-cuda"
COLABFOLD_CUDA_COMMIT = "b3b5187eb624132aa8ab1593cad1dd4793c9d7d9"
COLABFOLD_CUDA_CPP_COMMIT = "f7a6a02f043b9c9359488ee9d84ba2dfc53c2b23"
COLABFOLD_CUDA_PATCH_SET_SHA256 = "b0beef8af34d9975c4a3e6e8da8036f9febaaedebb7a7103df5ded7f21fbb150"
DIALECT_AF3 = "colabfold_cuda_af3_v1"

DEFAULT_CF_WEIGHTS_DIR = Path("/cf_weights")
DEFAULT_UPDATE = "exponential"
DEFAULT_SCHEDULE = "geometric"

FAMILY_BUNDLES: dict[str, tuple[str, str]] = {
    "protenix2": ("af3am-protenix2", "protenix2.int8.bin.zst"),
    "opendde_v2": ("af3am-opendde_v2", "opendde_v2.int8.bin.zst"),
}

DIALECT_PYTORCH_AF3 = "pytorch_af3"
AF3_ROLE_COORDINATES = "coordinates"
AF3_ROLE_SUMMARY = "summary"
AF3_ROLE_FULL_DETAIL = "full_detail"
AF3_ROLES = (AF3_ROLE_COORDINATES, AF3_ROLE_SUMMARY, AF3_ROLE_FULL_DETAIL)

_MAX_SEED = 2**32 - 1
_SEED_DIR_RE = re.compile(r"^seed_(\d+)\Z")
_CF_SEED_SAMPLE_STEM_RE = re.compile(r"^(.+)_seed(\d+)_sample(\d+)\Z")
_CF_SAMPLE_STEM_RE = re.compile(r"^(.+)_sample(\d+)\Z")
_PT_CIF_RE = re.compile(r"^([^/\\]+)_sample_(\d+)\.cif\Z")
_PT_SUMMARY_RE = re.compile(r"^([^/\\]+)_summary_confidence_sample_(\d+)\.json\Z")
_PT_FULL_RE = re.compile(r"^([^/\\]+)_full_data_sample_(\d+)\.json\Z")
_SEED_SAMPLE_RE = re.compile(r"^([^/\\]+)_seed(\d+)_sample(\d+)(?:_(summary_confidences|confidences)\.json|\.cif)\Z")
_SAMPLE_RE = re.compile(r"^([^/\\]+)_sample(\d+)(?:_(summary_confidences|confidences)\.json|\.cif)\Z")


def is_cf_af3_summary_filename(name: str) -> bool:
    """Return True iff basename is an exact cf-af3 summary JSON (*_summary_confidences.json)."""
    if not isinstance(name, str) or "/" in name or "\\" in name:
        return False
    suffix = "_summary_confidences.json"
    return name.endswith(suffix) and len(name) > len(suffix)


def is_cf_af3_full_detail_filename(name: str) -> bool:
    """Return True iff basename is an exact cf-af3 full-detail JSON (*_confidences.json, NEVER *_summary_confidences.json)."""
    if not isinstance(name, str) or "/" in name or "\\" in name:
        return False
    if name.endswith("_summary_confidences.json"):
        return False
    suffix = "_confidences.json"
    return name.endswith(suffix) and len(name) > len(suffix)


def resolve_exact_af3_role_names(structure_name: str, *, dialect: str | None = None) -> dict[str, str]:
    """Resolve exact sibling filenames for coordinates, summary, and full_detail from a CIF basename."""
    if not isinstance(structure_name, str) or not structure_name or "/" in structure_name or "\\" in structure_name:
        raise ValueError(f"not a plain AF3 structure filename: {structure_name!r}")
    if not structure_name.endswith(".cif") or len(structure_name) <= 4:
        raise ValueError(f"not a native AF3 mmCIF structure name: {structure_name!r}")

    if dialect == DIALECT_AF3:
        stem = structure_name[:-4]
        summary = f"{stem}_summary_confidences.json"
        full_detail = f"{stem}_confidences.json"
    elif dialect == DIALECT_PYTORCH_AF3:
        match = _PT_CIF_RE.fullmatch(structure_name)
        if match is None:
            raise ValueError(f"not a native PyTorch AF3 structure name: {structure_name!r}")
        sample_base, rank = match.groups()
        summary = f"{sample_base}_summary_confidence_sample_{rank}.json"
        full_detail = f"{sample_base}_full_data_sample_{rank}.json"
    elif dialect is None:
        pt_match = _PT_CIF_RE.fullmatch(structure_name)
        if pt_match is not None:
            sample_base, rank = pt_match.groups()
            summary = f"{sample_base}_summary_confidence_sample_{rank}.json"
            full_detail = f"{sample_base}_full_data_sample_{rank}.json"
        else:
            stem = structure_name[:-4]
            summary = f"{stem}_summary_confidences.json"
            full_detail = f"{stem}_confidences.json"
    else:
        raise ValueError(f"unsupported AF3 producer dialect: {dialect!r}")

    if summary == full_detail:
        raise ValueError(f"ambiguous AF3 role filenames for {structure_name!r}")
    return {
        AF3_ROLE_COORDINATES: structure_name,
        AF3_ROLE_SUMMARY: summary,
        AF3_ROLE_FULL_DETAIL: full_detail,
    }


def parse_af3_role_filename(
    name: str,
    *,
    dialect: str | None = None,
    parent_seed: int | None = None,
) -> dict[str, Any] | None:
    """Classify one AF3 output basename into exact role, sample stem, seed, and sample index."""
    if not isinstance(name, str) or not name or "/" in name or "\\" in name:
        return None

    if dialect != DIALECT_AF3:
        for regex, role in (
            (_PT_CIF_RE, AF3_ROLE_COORDINATES),
            (_PT_SUMMARY_RE, AF3_ROLE_SUMMARY),
            (_PT_FULL_RE, AF3_ROLE_FULL_DETAIL),
        ):
            m = regex.fullmatch(name)
            if m is not None:
                base, sample_s = m.groups()
                sample_idx = int(sample_s)
                return {
                    "role": role,
                    "stem": f"{base}_sample_{sample_idx}",
                    "task_stem": base,
                    "seed": parent_seed,
                    "sample": sample_idx,
                    "dialect": DIALECT_PYTORCH_AF3,
                    "filename": name,
                }
        if dialect == DIALECT_PYTORCH_AF3:
            return None

    # Check _summary_confidences.json strictly BEFORE _confidences.json.
    role: str | None = None
    stem = ""
    if is_cf_af3_summary_filename(name):
        role = AF3_ROLE_SUMMARY
        stem = name[: -len("_summary_confidences.json")]
    elif is_cf_af3_full_detail_filename(name):
        role = AF3_ROLE_FULL_DETAIL
        stem = name[: -len("_confidences.json")]
    elif name.endswith(".cif") and len(name) > 4:
        role = AF3_ROLE_COORDINATES
        stem = name[:-4]
    else:
        return None

    if not stem:
        return None
    m_seed_sample = _CF_SEED_SAMPLE_STEM_RE.fullmatch(stem)
    if m_seed_sample is not None:
        task_stem = m_seed_sample.group(1)
        file_seed = int(m_seed_sample.group(2))
        if parent_seed is not None and parent_seed != file_seed:
            raise ValueError(
                f"conflicting seed identity for {name!r}: directory seed_{parent_seed} vs filename seed{file_seed}"
            )
        return {
            "role": role,
            "stem": stem,
            "task_stem": task_stem,
            "seed": file_seed,
            "sample": int(m_seed_sample.group(3)),
            "dialect": DIALECT_AF3,
            "filename": name,
        }
    m_sample = _CF_SAMPLE_STEM_RE.fullmatch(stem)
    if m_sample is not None:
        return {
            "role": role,
            "stem": stem,
            "task_stem": m_sample.group(1),
            "seed": parent_seed,
            "sample": int(m_sample.group(2)),
            "dialect": DIALECT_AF3,
            "filename": name,
        }
    return {
        "role": role,
        "stem": stem,
        "task_stem": stem,
        "seed": parent_seed,
        "sample": 0,
        "dialect": DIALECT_AF3,
        "filename": name,
    }


def extract_seed_and_sample(
    relative_path: str | Path,
    *,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Extract and cross-check directory seed_<S> against filename seed/sample/role."""
    p = Path(relative_path)
    dir_seeds: list[int] = []
    for part in p.parts[:-1]:
        m = _SEED_DIR_RE.fullmatch(part)
        if m is not None:
            dir_seeds.append(int(m.group(1)))
    if len(set(dir_seeds)) > 1:
        raise ValueError(f"conflicting seed directories in path: {p.as_posix()!r}")
    dir_seed = dir_seeds[0] if dir_seeds else None
    parsed = parse_af3_role_filename(p.name, dialect=dialect, parent_seed=dir_seed)
    if parsed is None:
        raise ValueError(f"unrecognized AF3 output filename: {p.as_posix()!r}")
    return parsed


def inspect_af3_predictions_roles(
    root: Path | str,
    *,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Inspect an AF3 predictions tree and resolve exact per-sample roles independently.

    Guarantees *_summary_confidences.json is NEVER classified as full_detail
    (*_confidences.json), skips symlinks, and reports missing optional roles
    without conflating them with a failed prediction.
    """
    root_path = Path(root).resolve(strict=True)
    if not root_path.is_dir():
        raise ValueError(f"AF3 predictions root is not a directory: {root_path}")

    all_files = sorted(
        (
            p
            for p in root_path.rglob("*")
            if p.is_file() and not p.is_symlink() and p.resolve(strict=True).is_relative_to(root_path)
        ),
        key=lambda item: item.relative_to(root_path).as_posix(),
    )
    by_rel: dict[str, Path] = {p.relative_to(root_path).as_posix(): p for p in all_files}

    samples: list[dict[str, Any]] = []
    coordinate_paths: list[str] = []
    summary_paths: list[str] = []
    full_detail_paths: list[str] = []
    bound_paths: set[str] = set()

    for rel_posix, path in by_rel.items():
        if path.suffix.lower() != ".cif":
            continue
        parsed = extract_seed_and_sample(rel_posix, dialect=dialect)
        role_names = resolve_exact_af3_role_names(path.name, dialect=dialect)
        parent_rel = Path(rel_posix).parent

        def _rel_sibling(fname: str) -> str:
            return fname if parent_rel == Path(".") else (parent_rel / fname).as_posix()

        summary_rel = _rel_sibling(role_names[AF3_ROLE_SUMMARY])
        full_rel = _rel_sibling(role_names[AF3_ROLE_FULL_DETAIL])

        summary_file = by_rel.get(summary_rel)
        full_file = by_rel.get(full_rel)

        coordinate_paths.append(rel_posix)
        bound_paths.add(rel_posix)
        coord_size = path.stat().st_size
        roles_map: dict[str, dict[str, Any]] = {
            AF3_ROLE_COORDINATES: {
                "state": "present" if coord_size > 0 else "empty",
                "relative_path": rel_posix,
                "size_bytes": coord_size,
            },
        }
        available_roles = [AF3_ROLE_COORDINATES]
        missing_roles: list[str] = []

        if summary_file is not None:
            summary_paths.append(summary_rel)
            bound_paths.add(summary_rel)
            sz = summary_file.stat().st_size
            roles_map[AF3_ROLE_SUMMARY] = {
                "state": "present" if sz > 0 else "empty",
                "relative_path": summary_rel,
                "size_bytes": sz,
            }
            available_roles.append(AF3_ROLE_SUMMARY)
        else:
            roles_map[AF3_ROLE_SUMMARY] = {
                "state": "absent",
                "relative_path": None,
                "expected_relative_path": summary_rel,
                "size_bytes": None,
            }
            missing_roles.append(AF3_ROLE_SUMMARY)

        if full_file is not None:
            full_detail_paths.append(full_rel)
            bound_paths.add(full_rel)
            sz = full_file.stat().st_size
            roles_map[AF3_ROLE_FULL_DETAIL] = {
                "state": "present" if sz > 0 else "empty",
                "relative_path": full_rel,
                "size_bytes": sz,
            }
            available_roles.append(AF3_ROLE_FULL_DETAIL)
        else:
            roles_map[AF3_ROLE_FULL_DETAIL] = {
                "state": "absent",
                "relative_path": None,
                "expected_relative_path": full_rel,
                "size_bytes": None,
            }
            missing_roles.append(AF3_ROLE_FULL_DETAIL)

        samples.append({
            "relative_dir": "" if parent_rel == Path(".") else parent_rel.as_posix(),
            "stem": parsed["stem"],
            "task_stem": parsed["task_stem"],
            "seed": parsed["seed"],
            "sample": parsed["sample"],
            "dialect": parsed["dialect"],
            "coordinates": rel_posix,
            "summary": summary_rel if summary_file is not None else None,
            "full_detail": full_rel if full_file is not None else None,
            "available_roles": available_roles,
            "missing_roles": missing_roles,
            "roles": roles_map,
        })

    orphan_summary_paths: list[str] = []
    orphan_full_detail_paths: list[str] = []
    for rel_posix in by_rel:
        if rel_posix in bound_paths:
            continue
        try:
            parsed = extract_seed_and_sample(rel_posix, dialect=dialect)
        except ValueError:
            continue
        if parsed["role"] == AF3_ROLE_SUMMARY:
            orphan_summary_paths.append(rel_posix)
        elif parsed["role"] == AF3_ROLE_FULL_DETAIL:
            orphan_full_detail_paths.append(rel_posix)

    return {
        "root": str(root_path),
        "dialect": dialect,
        "samples": samples,
        "coordinate_paths": coordinate_paths,
        "summary_paths": summary_paths,
        "full_detail_paths": full_detail_paths,
        "orphan_summary_paths": orphan_summary_paths,
        "orphan_full_detail_paths": orphan_full_detail_paths,
        "counts": {
            "coordinates": len(coordinate_paths),
            "summary": len(summary_paths),
            "full_detail": len(full_detail_paths),
            "orphan_summary": len(orphan_summary_paths),
            "orphan_full_detail": len(orphan_full_detail_paths),
        },
    }


def parse_bool(value: Any, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    norm = str(value).strip().lower()
    if norm in {"1", "true", "yes", "on"}:
        return True
    if norm in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean value: {value!r}")


def parse_seeds(raw: Any, *, default: str = "42") -> list[int]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = default
    items = raw if isinstance(raw, (list, tuple)) else [t.strip() for t in str(raw).split(",") if t.strip()]
    seeds: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise ValueError(f"Seed must be an integer, not bool: {item!r}")
        if isinstance(item, int):
            val = item
        elif isinstance(item, str) and item.strip().isdecimal():
            val = int(item.strip())
        else:
            raise ValueError(f"Invalid seed value: {item!r}")
        if not 0 <= val <= _MAX_SEED:
            raise ValueError(f"Seed out of range [0, {_MAX_SEED}]: {val}")
        seeds.append(val)
    if not seeds:
        raise ValueError("At least one integer seed is required")
    return seeds


def cycles_to_recycles(n_cycle: int) -> int:
    """Convert Protenix/OpenDDE total trunk passes (`n_cycle`) to `cf-af3 --recycles`."""
    cycles = int(n_cycle)
    if cycles < 1:
        raise ValueError(f"n_cycle must be >= 1, got {n_cycle!r}")
    return max(0, cycles - 1)


def resolve_bundle_dir(
    family: str,
    *,
    cf_weights_dir: Path | str = DEFAULT_CF_WEIGHTS_DIR,
    bundle_dir: Path | str | None = None,
    verify_exists: bool = True,
) -> Path:
    if family not in FAMILY_BUNDLES:
        raise ValueError(f"Unsupported cf-af3 family {family!r}; expected one of {sorted(FAMILY_BUNDLES)}")
    sub_dir, blob_name = FAMILY_BUNDLES[family]
    if bundle_dir is not None and str(bundle_dir).strip():
        resolved = Path(bundle_dir)
    else:
        base = Path(cf_weights_dir)
        resolved = base / sub_dir if base.name != sub_dir else base
    if verify_exists:
        raw_done = resolved / f"{blob_name}.raw" / "done"
        if not resolved.is_dir():
            raise FileNotFoundError(f"Missing pre-decompressed colabfold-cuda bundle dir for {family}: {resolved}")
        if not raw_done.is_file():
            raise FileNotFoundError(
                f"Pre-decompressed marker missing for {family} on read-only mount: {raw_done}"
            )
    return resolved


def resolve_ccd_path(
    ccd_path: Path | str | None = None,
    *,
    family: str = "protenix2",
    verify_exists: bool = True,
) -> Path:
    if ccd_path is not None and str(ccd_path).strip():
        candidate = Path(ccd_path)
        if verify_exists and not candidate.is_file():
            raise FileNotFoundError(f"Explicit CCD components.cif not found: {candidate}")
        return candidate

    weights_roots: list[Path] = []
    for env_key in ("BMS_WEIGHTS_ROOT", "BMS_WEIGHTS_DIR"):
        raw_val = os.environ.get(env_key, "").strip()
        if raw_val:
            weights_roots.append(Path(raw_val).expanduser())
    for env_key in ("BMS_DATA_ROOT", "BMS_DATA_DIR", "BMS_DATA"):
        raw_val = os.environ.get(env_key, "").strip()
        if raw_val:
            weights_roots.append(Path(raw_val).expanduser() / "weights")
    weights_roots.append(Path.home() / ".biomodstack" / "weights")

    env_ccd = os.environ.get("BMS_CF_CCD_PATH", "").strip()
    extra_prefix = [Path(env_ccd).expanduser()] if env_ccd else []
    if family == "opendde_v2":
        search_order = (
            *extra_prefix,
            Path("/opendde_weights/common/components.cif"),
            Path("/protenix_weights/common/components.cif"),
            Path("/cf_weights/common/components.cif"),
            Path("/weights/opendde/common/components.cif"),
            Path("/weights/protenix/common/components.cif"),
            *(
                root / rel
                for root in weights_roots
                for rel in ("opendde/common/components.cif", "protenix/common/components.cif")
            ),
        )
    else:
        search_order = (
            *extra_prefix,
            Path("/protenix_weights/common/components.cif"),
            Path("/opendde_weights/common/components.cif"),
            Path("/cf_weights/common/components.cif"),
            Path("/weights/protenix/common/components.cif"),
            Path("/weights/opendde/common/components.cif"),
            *(
                root / rel
                for root in weights_roots
                for rel in ("protenix/common/components.cif", "opendde/common/components.cif")
            ),
        )
    for candidate in search_order:
        if candidate.is_file():
            return candidate
    if not verify_exists:
        return search_order[0]
    raise FileNotFoundError(
        "Offline CCD components.cif not found in any mounted location: "
        + ", ".join(str(p) for p in search_order)
    )


def sanitize_a3m_text(raw_text: str, *, query_sequence: str | None = None) -> str:
    """Sanitize A3M content in memory into an ephemeral task-local string.

    - Strips NUL (`\\x00`) bytes.
    - Strips `.` insertion dots and all intra-sequence whitespace from sequence
      lines while preserving uppercase letters, lowercase insertions, and `-` gaps.
    - Replaces empty `>` headers with `>seq_<idx>`.
    Never mutates any source file on disk.
    """
    cleaned = raw_text.replace("\x00", "")
    records: list[tuple[str, list[str]]] = []
    current_header: str | None = None
    current_seq: list[str] = []
    seq_idx = 0

    for raw_line in cleaned.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith(">"):
            if current_header is not None:
                seq_str = "".join(current_seq)
                if seq_str:
                    records.append((current_header, [seq_str]))
            header_body = stripped[1:].strip()
            current_header = header_body if header_body else f"seq_{seq_idx}"
            current_seq = []
            seq_idx += 1
        else:
            # Strip intra-sequence whitespace and '.' insertion dots; preserve A-Z, a-z, '-'
            seq_piece = "".join(stripped.split()).replace(".", "")
            if seq_piece:
                if current_header is None:
                    current_header = f"seq_{seq_idx}"
                    seq_idx += 1
                current_seq.append(seq_piece)

    if current_header is not None:
        seq_str = "".join(current_seq)
        if seq_str:
            records.append((current_header, [seq_str]))

    if not records:
        if query_sequence is not None and query_sequence.strip():
            return f">query\n{query_sequence.strip()}\n"
        return ""

    out_lines: list[str] = []
    for header, parts in records:
        out_lines.append(f">{header}")
        out_lines.append("".join(parts))
    return "\n".join(out_lines) + "\n"


def read_a3m_file_sanitized(path: Path | str, *, query_sequence: str | None = None) -> str:
    src = Path(path)
    if str(src).endswith(".gz"):
        with gzip.open(src, "rb") as handle:
            raw_bytes = handle.read()
    else:
        raw_bytes = src.read_bytes()
    raw_text = raw_bytes.replace(b"\x00", b"").decode("utf-8", errors="replace")
    return sanitize_a3m_text(raw_text, query_sequence=query_sequence)


class _ChainIdAllocator:
    """Allocate canonical AF3 chain IDs (A..Z, AA..AZ, ...) avoiding collisions."""

    def __init__(self, reserved: set[str] | None = None) -> None:
        self._used: set[str] = set(reserved or ())
        self._cursor = 0

    @staticmethod
    def _index_to_label(index: int) -> str:
        # 0..25 -> A..Z, 26..51 -> AA..AZ, ...
        chars: list[str] = []
        n = index
        while True:
            chars.append(chr(ord("A") + (n % 26)))
            n = n // 26 - 1
            if n < 0:
                break
        return "".join(reversed(chars))

    def allocate(self, explicit_id: Any, count: int) -> list[str]:
        if explicit_id is not None:
            if isinstance(explicit_id, str) and explicit_id.strip():
                ids = [explicit_id.strip()]
            elif isinstance(explicit_id, list) and all(isinstance(x, str) and x.strip() for x in explicit_id):
                ids = [x.strip() for x in explicit_id]
            else:
                ids = []
            if len(ids) == count:
                self._used.update(ids)
                return ids
        allocated: list[str] = []
        while len(allocated) < count:
            candidate = self._index_to_label(self._cursor)
            self._cursor += 1
            if candidate not in self._used:
                self._used.add(candidate)
                allocated.append(candidate)
        return allocated


def _strip_ccd_prefix(code: str) -> str:
    token = str(code or "").strip()
    if token.upper().startswith("CCD_"):
        return token[4:].strip()
    return token


def _resolve_msa_file(raw_path: Any, base_dir: Path | None) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    p = Path(raw_path.strip())
    if p.is_file():
        return p
    if base_dir is not None and not p.is_absolute():
        alt = base_dir / p
        if alt.is_file():
            return alt
    try:
        from services.storage_paths import resolve_storage_path
        resolved = resolve_storage_path(raw_path.strip())
        if resolved.is_file():
            return resolved
    except Exception:
        pass
    raise FileNotFoundError(f"Referenced MSA file does not exist: {raw_path}")


def _extract_protein_msas(
    chain: dict[str, Any],
    *,
    sequence: str,
    use_msa: bool,
    base_dir: Path | None,
) -> tuple[str, str]:
    """Return ephemeral sanitized (unpairedMsa, pairedMsa) strings for a protein chain."""
    if not use_msa:
        return f">query\n{sequence}\n", ""

    unpaired_text: str | None = None
    paired_text: str | None = None

    # 1. Explicit inline strings take precedence if present and non-empty
    if isinstance(chain.get("unpairedMsa"), str):
        unpaired_text = sanitize_a3m_text(chain["unpairedMsa"], query_sequence=sequence)
    if isinstance(chain.get("pairedMsa"), str):
        paired_text = sanitize_a3m_text(chain["pairedMsa"], query_sequence=None)

    # 2. Explicit path fields (unpairedMsaPath / pairedMsaPath)
    if unpaired_text is None:
        up_path = _resolve_msa_file(chain.get("unpairedMsaPath"), base_dir)
        if up_path is not None:
            unpaired_text = read_a3m_file_sanitized(up_path, query_sequence=sequence)
    if paired_text is None:
        p_path = _resolve_msa_file(chain.get("pairedMsaPath"), base_dir)
        if p_path is not None:
            paired_text = read_a3m_file_sanitized(p_path, query_sequence=None)

    # 3. Precomputed directory fallback (msa.precomputed_msa_dir)
    msa_info = chain.get("msa")
    if isinstance(msa_info, dict) and isinstance(msa_info.get("precomputed_msa_dir"), str) and msa_info["precomputed_msa_dir"].strip():
        pre_dir = Path(msa_info["precomputed_msa_dir"].strip())
        if not pre_dir.is_dir() and base_dir is not None and not pre_dir.is_absolute():
            alt = base_dir / pre_dir
            if alt.is_dir():
                pre_dir = alt
        if pre_dir.is_dir():
            if unpaired_text is None:
                for fname in ("non_pairing.a3m", "non_pairing.a3m.gz"):
                    cand = pre_dir / fname
                    if cand.is_file():
                        unpaired_text = read_a3m_file_sanitized(cand, query_sequence=sequence)
                        break
            if paired_text is None:
                for fname in ("pairing.a3m", "pairing.a3m.gz"):
                    cand = pre_dir / fname
                    if cand.is_file():
                        paired_text = read_a3m_file_sanitized(cand, query_sequence=None)
                        break

    if unpaired_text is None or not unpaired_text.strip():
        unpaired_text = f">query\n{sequence}\n"
    if paired_text is None:
        paired_text = ""
    return unpaired_text, paired_text


def _convert_covalent_bonds(
    raw_bonds: Any,
    entity_copy_ids: list[list[str]],
) -> list[list[list[Any]]]:
    if not raw_bonds:
        return []
    pairs: list[list[list[Any]]] = []
    for bond in raw_bonds:
        if not isinstance(bond, dict):
            raise ValueError(f"Unsupported covalent bond entry: {bond!r}")
        left_entity = int(bond.get("left_entity") or bond.get("entity1") or 0)
        right_entity = int(bond.get("right_entity") or bond.get("entity2") or 0)
        left_pos = int(bond.get("left_position") or bond.get("position1") or 0)
        right_pos = int(bond.get("right_position") or bond.get("position2") or 0)
        left_atom = bond.get("left_atom") if "left_atom" in bond else bond.get("atom1")
        right_atom = bond.get("right_atom") if "right_atom" in bond else bond.get("atom2")
        left_copy = bond.get("left_copy") if "left_copy" in bond else bond.get("copy1")
        right_copy = bond.get("right_copy") if "right_copy" in bond else bond.get("copy2")

        if left_entity < 1 or left_entity > len(entity_copy_ids):
            raise ValueError(f"covalent bond left_entity {left_entity} out of range 1..{len(entity_copy_ids)}")
        if right_entity < 1 or right_entity > len(entity_copy_ids):
            raise ValueError(f"covalent bond right_entity {right_entity} out of range 1..{len(entity_copy_ids)}")
        if left_pos < 1 or right_pos < 1:
            raise ValueError(f"covalent bond positions must be >= 1: {bond!r}")
        if left_atom is None or right_atom is None:
            raise ValueError(f"covalent bond missing atom names: {bond!r}")

        left_chains = (
            [entity_copy_ids[left_entity - 1][int(left_copy) - 1]]
            if left_copy is not None
            else list(entity_copy_ids[left_entity - 1])
        )
        right_chains = (
            [entity_copy_ids[right_entity - 1][int(right_copy) - 1]]
            if right_copy is not None
            else list(entity_copy_ids[right_entity - 1])
        )
        if len(left_chains) != len(right_chains):
            raise ValueError(
                f"covalent bond copy count mismatch: left={len(left_chains)} right={len(right_chains)}"
            )
        for lc, rc in zip(left_chains, right_chains, strict=True):
            pairs.append([[lc, left_pos, str(left_atom)], [rc, right_pos, str(right_atom)]])
    return pairs


def convert_bms_task_to_af3_job(
    task: dict[str, Any],
    *,
    seeds: Sequence[int] | None = None,
    use_msa: bool = True,
    input_base_dir: Path | None = None,
) -> dict[str, Any]:
    """Convert one BMS Protenix/OpenDDE task dict into an `alphafold3` v1 job dict.

    Supports proteinChain/protein, dnaSequence/dna, rnaSequence/rna, ligand (CCD/SMILES),
    ion (emitted as AF3 ligand with `ccdCodes`), modifications, and covalent_bonds ->
    `bondedAtomPairs`. Always sets `"templates": []` explicitly on protein chains.
    """
    if not isinstance(task, dict):
        raise ValueError(f"Task entry must be a JSON object, got {type(task).__name__}")
    name = str(task.get("name") or "").strip()
    if not name:
        raise ValueError("Task entry missing non-empty 'name'")
    if name.casefold() == "err" or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"Unsafe task name for filesystem layout: {name!r}")

    effective_seeds = (
        parse_seeds(list(seeds))
        if seeds is not None
        else parse_seeds(task.get("modelSeeds"), default="42")
    )

    raw_sequences = task.get("sequences")
    if not isinstance(raw_sequences, list) or not raw_sequences:
        raise ValueError(f"Task {name!r} has empty or invalid 'sequences' list")

    # Pre-collect any explicit chain IDs so auto-allocated chains never collide.
    reserved_ids: set[str] = set()
    for wrapper in raw_sequences:
        if not isinstance(wrapper, dict) or len(wrapper) != 1:
            continue
        body = next(iter(wrapper.values()))
        if isinstance(body, dict) and body.get("id") is not None:
            raw_id = body["id"]
            if isinstance(raw_id, str) and raw_id.strip():
                reserved_ids.add(raw_id.strip())
            elif isinstance(raw_id, list):
                for item in raw_id:
                    if isinstance(item, str) and item.strip():
                        reserved_ids.add(item.strip())

    allocator = _ChainIdAllocator(reserved=reserved_ids)
    af3_sequences: list[dict[str, Any]] = []
    entity_copy_ids: list[list[str]] = []

    for wrapper in raw_sequences:
        if not isinstance(wrapper, dict) or len(wrapper) != 1:
            raise ValueError(f"Each sequence wrapper must have exactly one entity key: {wrapper!r}")
        kind, body = next(iter(wrapper.items()))
        if not isinstance(body, dict):
            raise ValueError(f"Entity {kind!r} body must be a JSON object")

        raw_id = body.get("id")
        if "count" in body and body["count"] is not None:
            count = int(body["count"])
        elif isinstance(raw_id, list):
            count = len(raw_id)
        else:
            count = 1
        if count < 1:
            raise ValueError(f"Entity {kind!r} count must be >= 1, got {count}")

        assigned_ids = allocator.allocate(raw_id, count)
        entity_copy_ids.append(assigned_ids)
        af3_id: str | list[str] = assigned_ids[0] if len(assigned_ids) == 1 else assigned_ids

        if kind in ("proteinChain", "protein"):
            seq = str(body.get("sequence") or "").strip().upper()
            if not seq:
                raise ValueError(f"Protein entity in task {name!r} has empty sequence")
            unpaired_msa, paired_msa = _extract_protein_msas(
                body,
                sequence=seq,
                use_msa=use_msa,
                base_dir=input_base_dir,
            )
            prot: dict[str, Any] = {
                "id": af3_id,
                "sequence": seq,
                "unpairedMsa": unpaired_msa,
                "pairedMsa": paired_msa,
                "templates": [],
            }
            raw_mods = body.get("modifications")
            if isinstance(raw_mods, list) and raw_mods:
                mods = []
                for mod in raw_mods:
                    if not isinstance(mod, dict):
                        raise ValueError(f"Invalid protein modification: {mod!r}")
                    ptm_type = _strip_ccd_prefix(mod.get("ptmType") or mod.get("ccd") or "")
                    ptm_pos = int(mod.get("ptmPosition") or mod.get("position") or 0)
                    if not ptm_type or ptm_pos < 1:
                        raise ValueError(f"Invalid protein modification entry: {mod!r}")
                    mods.append({"ptmType": ptm_type, "ptmPosition": ptm_pos})
                prot["modifications"] = mods
            af3_sequences.append({"protein": prot})

        elif kind in ("dnaSequence", "dna"):
            seq = str(body.get("sequence") or "").strip().upper()
            if not seq:
                raise ValueError(f"DNA entity in task {name!r} has empty sequence")
            dna: dict[str, Any] = {"id": af3_id, "sequence": seq}
            raw_mods = body.get("modifications")
            if isinstance(raw_mods, list) and raw_mods:
                mods = []
                for mod in raw_mods:
                    if not isinstance(mod, dict):
                        raise ValueError(f"Invalid DNA modification: {mod!r}")
                    mod_type = _strip_ccd_prefix(mod.get("modificationType") or mod.get("ccd") or "")
                    base_pos = int(mod.get("basePosition") or mod.get("position") or 0)
                    if not mod_type or base_pos < 1:
                        raise ValueError(f"Invalid DNA modification entry: {mod!r}")
                    mods.append({"modificationType": mod_type, "basePosition": base_pos})
                dna["modifications"] = mods
            af3_sequences.append({"dna": dna})

        elif kind in ("rnaSequence", "rna"):
            seq = str(body.get("sequence") or "").strip().upper()
            if not seq:
                raise ValueError(f"RNA entity in task {name!r} has empty sequence")
            rna: dict[str, Any] = {
                "id": af3_id,
                "sequence": seq,
                "unpairedMsa": "",
            }
            raw_mods = body.get("modifications")
            if isinstance(raw_mods, list) and raw_mods:
                mods = []
                for mod in raw_mods:
                    if not isinstance(mod, dict):
                        raise ValueError(f"Invalid RNA modification: {mod!r}")
                    mod_type = _strip_ccd_prefix(mod.get("modificationType") or mod.get("ccd") or "")
                    base_pos = int(mod.get("basePosition") or mod.get("position") or 0)
                    if not mod_type or base_pos < 1:
                        raise ValueError(f"Invalid RNA modification entry: {mod!r}")
                    mods.append({"modificationType": mod_type, "basePosition": base_pos})
                rna["modifications"] = mods
            af3_sequences.append({"rna": rna})

        elif kind == "ligand":
            lig_out: dict[str, Any] = {"id": af3_id}
            if isinstance(body.get("ccdCodes"), list) and body["ccdCodes"]:
                lig_out["ccdCodes"] = [_strip_ccd_prefix(c) for c in body["ccdCodes"]]
            elif isinstance(body.get("smiles"), str) and body["smiles"].strip():
                lig_out["smiles"] = body["smiles"].strip()
            else:
                raw_lig = str(body.get("ligand") or "").strip()
                if not raw_lig:
                    raise ValueError(f"Ligand entity in task {name!r} has empty ligand specification")
                if raw_lig.startswith("FILE_"):
                    raise ValueError(
                        f"FILE_ ligand ({raw_lig!r}) is not supported on the colabfold-cuda fast path"
                    )
                if raw_lig.upper().startswith("CCD_"):
                    codes = [part for part in raw_lig[4:].split("_") if part]
                    if not codes:
                        raise ValueError(f"Empty CCD ligand code in {raw_lig!r}")
                    lig_out["ccdCodes"] = codes
                else:
                    lig_out["smiles"] = raw_lig
            af3_sequences.append({"ligand": lig_out})

        elif kind == "ion":
            raw_ion = str(body.get("ion") or body.get("element") or body.get("ccd") or "").strip()
            ion_code = _strip_ccd_prefix(raw_ion).upper()
            if not ion_code:
                raise ValueError(f"Ion entity in task {name!r} has empty ion code")
            af3_sequences.append({"ligand": {"id": af3_id, "ccdCodes": [ion_code]}})

        else:
            raise ValueError(f"Unsupported entity type {kind!r} in task {name!r}")

    job: dict[str, Any] = {
        "name": name,
        "dialect": "alphafold3",
        "version": 1,
        "modelSeeds": effective_seeds,
        "sequences": af3_sequences,
    }

    bonded_pairs: list[list[list[Any]]] = []
    if isinstance(task.get("bondedAtomPairs"), list):
        bonded_pairs.extend(copy.deepcopy(task["bondedAtomPairs"]))
    if task.get("covalent_bonds"):
        bonded_pairs.extend(_convert_covalent_bonds(task["covalent_bonds"], entity_copy_ids))
    if bonded_pairs:
        job["bondedAtomPairs"] = bonded_pairs

    if "userCCD" in task and task["userCCD"]:
        job["userCCD"] = task["userCCD"]

    return job


def build_featurise_cmd(
    *,
    featurise_bin: str,
    work_dir: Path,
    family: str,
    job_json: Path,
    ccd_path: Path,
) -> list[str]:
    return [
        featurise_bin,
        str(work_dir),
        "--no-weights",
        f"--family={family}",
        f"--job={job_json}",
        f"--ccd={ccd_path}",
    ]


def build_cf_af3_serve_server_cmd(
    *,
    cf_af3_bin: str,
    bundle_dir: Path,
    family: str,
    serve_dir: Path,
    no_fp8: bool = False,
    update: str = DEFAULT_UPDATE,
    schedule: str = DEFAULT_SCHEDULE,
) -> list[str]:
    """Build single-GPU resident `cf-af3 --serve=<dir>` command on :ro weights."""
    if family not in FAMILY_BUNDLES:
        raise ValueError(f"Unsupported cf-af3 serve family: {family!r}")
    cmd = [
        cf_af3_bin,
        "-",
        f"--bundle={bundle_dir}",
        f"--family={family}",
        "--fold",
        "--fast",
        f"--update={update}",
        f"--schedule={schedule}",
    ]
    if no_fp8:
        cmd.append("--no-fp8")
    cmd.append(f"--serve={serve_dir}")
    return cmd


def build_cf_af3_serve_job_flags(
    *,
    recycles: int,
    samples: int,
    steps: int,
    seeds: Sequence[int],
    out_cif: Path,
) -> list[str]:
    """Build per-job CLI flag lines for a `cf-af3 --serve` `.job` file."""
    seed_csv = ",".join(str(int(s)) for s in seeds)
    return [
        f"--recycles={int(recycles)}",
        f"--samples={int(samples)}",
        f"--steps={int(steps)}",
        f"--seeds={seed_csv}",
        f"--out={out_cif}",
    ]


def build_cf_af3_cmd(
    *,
    cf_af3_bin: str,
    work_dir: Path,
    bundle_dir: Path,
    family: str,
    recycles: int,
    samples: int,
    steps: int,
    seeds: Sequence[int],
    out_cif: Path,
    gpus: int = 1,
    no_fp8: bool = False,
    update: str = DEFAULT_UPDATE,
    schedule: str = DEFAULT_SCHEDULE,
) -> list[str]:
    if family == "opendde_v2" and gpus > 1:
        raise ValueError("opendde_v2 on colabfold-cuda is single-GPU only; multi-GPU CP routes to opendde.sif")
    seed_csv = ",".join(str(int(s)) for s in seeds)
    cmd = [
        cf_af3_bin,
        str(work_dir),
        f"--bundle={bundle_dir}",
        f"--family={family}",
        "--fold",
        "--fast",
        f"--update={update}",
        f"--schedule={schedule}",
    ]
    if family == "protenix2" and gpus > 1:
        cmd.append(f"--gpus={int(gpus)}")
    if no_fp8:
        cmd.append("--no-fp8")
    cmd.extend([
        f"--recycles={int(recycles)}",
        f"--samples={int(samples)}",
        f"--steps={int(steps)}",
        f"--seeds={seed_csv}",
        f"--out={out_cif}",
    ])
    return cmd


def _copy_untouched(src: Path, dst: Path) -> None:
    """Copy file bytes verbatim without rewriting or mutating content."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _stage_exact_role_files_for_stem(
    *,
    stage_dir: Path,
    stem: str,
    pred_dir: Path,
) -> list[Path]:
    """Copy coordinates, summary, and full_detail independently by exact stem+suffix."""
    role_names = resolve_exact_af3_role_names(f"{stem}.cif", dialect=DIALECT_AF3)
    copied: list[Path] = []
    for role in AF3_ROLES:
        src = stage_dir / role_names[role]
        if src.is_file() and not src.is_symlink():
            dst = pred_dir / src.name
            _copy_untouched(src, dst)
            copied.append(dst)
    return copied


def _stage_single_seed_outputs(
    *,
    stage_dir: Path,
    task_name: str,
    seed: int,
    out_task_dir: Path,
) -> list[Path]:
    """Preserve untouched cf-af3 files for one seed into `<task>/seed_<seed>/predictions/`."""
    pred_dir = out_task_dir / f"seed_{seed}" / "predictions"
    pred_dir.mkdir(parents=True, exist_ok=True)
    staged: list[Path] = []

    per_sample_stems: list[str] = []
    seen_stems: set[str] = set()
    for entry in sorted(stage_dir.iterdir(), key=lambda item: item.name):
        if not entry.is_file() or entry.is_symlink():
            continue
        parsed = parse_af3_role_filename(entry.name, dialect=DIALECT_AF3)
        if parsed is None or parsed["task_stem"] != task_name:
            continue
        if parsed["seed"] is not None and parsed["seed"] != int(seed):
            continue
        if parsed["stem"] == task_name:
            continue
        if parsed["stem"] not in seen_stems:
            seen_stems.add(parsed["stem"])
            per_sample_stems.append(parsed["stem"])

    if per_sample_stems:
        # Multi-sample output: copy every per-sample role verbatim by exact stem+suffix;
        # omit the duplicate top-level best-sample copy so sample count is exact.
        for stem in per_sample_stems:
            staged.extend(_stage_exact_role_files_for_stem(stage_dir=stage_dir, stem=stem, pred_dir=pred_dir))
    else:
        # Single-sample output: `<task>.cif`, `<task>_summary_confidences.json`, `<task>_confidences.json`.
        staged.extend(_stage_exact_role_files_for_stem(stage_dir=stage_dir, stem=task_name, pred_dir=pred_dir))

    ranking_csv = stage_dir / f"{task_name}_ranking_scores.csv"
    if ranking_csv.is_file() and not ranking_csv.is_symlink():
        dst = pred_dir / ranking_csv.name
        _copy_untouched(ranking_csv, dst)
        staged.append(dst)

    return staged


def _stage_multiseed_outputs(
    *,
    stage_dir: Path,
    task_name: str,
    seeds: Sequence[int],
    out_task_dir: Path,
) -> list[Path]:
    """Route untouched cf-af3 multi-seed files into `<task>/seed_<seed>/predictions/`."""
    staged: list[Path] = []
    seed_set = {int(s) for s in seeds}

    stems_by_seed: dict[int, list[str]] = {}
    seen_by_seed: dict[int, set[str]] = {}
    for entry in sorted(stage_dir.iterdir(), key=lambda item: item.name):
        if not entry.is_file() or entry.is_symlink():
            continue
        parsed = parse_af3_role_filename(entry.name, dialect=DIALECT_AF3)
        if parsed is None or parsed["task_stem"] != task_name:
            continue
        seed_val = parsed["seed"]
        if seed_val is None or seed_val not in seed_set:
            continue
        bucket = seen_by_seed.setdefault(seed_val, set())
        if parsed["stem"] not in bucket:
            bucket.add(parsed["stem"])
            stems_by_seed.setdefault(seed_val, []).append(parsed["stem"])

    for seed_val in sorted(stems_by_seed):
        pred_dir = out_task_dir / f"seed_{seed_val}" / "predictions"
        pred_dir.mkdir(parents=True, exist_ok=True)
        for stem in stems_by_seed[seed_val]:
            staged.extend(_stage_exact_role_files_for_stem(stage_dir=stage_dir, stem=stem, pred_dir=pred_dir))

    ranking_csv = stage_dir / f"{task_name}_ranking_scores.csv"
    if ranking_csv.is_file() and not ranking_csv.is_symlink():
        task_csv = out_task_dir / ranking_csv.name
        _copy_untouched(ranking_csv, task_csv)
        staged.append(task_csv)
        for seed_val in seeds:
            pred_dir = out_task_dir / f"seed_{seed_val}" / "predictions"
            if pred_dir.is_dir():
                dst = pred_dir / ranking_csv.name
                _copy_untouched(ranking_csv, dst)
                staged.append(dst)

    return staged


def _merge_per_seed_ranking_csvs(
    *,
    seed_stage_dirs: list[tuple[int, Path]],
    task_name: str,
    out_task_dir: Path,
) -> Path | None:
    rows: list[list[str]] = []
    header: list[str] | None = None
    for _seed, stage_dir in seed_stage_dirs:
        csv_path = stage_dir / f"{task_name}_ranking_scores.csv"
        if not csv_path.is_file():
            continue
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            reader = list(csv.reader(handle))
        if not reader:
            continue
        if header is None:
            header = reader[0]
        rows.extend(reader[1:])
    if header is None or not rows:
        return None
    merged = out_task_dir / f"{task_name}_ranking_scores.csv"
    merged.parent.mkdir(parents=True, exist_ok=True)
    with merged.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        writer.writerows(rows)
    return merged


def prepare_cf_af3_task_work(
    *,
    task: dict[str, Any],
    family: str,
    work_root: Path,
    bundle_dir: Path,
    ccd_path: Path,
    seeds: Sequence[int],
    n_sample: int,
    n_step: int,
    n_cycle: int,
    use_msa: bool = True,
    gpus: int = 1,
    no_fp8: bool = False,
    featurise_bin: str = "af3-featurise",
    cf_af3_bin: str = "cf-af3",
    input_base_dir: Path | None = None,
) -> dict[str, Any]:
    """Translate one BMS task and prepare ephemeral featurise/stage dirs for cf-af3."""
    if family not in FAMILY_BUNDLES:
        raise ValueError(f"Unsupported cf-af3 family: {family!r}")
    if family == "opendde_v2" and int(gpus) > 1:
        raise ValueError("opendde_v2 on colabfold-cuda is single-GPU only; multi-GPU CP routes to opendde.sif")

    seed_list = parse_seeds(list(seeds))
    recycles = cycles_to_recycles(n_cycle)
    af3_job = convert_bms_task_to_af3_job(
        task,
        seeds=seed_list,
        use_msa=use_msa,
        input_base_dir=input_base_dir,
    )
    task_name = af3_job["name"]

    task_work_dir = (work_root / task_name).resolve()
    feat_dir = task_work_dir / "featurised"
    ephemeral_job_json = task_work_dir / "ephemeral_af3_job.json"
    stage_root = task_work_dir / "stage"
    stage_run_dir = stage_root / "run"
    task_work_dir.mkdir(parents=True, exist_ok=True)
    feat_dir.mkdir(parents=True, exist_ok=True)
    stage_run_dir.mkdir(parents=True, exist_ok=True)
    ephemeral_job_json.write_text(json.dumps(af3_job, indent=2) + "\n", encoding="utf-8")

    featurise_cmd = build_featurise_cmd(
        featurise_bin=featurise_bin,
        work_dir=feat_dir,
        family=family,
        job_json=ephemeral_job_json,
        ccd_path=ccd_path,
    )
    out_cif = stage_run_dir / f"{task_name}.cif"
    serve_flags = build_cf_af3_serve_job_flags(
        recycles=recycles,
        samples=n_sample,
        steps=n_step,
        seeds=seed_list,
        out_cif=out_cif,
    )
    single_fold_cmd = build_cf_af3_cmd(
        cf_af3_bin=cf_af3_bin,
        work_dir=feat_dir,
        bundle_dir=bundle_dir,
        family=family,
        recycles=recycles,
        samples=n_sample,
        steps=n_step,
        seeds=seed_list,
        out_cif=out_cif,
        gpus=gpus,
        no_fp8=no_fp8,
    )
    plan: dict[str, Any] = {
        "task_name": task_name,
        "family": family,
        "seeds": seed_list,
        "n_sample": int(n_sample),
        "n_step": int(n_step),
        "n_cycle": int(n_cycle),
        "recycles": recycles,
        "gpus": int(gpus),
        "fp8_enabled": not bool(no_fp8),
        "split_per_seed": False,
        "bundle_dir": str(bundle_dir),
        "ccd_path": str(ccd_path),
        "ephemeral_job_json": str(ephemeral_job_json),
        "featurise_cmd": featurise_cmd,
        "fold_cmds": [single_fold_cmd],
    }
    return {
        "task_name": task_name,
        "seeds": seed_list,
        "recycles": recycles,
        "task_work_dir": task_work_dir,
        "feat_dir": feat_dir,
        "stage_dir": stage_run_dir,
        "out_cif": out_cif,
        "featurise_cmd": featurise_cmd,
        "serve_flags": serve_flags,
        "plan": plan,
    }


def stage_cf_af3_task_outputs(
    *,
    stage_dir: Path,
    task_name: str,
    seeds: Sequence[int],
    out_dir: Path,
    family: str,
) -> list[Path]:
    """Stage untouched cf-af3 single-GPU outputs into `<out_dir>/<task>/seed_<seed>/predictions/`."""
    seed_list = [int(s) for s in seeds]
    out_task_dir = out_dir.resolve() / task_name
    out_task_dir.mkdir(parents=True, exist_ok=True)
    if len(seed_list) == 1:
        staged_files = _stage_single_seed_outputs(
            stage_dir=stage_dir,
            task_name=task_name,
            seed=seed_list[0],
            out_task_dir=out_task_dir,
        )
    else:
        staged_files = _stage_multiseed_outputs(
            stage_dir=stage_dir,
            task_name=task_name,
            seeds=seed_list,
            out_task_dir=out_task_dir,
        )
    cif_count = sum(1 for p in staged_files if p.suffix.lower() == ".cif")
    if cif_count == 0:
        raise RuntimeError(f"cf-af3 ({family}) produced no CIF files for task {task_name!r}")
    return staged_files


def run_cf_af3_task(
    *,
    task: dict[str, Any],
    family: str,
    out_dir: Path,
    work_root: Path,
    bundle_dir: Path,
    ccd_path: Path,
    seeds: Sequence[int],
    n_sample: int,
    n_step: int,
    n_cycle: int,
    use_msa: bool = True,
    gpus: int = 1,
    no_fp8: bool = False,
    featurise_bin: str = "af3-featurise",
    cf_af3_bin: str = "cf-af3",
    input_base_dir: Path | None = None,
    dry_run: bool = False,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """Convert, featurise, fold, and stage one BMS task via two-stage `cf-af3`."""
    if family not in FAMILY_BUNDLES:
        raise ValueError(f"Unsupported cf-af3 family: {family!r}")
    if family == "opendde_v2" and gpus > 1:
        raise ValueError("opendde_v2 on colabfold-cuda is single-GPU only; multi-GPU CP routes to opendde.sif")

    seed_list = parse_seeds(list(seeds))
    recycles = cycles_to_recycles(n_cycle)
    af3_job = convert_bms_task_to_af3_job(
        task,
        seeds=seed_list,
        use_msa=use_msa,
        input_base_dir=input_base_dir,
    )
    task_name = af3_job["name"]

    task_work_dir = (work_root / task_name).resolve()
    feat_dir = task_work_dir / "featurised"
    ephemeral_job_json = task_work_dir / "ephemeral_af3_job.json"
    stage_root = task_work_dir / "stage"
    task_work_dir.mkdir(parents=True, exist_ok=True)
    feat_dir.mkdir(parents=True, exist_ok=True)
    stage_root.mkdir(parents=True, exist_ok=True)
    ephemeral_job_json.write_text(json.dumps(af3_job, indent=2) + "\n", encoding="utf-8")

    featurise_cmd = build_featurise_cmd(
        featurise_bin=featurise_bin,
        work_dir=feat_dir,
        family=family,
        job_json=ephemeral_job_json,
        ccd_path=ccd_path,
    )

    # Multi-GPU multi-seed trap (af3.cu:528): split seeds across separate cf-af3
    # invocations when protenix2 runs with gpus > 1 and multiple seeds so every
    # seed gets independent trunk MSA draws and MC dropout.
    split_per_seed = (family == "protenix2" and int(gpus) > 1 and len(seed_list) > 1)
    fold_runs: list[tuple[list[int], Path, list[str]]] = []
    if split_per_seed:
        for seed in seed_list:
            s_dir = stage_root / f"seed_{seed}"
            s_dir.mkdir(parents=True, exist_ok=True)
            cmd = build_cf_af3_cmd(
                cf_af3_bin=cf_af3_bin,
                work_dir=feat_dir,
                bundle_dir=bundle_dir,
                family=family,
                recycles=recycles,
                samples=n_sample,
                steps=n_step,
                seeds=[seed],
                out_cif=s_dir / f"{task_name}.cif",
                gpus=gpus,
                no_fp8=no_fp8,
            )
            fold_runs.append(([seed], s_dir, cmd))
    else:
        s_dir = stage_root / "run"
        s_dir.mkdir(parents=True, exist_ok=True)
        cmd = build_cf_af3_cmd(
            cf_af3_bin=cf_af3_bin,
            work_dir=feat_dir,
            bundle_dir=bundle_dir,
            family=family,
            recycles=recycles,
            samples=n_sample,
            steps=n_step,
            seeds=seed_list,
            out_cif=s_dir / f"{task_name}.cif",
            gpus=gpus,
            no_fp8=no_fp8,
        )
        fold_runs.append((seed_list, s_dir, cmd))

    plan: dict[str, Any] = {
        "task_name": task_name,
        "family": family,
        "seeds": seed_list,
        "n_sample": int(n_sample),
        "n_step": int(n_step),
        "n_cycle": int(n_cycle),
        "recycles": recycles,
        "gpus": int(gpus),
        "fp8_enabled": not bool(no_fp8),
        "split_per_seed": split_per_seed,
        "bundle_dir": str(bundle_dir),
        "ccd_path": str(ccd_path),
        "ephemeral_job_json": str(ephemeral_job_json),
        "featurise_cmd": featurise_cmd,
        "fold_cmds": [run_cmd for _, _, run_cmd in fold_runs],
    }

    if dry_run:
        return plan

    env = os.environ.copy()
    env.setdefault("PYTHONNOUSERSITE", "1")
    subprocess.run(featurise_cmd, check=True, env=env, timeout=timeout_seconds)

    out_task_dir = out_dir.resolve() / task_name
    out_task_dir.mkdir(parents=True, exist_ok=True)
    staged_files: list[Path] = []
    per_seed_stages: list[tuple[int, Path]] = []

    for run_seeds, s_dir, fold_cmd in fold_runs:
        subprocess.run(fold_cmd, check=True, env=env, timeout=timeout_seconds)
        if len(run_seeds) == 1:
            staged_files.extend(
                _stage_single_seed_outputs(
                    stage_dir=s_dir,
                    task_name=task_name,
                    seed=run_seeds[0],
                    out_task_dir=out_task_dir,
                )
            )
            per_seed_stages.append((run_seeds[0], s_dir))
        else:
            staged_files.extend(
                _stage_multiseed_outputs(
                    stage_dir=s_dir,
                    task_name=task_name,
                    seeds=run_seeds,
                    out_task_dir=out_task_dir,
                )
            )

    if split_per_seed:
        merged_csv = _merge_per_seed_ranking_csvs(
            seed_stage_dirs=per_seed_stages,
            task_name=task_name,
            out_task_dir=out_task_dir,
        )
        if merged_csv is not None:
            staged_files.append(merged_csv)

    cif_count = sum(1 for p in staged_files if p.suffix.lower() == ".cif")
    if cif_count == 0:
        raise RuntimeError(f"cf-af3 ({family}) produced no CIF files for task {task_name!r}")

    plan["staged_files"] = [str(p) for p in staged_files]
    plan["role_inventory"] = inspect_af3_predictions_roles(out_task_dir, dialect=DIALECT_AF3)
    return plan


def load_bms_task_list(input_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(input_path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list) and raw and all(isinstance(x, dict) for x in raw):
        return raw
    raise ValueError(f"Expected non-empty JSON task list or object in {input_path}")


def _cli_main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Inspect exact AF3 output file roles.")
    parser.add_argument("--inspect-roles", required=True, type=Path, help="Predictions directory to inspect")
    parser.add_argument("--dialect", default=None, help="Optional dialect: colabfold_cuda_af3_v1 or pytorch_af3")
    parser.add_argument("--label", default="AF3", help="Log prefix label")
    parser.add_argument("--require-coordinates", action="store_true", default=False)
    parser.add_argument("--json", dest="emit_json", action="store_true", default=False)
    args = parser.parse_args(argv)

    dialect = args.dialect.strip() if isinstance(args.dialect, str) and args.dialect.strip() else None
    inv = inspect_af3_predictions_roles(args.inspect_roles, dialect=dialect)
    counts = inv["counts"]
    if args.require_coordinates and counts["coordinates"] == 0:
        print(f"[{args.label}] ERROR: No CIF coordinate outputs found under {args.inspect_roles}", flush=True)
        return 86
    if counts["full_detail"] == 0:
        print(
            f"[{args.label}] WARNING: No full-detail confidence JSON produced "
            f"(coordinates={counts['coordinates']}, summary={counts['summary']}, full_detail=0); "
            "continuing with available roles",
            flush=True,
        )
    if counts["summary"] == 0:
        print(
            f"[{args.label}] WARNING: No summary confidence JSON produced "
            f"(coordinates={counts['coordinates']}, summary=0, full_detail={counts['full_detail']}); "
            "continuing with available roles",
            flush=True,
        )
    if args.emit_json:
        print(json.dumps(inv, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
