#!/usr/bin/env python3
"""Fail-closed POD5/Dorado P4 preflight with immutable runtime/model identities."""
from __future__ import annotations

import argparse

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

# Also support importlib-based qualification consumers.
sys.path.insert(0, str(Path(__file__).absolute().parent))
from lib.container_runtime import container_executable
from lib.shared_runtime_images import verify_image


def _verified_runtime_location(runtime_sif: Path, expected: str) -> tuple[Path, dict | None]:
    """Select location only; the retained lock remains scientific authority.

    No publication or history edits. A compatibility symlink is only a name for
    the configured exact object, never a path passed to the container runtime.
    Unpublished regular inputs remain usable when no store is configured.
    """
    selected = Path(runtime_sif).absolute()
    if ".." in selected.parts:
        raise ValueError("Dorado runtime path may not contain parent traversal")
    configured = os.environ.get("BMS_RUNTIME_IMAGE_STORE", "").strip()
    container_dir = os.environ.get("BMS_CONTAINER_DIR", "").strip()
    store = Path(configured).expanduser() if configured else (
        Path(container_dir).expanduser() / ".image-store" if container_dir else None
    )
    if store is not None and (not store.is_absolute() or ".." in store.parts):
        raise ValueError("Dorado shared runtime image store path is invalid")
    # An explicit canonical selector needs no environment or source-parent
    # inference. Do not resolve it: verify_image must see every path component.
    canonical_selector = (selected.name == "runtime.sif"
                          and selected.parent.parent.name == "sha256"
                          and selected.parent.parent.parent.name == "objects")
    canonical = store / "objects" / "sha256" / expected / "runtime.sif" if store else None
    if canonical_selector:
        # Version-aware: any verified store object is acceptable; the Dorado
        # version reported by the image is checked against the lock instead.
        if not HEX64.fullmatch(selected.parent.name) or (
                store is not None and selected.parent.parent.parent.parent != store):
            raise ValueError("Dorado runtime canonical selector identity mismatch")
        expected = selected.parent.name
        canonical = selected
    if canonical is None or not canonical.is_file():
        if selected.is_symlink() or not selected.is_file():
            raise ValueError("Dorado runtime SIF identity mismatch")
        return selected, None
    try:
        identity = verify_image(canonical, expected)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Dorado runtime SIF identity mismatch") from exc
    if selected != canonical:
        if selected.is_symlink():
            # Inspect only the final link text, not an arbitrary symlink chain.
            # Execution never opens this compatibility name.
            target = selected.readlink()
            if not target.is_absolute():
                target = selected.parent / target
            if Path(os.path.abspath(target)) != canonical:
                raise ValueError("Dorado runtime compatibility alias identity mismatch")
        elif not selected.is_file():
            raise ValueError("Dorado runtime SIF identity mismatch")
        elif _sha256(selected) != expected:
            # A different regular image is judged by its reported version.
            return selected, None
    return canonical, identity

SCHEMA = "biomodstack.dorado_preflight.v1"
LOCK_SCHEMA = "biomodstack.dorado_lock.v1"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
DEVICE = re.compile(r"^(?:cpu|cuda:(?:all|[0-9]+(?:,[0-9]+)*))$")


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", str(value).split("+", 1)[0])[:4])


def _first_version(output: str, pattern: str) -> str:
    match = re.search(pattern, output, re.M)
    return match.group(1) if match else ""


def _at_least(observed: str, minimum: str) -> bool:
    """Locked tool versions are minimums: newer releases are accepted."""
    return bool(observed) and _version_tuple(observed) >= _version_tuple(minimum)


def _dorado_version_compatible(observed: str, locked: str) -> bool:
    """Dorado must report the locked release; the build hash suffix may differ.

    Models in the lock are tied to the Dorado release, so the release number
    (not the image hash) is the scientific identity.
    """
    return bool(observed) and observed.split("+", 1)[0].strip() == str(locked).split("+", 1)[0].strip()


_HASHED_VERSIONS: dict[tuple, str] = {}


def _file_version(path: Path) -> str:
    """Size, mtime and ctime of a file, as `stat -Lc '%s:%.9Y:%.9Z'` prints them."""
    info = Path(path).stat()
    return (f"{info.st_size}:{info.st_mtime_ns // 10**9}.{info.st_mtime_ns % 10**9:09d}"
            f":{info.st_ctime_ns // 10**9}.{info.st_ctime_ns % 10**9:09d}")


def _sha256(path: Path) -> str:
    """SHA-256 of a file, read through once per file version in this process."""
    path = Path(path)
    before = path.stat()
    key = (str(path), before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
    known = _HASHED_VERSIONS.get(key)
    if known is not None:
        return known
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    value = digest.hexdigest()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        _HASHED_VERSIONS[key] = value
    return value


def _known_or_hashed(path: Path, acquired: Any) -> str:
    """The hash taken when a retained file was acquired, if this is still that version; otherwise a fresh one."""
    info = Path(path).stat()
    if (isinstance(acquired, dict) and re.fullmatch(r"[0-9a-f]{64}", str(acquired.get("sha256", "")))
            and (acquired.get("bytes"), acquired.get("mtime_ns"), acquired.get("ctime_ns"))
            == (info.st_size, info.st_mtime_ns, info.st_ctime_ns)):
        return str(acquired["sha256"])
    return _sha256(path)


def load_lock(path: Path) -> dict[str, Any]:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != LOCK_SCHEMA:
        raise ValueError(f"lock schema must be {LOCK_SCHEMA}")
    dorado = data.get("dorado")
    if not isinstance(dorado, dict) or not HEX64.fullmatch(str(dorado.get("sif_sha256", ""))):
        raise ValueError("lock has invalid Dorado SIF identity")
    models = data.get("models")
    if not isinstance(models, dict):
        raise ValueError("lock models must be an object")
    for molecule in ("dna", "rna"):
        choices = models.get(molecule)
        if not isinstance(choices, dict) or set(choices) != {"fast", "hac", "sup"}:
            raise ValueError(f"lock must define exact fast/hac/sup models for {molecule}")
        for model in choices.values():
            _validate_model_record(model)
    _validate_model_record(models.get("stereo"))
    for model in (models.get("modified_bases") or {}).values():
        _validate_model_record(model)
    return data


def _validate_model_record(model: Any) -> None:
    if not isinstance(model, dict):
        raise ValueError("model record must be an object")
    if not str(model.get("id", "")).strip() or not HEX64.fullmatch(str(model.get("aggregate_sha256", ""))):
        raise ValueError("model record has invalid exact identity")
    if int(model.get("files", 0)) < 1 or int(model.get("bytes", 0)) < 1:
        raise ValueError("model record has invalid file inventory")


def modified_base_catalog(lock: dict[str, Any], molecule: str, quality: str) -> dict[str, dict[str, Any]]:
    """Pinned modification models for one basecaller, keyed by modification name."""
    return {
        str(model["modification"]): dict(model)
        for model in (lock["models"].get("modified_bases") or {}).values()
        if model.get("molecule") == molecule and model.get("base_quality") == quality
    }


def resolve_modified_bases(lock: dict[str, Any], molecule: str, quality: str, mode: str,
                           selection: Any) -> list[dict[str, Any]]:
    """Resolve a space-separated modification selection to exact pinned models.

    Mirrors Dorado 2.1.2: modification models extend one simplex basecaller and
    at most one model may cover each canonical base.
    """
    if isinstance(selection, (list, tuple)):
        names = [str(item).strip() for item in selection]
    else:
        names = str(selection or "none").split()
    names = [name for name in names if name]
    if not names or names == ["none"]:
        return []
    if "none" in names or len(set(names)) != len(names):
        raise ValueError("modified-base selection must be 'none' or distinct modification names")
    if mode != "simplex":
        raise ValueError("modified-base calling requires simplex basecalling")
    catalog = modified_base_catalog(lock, molecule, quality)
    unknown = [name for name in names if name not in catalog]
    if unknown:
        available = ", ".join(sorted(catalog)) or "none"
        raise ValueError(f"modified-base model(s) {', '.join(unknown)} are not pinned for {molecule} {quality}; available: {available}")
    models = [catalog[name] for name in names]
    seen: dict[str, str] = {}
    for model in models:
        base = str(model["canonical_base"])
        if base in seen:
            raise ValueError(f"{seen[base]} and {model['modification']} both call canonical base {base}; Dorado allows one model per canonical base")
        seen[base] = str(model["modification"])
    return sorted(models, key=lambda item: str(item["id"]))


def canonical_modified_bases(models: list[dict[str, Any]]) -> str:
    return " ".join(sorted(str(model["modification"]) for model in models)) or "none"


def resolve_model(lock: dict[str, Any], molecule: str, quality: str) -> dict[str, Any]:
    molecule = str(molecule).strip().lower()
    quality = str(quality).strip().lower()
    if molecule not in {"dna", "rna"}:
        raise ValueError("molecule must be dna or rna")
    if quality not in {"fast", "hac", "sup"}:
        raise ValueError("quality must be exactly fast, hac, or sup; model IDs and paths are server-controlled")
    return dict(lock["models"][molecule][quality])


def _model_aggregate(model_dir: Path, binding: dict | None = None,
                     observed: dict | None = None, versions: dict | None = None) -> tuple[str, int, int]:
    if not model_dir.is_dir() or model_dir.is_symlink():
        raise ValueError(f"model identity directory is unavailable or unsafe: {model_dir}")
    digest = hashlib.sha256()
    count = 0
    total = 0
    for path in sorted(model_dir.rglob("*")):
        member = None
        if path.is_symlink():
            member = (binding or {}).get('members', {}).get(path.relative_to(model_dir).as_posix(), {})
            if not member.get('alias') or os.readlink(path) != member['alias'] or not path.is_file():
                raise ValueError(f"model identity contains undeclared symlink: {path}")
        if not path.is_file():
            continue
        relative = path.relative_to(model_dir).as_posix()
        size = path.stat().st_size
        file_digest = _sha256(path)
        if member is not None and (file_digest, size) != (member['sha256'], member['bytes']):
            raise ValueError(f"model alias identity mismatch: {path}")
        if observed is not None:
            observed[relative] = {'sha256': file_digest, 'bytes': size}
        if versions is not None:
            versions[relative] = _file_version(path)
        digest.update(relative.encode("utf-8") + b"\0" + str(size).encode("ascii") + b"\0" + file_digest.encode("ascii") + b"\n")
        count += 1
        total += size
    return digest.hexdigest(), count, total


def verify_model_identity(model: dict[str, Any], model_dir: Path, binding: dict | None = None) -> dict[str, Any]:
    observed = {}
    versions: dict[str, str] = {}
    aggregate, count, total = _model_aggregate(Path(model_dir), binding, observed, versions)
    expected = (str(model["aggregate_sha256"]), int(model["files"]), int(model["bytes"]))
    actual = (aggregate, count, total)
    if actual != expected:
        raise ValueError(f"model identity mismatch for {model.get('id')}: expected {expected}, observed {actual}")
    # The versions let the basecall step see that these are the files hashed here, without hashing them again.
    result = {"path": str(Path(model_dir).resolve()), "aggregate_sha256": aggregate, "files": count, "bytes": total,
              "file_versions": versions}
    if binding and binding.get('retained') is True:
        members = binding.get('members', {})
        if observed == {name: {'sha256': row['sha256'], 'bytes': row['bytes']} for name, row in members.items()}:
            result.update(retained=True, members=members)
    return result


def _container_probe_timeout_seconds() -> int:
    """Allow time for cold udocker/bms-container rootfs extraction on large SIFs."""
    configured = os.environ.get("BMS_DORADO_PROBE_TIMEOUT_SECONDS", "").strip()
    if configured:
        try:
            parsed = int(configured)
            if parsed > 0:
                return parsed
        except ValueError:
            pass
    return 600 if os.environ.get("BMS_CONTAINER_BACKEND") == "udocker" else 60


def _verify_scientific_tools(runtime_sif: Path, lock: dict[str, Any],
                             selected: set[str] | None = None) -> dict[str, Any]:
    """Check the tools this run uses. With no selection every tool is checked."""
    expected = lock.get("scientific_tools")
    if not isinstance(expected, dict):
        raise ValueError("Dorado lock is missing scientific_tools")

    commands = {
        "samtools": ["samtools", "--version"],
        "samtools_consensus": ["samtools", "help", "consensus"],
        "modkit": ["modkit", "--version"],
        "igv_reports": ["/opt/igv-reports/bin/pip", "show", "igv-reports"],
        "igv_create_report": ["create_report", "--help"],
    }
    if selected is not None:
        unknown = sorted(set(selected) - set(commands))
        if unknown:
            raise ValueError(f"unknown scientific tool selection: {unknown}")
        commands = {name: command for name, command in commands.items() if name in selected}
    observed: dict[str, dict[str, Any]] = {}
    timeout = _container_probe_timeout_seconds()
    for name, command in commands.items():
        completed = subprocess.run(
            [container_executable("apptainer"), "exec", str(runtime_sif), *command],
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
        output = ((completed.stdout or "") + "\n" + (completed.stderr or "")).strip()
        if completed.returncode != 0:
            raise ValueError(f"Dorado runtime scientific tool failed: {name}")
        observed[name] = {
            "command": command,
            "output_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
        }

        if name == "samtools" and not _at_least(_first_version(output, r"^samtools (\S+)"), expected['samtools']['version']):
            raise ValueError("Dorado runtime samtools version mismatch")
        if name == "samtools_consensus" and "samtools consensus" not in output:
            raise ValueError("Dorado runtime is missing samtools consensus")
        if name == "modkit" and not _at_least(_first_version(output, r"modkit (\S+)"), expected['modkit']['version']):
            raise ValueError("Dorado runtime modkit version mismatch")
        if name == "igv_reports" and not _at_least(_first_version(output, r"Version: (\S+)"), expected['igv_reports']['version']):
            raise ValueError("Dorado runtime igv-reports version mismatch")
    observed["consensus_method"] = {
        "identity": expected["samtools"]["consensus_method"],
    }
    return observed


def _verify_runtime_capabilities(runtime_sif: Path, lock: dict[str, Any], *, mode: str,
                                 barcode_kit: str | None, modified_bases: str,
                                 scientific_tools: set[str] | None = None) -> dict[str, Any]:
    required = lock["required_runtime_capabilities"]
    commands: dict[str, set[str]] = {}
    primary = "duplex" if mode == "duplex" else "basecaller"
    commands[primary] = set(required[primary])
    if barcode_kit:
        commands["basecaller"].update(required["basecaller_barcoding"])
        commands["demux"] = set(required["demux"])
    if modified_bases != "none":
        commands["basecaller"].update(required["basecaller_modified_bases"])
    evidence: dict[str, Any] = {"scientific_tools": _verify_scientific_tools(runtime_sif, lock, scientific_tools)}
    timeout = _container_probe_timeout_seconds()
    for command, options in sorted(commands.items()):
        completed = subprocess.run(
            [container_executable("apptainer"), "exec", str(runtime_sif), "dorado", command, "--help"],
            text=True, capture_output=True, check=False, timeout=timeout,
        )
        help_text = (completed.stdout or "") + "\n" + (completed.stderr or "")
        missing = sorted(option for option in options if option not in help_text)
        if completed.returncode != 0 or missing:
            raise ValueError(f"Dorado runtime capability mismatch for {command}: missing {missing}")
        evidence[command] = {
            "required_options": sorted(options),
            "help_sha256": hashlib.sha256(help_text.encode("utf-8")).hexdigest(),
        }
    return evidence


def _confined_file(path: Path, root: Path, label: str) -> Path:
    raw = Path(path)
    if raw.is_symlink():
        raise ValueError(f"{label} may not be a symlink")
    resolved = raw.resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label} must be confined beneath POD5 root") from exc
    if not resolved.is_file():
        raise ValueError(f"{label} must be a regular file")
    return resolved


def _pod5_files(root: Path, allowed_ancillary: set[Path]) -> list[Path]:
    if root.is_symlink():
        raise ValueError("POD5 root may not be a symlink")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("POD5 root must be a directory")
    files: list[Path] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in list(dirs):
            if (current_path / name).is_symlink():
                raise ValueError(f"POD5 inventory contains symlink directory: {current_path / name}")
        for name in names:
            path = current_path / name
            if path.is_symlink():
                raise ValueError(f"POD5 inventory contains symlink: {path}")
            resolved = path.resolve(strict=True)
            suffix = path.suffix.lower()
            if suffix == ".fast5":
                raise ValueError(f"legacy FAST5 is outside the production contract: {path}")
            # A sequencer run folder holds reports and FASTQ beside the POD5; only the POD5 files are the input.
            if suffix == ".pod5":
                files.append(resolved)
    if not files:
        raise ValueError("POD5 inventory contains no POD5 files")
    return sorted(files)


def _read_pod5_inventory(files: list[Path], root: Path,
                         acquired: dict | None = None) -> tuple[dict[str, Any], set[str]]:
    try:
        import pod5  # type: ignore
    except ImportError as exc:
        raise ValueError("pod5==0.3.35 is required for deterministic preflight") from exc
    entries: list[dict[str, Any]] = []
    run_ids: set[str] = set()
    rates: set[int] = set()
    products: set[str] = set()
    kits: set[str] = set()
    protocol_run_ids: set[str] = set()
    experiment_ids: set[str] = set()
    flow_cell_ids: set[str] = set()
    position_ids: set[str] = set()
    sample_sheet_indexes: set[tuple[str, str, str]] = set()
    read_ids: set[str] = set()
    for path in files:
        count = 0
        file_runs: set[str] = set()
        with pod5.Reader(path) as reader:
            for read in reader.reads():
                count += 1
                read_id = str(read.read_id)
                if read_id in read_ids:
                    raise ValueError(f"duplicate POD5 read ID: {read_id}")
                read_ids.add(read_id)
                info = read.run_info
                run_id = str(info.acquisition_id)
                run_ids.add(run_id)
                file_runs.add(run_id)
                rates.add(int(info.sample_rate))
                product = str(info.flow_cell_product_code or "").strip()
                kit = str(info.sequencing_kit or "").strip()
                protocol_run_id = str(info.protocol_run_id or "").strip()
                experiment_id = str(info.experiment_name or "").strip()
                flow_cell_id = str(info.flow_cell_id or "").strip()
                position_id = str(info.sequencer_position or "").strip()
                if product:
                    products.add(product)
                if kit:
                    kits.add(kit)
                if protocol_run_id:
                    protocol_run_ids.add(protocol_run_id)
                if experiment_id:
                    experiment_ids.add(experiment_id)
                if flow_cell_id:
                    flow_cell_ids.add(flow_cell_id)
                if position_id:
                    position_ids.add(position_id)
                if experiment_id:
                    sample_sheet_indexes.add((experiment_id, flow_cell_id, position_id))
        if count < 1:
            raise ValueError(f"POD5 file contains no reads: {path}")
        entries.append({
            "path": str(path),
            "relative_path": path.relative_to(root).as_posix(),
            "sha256": _known_or_hashed(path, (acquired or {}).get(path.relative_to(root).as_posix())),
            "bytes": path.stat().st_size,
            "file_version": _file_version(path),
            "read_count": count,
            "run_ids": sorted(file_runs),
        })
    return ({
        "files": entries,
        "file_count": len(entries),
        "read_count": len(read_ids),
        "run_ids": sorted(run_ids),
        "sample_rates": sorted(rates),
        "flow_cell_product_codes": sorted(products),
        "sequencing_kits": sorted(kits),
        "protocol_run_ids": sorted(protocol_run_ids),
        "experiment_ids": sorted(experiment_ids),
        "flow_cell_ids": sorted(flow_cell_ids),
        "position_ids": sorted(position_ids),
        "sample_sheet_indexes": [
            {"experiment_id": experiment, "flow_cell_id": flow_cell, "position_id": position}
            for experiment, flow_cell, position in sorted(sample_sheet_indexes)
        ],
    }, read_ids)


def _validate_chemistry(lock: dict[str, Any], molecule: str, inventory: dict[str, Any],
                        allow_multiple_runs: bool = False) -> None:
    expected = lock["compatibility"][molecule]
    rates = inventory["sample_rates"]
    if rates != [int(expected["sample_rate"])]:
        raise ValueError(f"POD5 sample rate {rates} is incompatible with {molecule} model sample rate {expected['sample_rate']}")
    products = set(inventory["flow_cell_product_codes"])
    accepted = set(expected["flow_cell_product_codes"])
    if not products or not products <= accepted:
        raise ValueError(f"POD5 flow-cell product codes {sorted(products)} are incompatible with {molecule}")
    kits = inventory["sequencing_kits"]
    prefixes = tuple(str(value) for value in expected["sequencing_kit_prefixes"])
    if not kits or any(not str(kit).startswith(prefixes) for kit in kits):
        raise ValueError(f"POD5 sequencing kits {kits} are incompatible with {molecule}")
    # A paused, washed or restarted flow cell writes a new run id each time, and
    # vendors deliver those runs merged. The operator opts in to basecall them together.
    if len(inventory["run_ids"]) != 1 and not allow_multiple_runs:
        raise ValueError(
            f"POD5 input holds {len(inventory['run_ids'])} runs; turn on 'Allow POD5 from more than one run' to basecall them together"
        )


def _validate_pairs(path: Path, root: Path, read_ids: set[str]) -> dict[str, Any]:
    path = _confined_file(path, root, "duplex pairs file")
    pairs: list[tuple[str, str]] = []
    used: set[str] = set()
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        columns = [part.strip() for part in (line.split(",") if "," in line else line.split())]
        if len(columns) != 2 or not all(columns):
            raise ValueError(f"invalid duplex pairs row {number}")
        if columns[0] == columns[1] or any(item in used for item in columns):
            raise ValueError(f"duplicate/contradictory duplex pair at row {number}")
        if not set(columns) <= read_ids:
            raise ValueError(f"duplex pairs row {number} references absent POD5 read IDs")
        used.update(columns)
        pairs.append((columns[0], columns[1]))
    if not pairs:
        raise ValueError("duplex pairs file contains no pairs")
    return {
        "path": str(path),
        "relative_path": path.relative_to(root).as_posix(),
        "sha256": _sha256(path),
        "pair_count": len(pairs),
        "read_count": len(used),
    }


def _inside(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root)
    except ValueError:
        return False
    return True


def _regular_file(path: Path, label: str) -> Path:
    raw = Path(path)
    if raw.is_symlink():
        raise ValueError(f"{label} may not be a symlink")
    resolved = raw.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"{label} must be a regular file")
    return resolved


def _validate_sample_sheet(path: Path, root: Path, barcode_kit: str, inventory: dict[str, Any]) -> dict[str, Any]:
    inside = _inside(path, root)
    path = _confined_file(path, root, "sample sheet") if inside else _regular_file(path, "sample sheet")
    # Dorado sample sheets are not an RFC-4180 CSV parser: it performs a literal comma
    # split, preserves field bytes, and requires every row to have the same
    # cardinality as its header map. Accept only a canonical subset with the
    # exact same interpretation; never normalize input that Dorado sees
    # differently (quotes, surrounding whitespace, duplicate headers, or
    # ragged rows).
    try:
        raw_sheet = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError("sample sheet is unreadable or not UTF-8") from exc
    if "\x00" in raw_sheet or '"' in raw_sheet:
        raise ValueError("sample sheet uses syntax unsupported by the pinned Dorado sample-sheet contract")
    if "\r" in raw_sheet:
        without_crlf = raw_sheet.replace("\r\n", "")
        if "\r" in without_crlf or "\n" in without_crlf:
            raise ValueError("sample sheet uses mixed or unsupported line endings")
        lines = raw_sheet.split("\r\n")
    else:
        lines = raw_sheet.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) < 2 or any(line == "" for line in lines):
        raise ValueError("sample sheet must contain a header and at least one non-empty row")
    headers = lines[0].split(",")
    if len(set(headers)) != len(headers) or any(header != header.strip() for header in headers):
        raise ValueError("sample sheet contains duplicate or non-literal column headers")
    rows: list[dict[str, str]] = []
    for line in lines[1:]:
        values = line.split(",")
        if len(values) != len(headers) or any(value != value.strip() for value in values):
            raise ValueError("sample sheet row cardinality or literal field syntax is invalid")
        rows.append(dict(zip(headers, values, strict=True)))
    fieldnames = set(headers)
    allowed = {"experiment_id", "kit", "flow_cell_id", "position_id", "protocol_run_id", "sample_id", "flow_cell_product_code", "alias", "type", "barcode"}
    required = {"experiment_id", "kit", "barcode", "alias"}
    if not rows or not required <= fieldnames or not ({"flow_cell_id", "position_id"} & fieldnames) or not fieldnames <= allowed:
        raise ValueError("sample sheet has unsupported or missing required columns")
    # Rows that name no run take the run recorded in the POD5 files, when there is exactly one.
    content = None if inside else raw_sheet
    if (all(not (row.get("experiment_id") or row.get("flow_cell_id") or row.get("position_id")) for row in rows)
            and len(inventory["sample_sheet_indexes"]) == 1):
        only = inventory["sample_sheet_indexes"][0]
        for row in rows:
            for key in ("experiment_id", "flow_cell_id", "position_id"):
                if key in row:
                    row[key] = str(only[key])
        if any("," in value or '"' in value or "\n" in value for row in rows for value in row.values()):
            raise ValueError("POD5 run identifiers cannot be written into a sample sheet")
        content = "".join(",".join(line) + "\n" for line in [headers, *([row[h] for h in headers] for row in rows)])
    barcodes: set[str] = set()
    aliases: set[str] = set()
    experiment_ids: set[str] = set()
    assignments: list[dict[str, str]] = []
    observed_indexes = {
        (str(item["experiment_id"]), str(item["flow_cell_id"]), str(item["position_id"]))
        for item in inventory["sample_sheet_indexes"]
    }
    for row in rows:
        barcode = str(row.get("barcode") or "").strip()
        alias = str(row.get("alias") or "").strip()
        kit = str(row.get("kit") or "").strip()
        experiment_id = str(row.get("experiment_id") or "").strip()
        flow_cell_id = str(row.get("flow_cell_id") or "").strip()
        position_id = str(row.get("position_id") or "").strip()
        selector_matches = bool(flow_cell_id or position_id) and any(
            observed_experiment == experiment_id
            and (not flow_cell_id or observed_flow_cell == flow_cell_id)
            and (not position_id or observed_position == position_id)
            for observed_experiment, observed_flow_cell, observed_position in observed_indexes
        )
        if (not re.fullmatch(r"barcode(?:0[1-9]|[1-8][0-9]|9[0-6])", barcode)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", alias)
                or re.fullmatch(r"barcode[0-9]+", alias)
                or alias == "unclassified"
                # A 24-barcode kit holds barcodes 01 to 24.
                or (barcode_kit.endswith("-24") and barcode[7:].isdigit() and int(barcode[7:]) > 24)
                or kit != barcode_kit or experiment_id not in set(inventory["experiment_ids"])
                or not selector_matches
                or barcode in barcodes or alias in aliases):
            raise ValueError("sample sheet contains malformed, incompatible, or duplicate rows")
        barcodes.add(barcode)
        aliases.add(alias)
        experiment_ids.add(experiment_id)
        assignments.append({"barcode": barcode, "alias": alias})
    if len(experiment_ids) != 1:
        raise ValueError("sample sheet must contain exactly one experiment_id")
    return {
        "path": str(path),
        "relative_path": path.relative_to(root).as_posix() if content is None else None,
        "sha256": _sha256(path) if content is None else hashlib.sha256(content.encode("utf-8")).hexdigest(),
        # A sheet kept apart from the POD5 files, or completed from them, travels in this record.
        **({"content": content} if content is not None else {}),
        "rows": len(rows),
        "barcodes": sorted(barcodes),
        "assignments": sorted(assignments, key=lambda item: item["barcode"]),
    }


def build_preflight(*, lock_path: Path, pod5_root: Path, molecule: str, quality: str, mode: str,
                    model_root: Path, runtime_sif: Path, modified_bases: str = "none",
                    barcode_kit: str | None = None, sample_sheet: Path | None = None,
                    barcode_both_ends: bool = False,
                    pairs: Path | None = None, batch_size: int | None = None,
                    min_qscore: int = 10, device: str = "cuda:0", verify_assets: bool = True,
                    selected_binding: dict | None = None,
                    allow_multiple_runs: bool = False,
                    scientific_tools: set[str] | None = None) -> dict[str, Any]:
    lock = load_lock(Path(lock_path))
    molecule = str(molecule).strip().lower()
    quality = str(quality).strip().lower()
    mode = str(mode).strip().lower()
    modified_bases = str(modified_bases or "none").strip()
    if mode not in {"simplex", "duplex"}:
        raise ValueError("mode must be simplex or duplex")
    if molecule == "rna" and mode == "duplex":
        raise ValueError("RNA duplex is unsupported by the locked runtime")
    if mode == "duplex" and barcode_kit:
        raise ValueError("barcode classification is unsupported for duplex by the locked runtime")
    if barcode_kit and barcode_kit not in lock["barcoding"]["accepted_kits"]:
        raise ValueError("unsupported barcode kit")
    if sample_sheet and not barcode_kit:
        raise ValueError("sample sheet requires a barcode kit")
    modified_models = resolve_modified_bases(lock, molecule, quality, mode, modified_bases)
    modified_bases = canonical_modified_bases(modified_models)
    if not DEVICE.fullmatch(str(device)):
        raise ValueError("device must be cpu or an explicit CUDA device selection")
    policy = lock["policy"]
    batch = batch_size if batch_size is not None else policy["default_batch_size"][mode]
    if isinstance(batch, bool) or not isinstance(batch, int):
        raise ValueError("batch size must be an integer")
    if batch < int(policy["batch_size_min"]):
        raise ValueError("batch size must be a non-negative integer (0 = native auto)")
    qscore = int(min_qscore)
    if qscore < 0 or qscore > 30:
        raise ValueError("min_qscore must be an integer from 0 through 30")

    root = Path(pod5_root)
    if root.is_symlink():
        raise ValueError("POD5 root may not be a symlink")
    root = root.resolve(strict=True)
    ancillary: set[Path] = set()
    if pairs is not None:
        ancillary.add(_confined_file(Path(pairs), root, "duplex pairs file"))
    if sample_sheet is not None and _inside(Path(sample_sheet), root):
        ancillary.add(_confined_file(Path(sample_sheet), root, "sample sheet"))
    files = _pod5_files(root, ancillary)
    # A retained POD5 was hashed when it was acquired; the same version is not hashed again.
    acquired_files = ((selected_binding or {}).get('inputs') or {}).get('files')
    inventory, read_ids = _read_pod5_inventory(files, root, acquired_files if isinstance(acquired_files, dict) else None)
    _validate_chemistry(lock, molecule, inventory, allow_multiple_runs)

    model = resolve_model(lock, molecule, quality)
    pairs_record = None
    stereo = None
    if mode == "duplex":
        if pairs is None:
            raise ValueError("duplex mode requires a confined pairs file")
        pairs_record = _validate_pairs(Path(pairs), root, read_ids)
        stereo = dict(lock["models"]["stereo"])
    elif pairs is not None:
        raise ValueError("pairs file is only valid in duplex mode")
    sheet_record = _validate_sample_sheet(Path(sample_sheet), root, str(barcode_kit), inventory) if sample_sheet is not None else None

    selected_binding = selected_binding or {}
    model_bindings = selected_binding.get('models', {})
    owned_inputs = selected_binding.get('inputs', {})
    if owned_inputs:
        observed_inputs = {item['relative_path']: {'sha256': item['sha256'], 'bytes': item['bytes']} for item in inventory['files']}
        owned_identity = {name: {'sha256': row.get('sha256'), 'bytes': row.get('bytes')}
                          for name, row in (owned_inputs.get('files') or {}).items() if isinstance(row, dict)}
        if owned_identity == observed_inputs and owned_inputs.get('representation_id'):
            inventory['retained'] = True
            inventory['retained_source'] = {key: owned_inputs[key] for key in ('representation_id', 'manifest_sha256')}
    assets: dict[str, Any] = {"verified": False}
    if verify_assets:
        runtime_sif, image_identity = _verified_runtime_location(
            Path(runtime_sif), lock["dorado"]["sif_sha256"]
        )
        completed = subprocess.run(
            [container_executable("apptainer"), "exec", str(runtime_sif), "dorado", "--version"],
            text=True,
            capture_output=True,
            check=False,
            timeout=_container_probe_timeout_seconds(),
        )
        version = (completed.stdout or completed.stderr).strip().splitlines()[0] if (completed.stdout or completed.stderr).strip() else ""
        if completed.returncode != 0 or not _dorado_version_compatible(version, lock["dorado"]["version"]):
            raise ValueError("Dorado runtime version identity mismatch")
        capabilities = _verify_runtime_capabilities(runtime_sif, lock, mode=mode, barcode_kit=barcode_kit, modified_bases=modified_bases,
                                                    scientific_tools=scientific_tools)
        verified_models = {"base": verify_model_identity(model, Path(model_root) / model["id"], model_bindings.get(model["id"]))}
        if stereo:
            verified_models["stereo"] = verify_model_identity(stereo, Path(model_root) / stereo["id"], model_bindings.get(stereo["id"]))
        if modified_models:
            verified_models["modified_bases"] = {
                mod_model["id"]: verify_model_identity(mod_model, Path(model_root) / mod_model["id"], model_bindings.get(mod_model["id"]))
                for mod_model in modified_models
            }
        if image_identity is not None:
            # The image was hashed when it was located; here only its version is compared.
            if verify_image(runtime_sif, image_identity["sha256"], _read_body=False) != image_identity:
                raise ValueError("Dorado runtime canonical object identity changed during preflight")
            runtime_digest = image_identity["sha256"]
        else:
            runtime_digest = _sha256(runtime_sif)
        assets = {"verified": True, "runtime_sif": {"path": str(runtime_sif), "sha256": runtime_digest, "version": version,
                                                      "file_version": _file_version(runtime_sif)}, "capabilities": capabilities, "models": verified_models}

    return {
        "schema": SCHEMA,
        "lock": {"path": str(Path(lock_path).resolve()), "sha256": _sha256(Path(lock_path))},
        "runtime": {"version": lock["dorado"]["version"],
                    "sif_sha256": assets["runtime_sif"]["sha256"] if assets.get("verified") else lock["dorado"]["sif_sha256"],
                    "locked_sif_sha256": lock["dorado"]["sif_sha256"], "assets": assets},
        "inputs": {"root": str(root), **inventory},
        "selection": {
            "molecule": molecule, "quality": quality, "mode": mode,
            "model_id": model["id"], "model_aggregate_sha256": model["aggregate_sha256"],
            "stereo_model_id": stereo["id"] if stereo else None,
            "modified_bases": modified_bases,
            "modified_bases_model_ids": [mod_model["id"] for mod_model in modified_models],
        },
        "pairs": pairs_record,
        "barcoding": {"kit": barcode_kit,
                      **({"both_ends": True} if barcode_kit and barcode_both_ends
                         and barcode_kit in lock["barcoding"].get("both_ends_kits", ()) else {}),
                      "sample_sheet": sheet_record, "sample_sheet_sha256": sheet_record["sha256"] if sheet_record else None},
        "execution_policy": {
            "device": str(device),
            "batch_size": batch,
            "min_qscore": qscore,
            "runtime_network": "forbidden",
            "model_download": "forbidden",
        },
    }


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lock", required=True, type=Path)
    parser.add_argument("--pod5-root", required=True, type=Path)
    parser.add_argument("--molecule", required=True, choices=("dna", "rna"))
    parser.add_argument("--quality", required=True, choices=("fast", "hac", "sup"))
    parser.add_argument("--mode", default="simplex", choices=("simplex", "duplex"))
    parser.add_argument("--model-root", required=True, type=Path)
    parser.add_argument("--runtime-sif", required=True, type=Path)
    parser.add_argument("--modified-bases", default="none")
    parser.add_argument("--barcode-kit")
    parser.add_argument("--barcode-both-ends", action="store_true")
    parser.add_argument("--sample-sheet", type=Path)
    parser.add_argument("--pairs", type=Path)
    parser.add_argument("--batch-size", type=int)
    parser.add_argument("--min-qscore", type=int, default=10)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--selected-binding-json", default="{}")
    parser.add_argument("--allow-multiple-runs", action="store_true")
    parser.add_argument("--scientific-tools", help="comma-separated tools this run uses; default checks all")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    payload = build_preflight(lock_path=args.lock, pod5_root=args.pod5_root, molecule=args.molecule,
        quality=args.quality, mode=args.mode, model_root=args.model_root, runtime_sif=args.runtime_sif,
        modified_bases=args.modified_bases, barcode_kit=args.barcode_kit, sample_sheet=args.sample_sheet,
        barcode_both_ends=args.barcode_both_ends,
        pairs=args.pairs, batch_size=args.batch_size, min_qscore=args.min_qscore,
        device=args.device, verify_assets=True, selected_binding=json.loads(args.selected_binding_json),
        allow_multiple_runs=args.allow_multiple_runs,
        scientific_tools=({name for name in args.scientific_tools.split(",") if name}
                          if args.scientific_tools is not None else None))
    _atomic_json(args.output, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
