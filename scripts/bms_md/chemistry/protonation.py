"""Static-pH protonation state assignment via PROPKA3 + PDB2PQR."""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

PROTONATION_RECEIPT_SCHEMA = "bms.md.protonation-receipt.v1"
PROTONATION_METHOD = "propka3_pdb2pqr"

# Canonical 3-letter AMBER residue names (used to safely strip N-/C-terminal prefixes
# such as NALA -> ALA, CGLU -> GLU, NASH -> ASH emitted by pdb2pqr --ffout=AMBER).
_STANDARD_AMBER_RESNAMES = frozenset({
    "ALA", "ARG", "ASN", "ASP", "ASH", "CYS", "CYM", "CYX",
    "GLN", "GLU", "GLH", "GLY", "HIS", "HID", "HIE", "HIP",
    "ILE", "LEU", "LYS", "LYN", "MET", "PHE", "PRO", "SER",
    "THR", "TRP", "TYR", "VAL", "ACE", "NME", "NHE",
    "DA", "DT", "DG", "DC", "RA", "RU", "RG", "RC",
    "DA5", "DA3", "DT5", "DT3", "DG5", "DG3", "DC5", "DC3",
})

_ALT_TO_AMBER_RESNAME: dict[str, str] = {
    "HSD": "HID",
    "HSE": "HIE",
    "HSP": "HIP",
    "HISD": "HID",
    "HISE": "HIE",
    "HISP": "HIP",
    "HISH": "HIP",
    "ASPP": "ASH",
    "ASPH": "ASH",
    "GLUP": "GLH",
    "GLUH": "GLH",
    "LSN": "LYN",
    "LYSN": "LYN",
    "CYSH": "CYS",
    "CYS2": "CYX",
}

_CANONICAL_PARENT_RESNAME: dict[str, str] = {
    "ASH": "ASP",
    "GLH": "GLU",
    "HID": "HIS",
    "HIE": "HIS",
    "HIP": "HIS",
    "LYN": "LYS",
    "CYM": "CYS",
    "CYX": "CYS",
}

_TITRATABLE_RESNAMES = frozenset({
    "ASP", "ASH", "GLU", "GLH", "HIS", "HID", "HIE", "HIP",
    "LYS", "LYN", "CYS", "CYM", "CYX", "TYR", "ARG",
})

_NONDEFAULT_AMBER_STATES = frozenset({
    "ASH", "GLH", "HID", "HIE", "HIP", "LYN", "CYM", "CYX",
})

_TWO_CHAR_ELEMENTS = frozenset({
    "CL", "NA", "MG", "ZN", "FE", "CU", "MN", "CO", "NI", "SE", "BR", "CA",
})


def _validate_ph(ph: float) -> float:
    if isinstance(ph, bool) or not isinstance(ph, (int, float)):
        raise ValueError("ph must be a number between 0 and 14")
    value = float(ph)
    if not math.isfinite(value) or not (0.0 <= value <= 14.0):
        raise ValueError(f"ph must be finite and between 0.0 and 14.0 (got {ph!r})")
    return value


def _normalize_amber_resname(raw_resname: str) -> str:
    name = str(raw_resname or "").strip().upper()
    if name in _ALT_TO_AMBER_RESNAME:
        return _ALT_TO_AMBER_RESNAME[name]
    if len(name) == 4 and name[0] in ("N", "C") and name[1:] in _STANDARD_AMBER_RESNAMES:
        return name[1:]
    if len(name) == 4 and name[0] in ("N", "C") and name[1:] in _ALT_TO_AMBER_RESNAME:
        return _ALT_TO_AMBER_RESNAME[name[1:]]
    return name


def _infer_element(atom_name: str, resname: str) -> str:
    cleaned = re.sub(r"^[0-9]+", "", atom_name.strip().upper())
    if not cleaned:
        return " "
    # Standard amino acid / nucleic backbone and sidechain atoms use 1-letter elements
    if resname in _STANDARD_AMBER_RESNAMES:
        return cleaned[0]
    if len(cleaned) >= 2 and cleaned[:2] in _TWO_CHAR_ELEMENTS:
        return cleaned[:2]
    return cleaned[0]


def _format_pdb_atom_name(atom_name: str) -> str:
    name = atom_name.strip()
    if len(name) >= 4:
        return name[:4]
    return f" {name:<3s}"


def _extract_source_pdb_metadata(pdb_text: str) -> tuple[dict[tuple[str, int], str], set[tuple[str, int]]]:
    """Extract original residue names and any disulfide-bonded CYX residues from input PDB."""
    orig_resnames: dict[tuple[str, int], str] = {}
    cyx_keys: set[tuple[str, int]] = set()
    for line in pdb_text.splitlines():
        if line.startswith("SSBOND") and len(line) >= 35:
            chain1 = line[15:16].strip()
            res1_s = line[17:21].strip()
            chain2 = line[29:30].strip()
            res2_s = line[31:35].strip()
            if res1_s.lstrip("-").isdigit():
                cyx_keys.add((chain1, int(res1_s)))
            if res2_s.lstrip("-").isdigit():
                cyx_keys.add((chain2, int(res2_s)))
            continue
        if not line.startswith(("ATOM  ", "HETATM")):
            continue
        padded = line.ljust(80)
        resname = padded[17:20].strip().upper()
        chain = padded[21:22].strip()
        resid_str = padded[22:26].strip()
        if not resname or not resid_str.lstrip("-").isdigit():
            continue
        key = (chain, int(resid_str))
        orig_resnames.setdefault(key, resname)
        if resname in ("CYX", "CYS2"):
            cyx_keys.add(key)
    return orig_resnames, cyx_keys


def _convert_mmcif_to_single_model_pdb(source_text: str, destination: Path) -> None:
    from Bio.PDB import MMCIFParser, PDBIO

    parser = MMCIFParser(QUIET=True)
    structure = parser.get_structure("source", io.StringIO(source_text))
    models = list(structure.get_models())
    if len(models) != 1:
        raise ValueError(
            f"Static pH protonation requires a single-model structure (found {len(models)} models)"
        )
    io_writer = PDBIO()
    io_writer.set_structure(structure)
    io_writer.save(str(destination))


def parse_propka_pka(pka_text: str) -> dict[tuple[str, int], tuple[str, float | None]]:
    """Parse PROPKA 3 SUMMARY OF THIS PREDICTION table into {(chain, resid): (resname, pka)}."""
    results: dict[tuple[str, int], tuple[str, float | None]] = {}
    in_summary = False
    for raw_line in pka_text.splitlines():
        stripped = raw_line.strip()
        if not in_summary:
            if "SUMMARY OF THIS PREDICTION" in stripped:
                in_summary = True
            continue
        if not stripped:
            continue
        if stripped.startswith("---"):
            if results:
                break
            continue
        if stripped.startswith("Group"):
            continue
        tokens = stripped.split()
        if len(tokens) < 4:
            continue
        group = tokens[0].upper()
        if group in ("N+", "C-") or not re.fullmatch(r"[A-Z]{3}", group):
            continue
        resid_token = tokens[1]
        resid_match = re.fullmatch(r"(-?[0-9]+)[A-Za-z]?", resid_token)
        if not resid_match:
            continue
        resid = int(resid_match.group(1))
        pka_candidate = tokens[2].rstrip("*")
        is_numeric_pka = pka_candidate.upper() == "XXX" or bool(
            re.fullmatch(r"[-+]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)", pka_candidate)
        )
        if is_numeric_pka and len(tokens) == 4:
            chain = ""
            pka_raw = pka_candidate
        else:
            chain = "" if tokens[2] in ("_", "-") else tokens[2]
            pka_raw = tokens[3].rstrip("*")
        predicted_pka: float | None = None
        if pka_raw.upper() != "XXX":
            try:
                val = float(pka_raw)
                if math.isfinite(val):
                    predicted_pka = val
            except ValueError:
                predicted_pka = None
        results[(chain, resid)] = (group, predicted_pka)
    return results


def _parse_pqr_atom_line(line: str) -> tuple[str, int, str, str, str, int, str, float, float, float, float] | None:
    record = line[:6].strip()
    if record not in ("ATOM", "HETATM"):
        return None
    rest = line[6:].split()
    if len(rest) < 9:
        return None
    try:
        x, y, z, charge, _radius = (float(tok) for tok in rest[-5:])
    except ValueError:
        return None
    prefix = rest[:-5]
    if len(prefix) == 5:
        serial_s, atom_name, resname, chain, resid_s = prefix
    elif len(prefix) == 4:
        serial_s, atom_name, resname, resid_s = prefix
        chain = ""
    else:
        return None
    try:
        serial = int(serial_s)
    except ValueError:
        serial = 0
    resid_match = re.fullmatch(r"(-?[0-9]+)([A-Za-z]?)", resid_s)
    if not resid_match:
        return None
    resid = int(resid_match.group(1))
    icode = resid_match.group(2)
    chain_clean = "" if chain in ("_", "-") else chain[:1]
    return record, serial, atom_name, resname, chain_clean, resid, icode, x, y, z, charge


def pqr_to_amber_pdb(
    pqr_text: str,
    *,
    source_cyx_keys: set[tuple[str, int]] | None = None,
    source_resnames: Mapping[tuple[str, int], str] | None = None,
) -> tuple[str, dict[tuple[str, int], str], float]:
    """Convert a PDB2PQR PQR file back to a clean AMBER-named PDB.

    Preserves chain IDs, TER records, and CYX disulfide naming (ASH/GLH/HID/HIE/HIP/LYN/CYM/CYX).
    Returns (pdb_text, assigned_resnames_by_chain_resid, net_charge).
    """
    cyx_keys = set(source_cyx_keys or ())
    assigned_resnames: dict[tuple[str, int], str] = {}
    out_lines: list[str] = []
    net_charge = 0.0
    atom_serial = 0
    last_chain: str | None = None
    last_was_ter = True

    for raw_line in pqr_text.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("TER"):
            if not last_was_ter:
                out_lines.append("TER")
                last_was_ter = True
                last_chain = None
            continue
        parsed = _parse_pqr_atom_line(raw_line)
        if parsed is None:
            continue
        record, _src_serial, atom_name, raw_resname, chain, resid, icode, x, y, z, charge = parsed
        key = (chain, resid)
        resname = _normalize_amber_resname(raw_resname)

        if key in cyx_keys or resname == "CYX":
            resname = "CYX"
            if atom_name.upper() in ("HG", "HG1"):
                continue

        if last_chain is not None and chain != last_chain and record == "ATOM" and not last_was_ter:
            out_lines.append("TER")
            last_was_ter = True

        atom_serial += 1
        serial_col = ((atom_serial - 1) % 99999) + 1
        atom_col = _format_pdb_atom_name(atom_name)
        chain_col = chain if chain else " "
        icode_col = icode if icode else " "
        element = _infer_element(atom_name, resname)
        pdb_line = (
            f"{record:<6s}{serial_col:5d} {atom_col} {resname:>3s} {chain_col}{resid:4d}{icode_col}   "
            f"{x:8.3f}{y:8.3f}{z:8.3f}  1.00  0.00          {element:>2s}"
        )
        out_lines.append(pdb_line)
        assigned_resnames[key] = resname
        net_charge += charge
        last_chain = chain if record == "ATOM" else last_chain
        last_was_ter = False

    if not out_lines:
        raise RuntimeError("PDB2PQR produced a PQR file with no ATOM/HETATM records")
    if not last_was_ter:
        out_lines.append("TER")
    out_lines.append("END")
    return "\n".join(out_lines) + "\n", assigned_resnames, round(net_charge, 4)


def _resolve_pdb2pqr_executable() -> str:
    sibling_dir = Path(sys.executable).resolve().parent
    for name in ("pdb2pqr", "pdb2pqr30"):
        candidate = sibling_dir / name
        if candidate.is_file():
            return str(candidate)
    for name in ("pdb2pqr", "pdb2pqr30"):
        found = shutil.which(name)
        if found:
            return found
    return "pdb2pqr"


def _run_pdb2pqr(
    input_pdb: Path,
    output_pqr: Path,
    ph: float,
    *,
    work_dir: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> None:
    cli_args = [
        "--titration-state-method=propka",
        f"--with-ph={ph}",
        "--ff=AMBER",
        "--ffout=AMBER",
        "--keep-chain",
        str(input_pdb),
        str(output_pqr),
    ]
    executable = _resolve_pdb2pqr_executable()
    cmd = [executable, *cli_args]
    effective_runner = runner if runner is not None else subprocess.run
    try:
        completed = effective_runner(
            cmd,
            cwd=work_dir,
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except FileNotFoundError:
        try:
            from pdb2pqr.main import build_main_parser, main_driver

            parser = build_main_parser()
            parsed_args = parser.parse_args(cli_args)
            main_driver(parsed_args)
            if output_pqr.is_file():
                return
        except ImportError:
            pass
        try:
            completed = effective_runner(
                [sys.executable, "-m", "pdb2pqr", *cli_args],
                cwd=work_dir,
                check=False,
                capture_output=True,
                text=True,
                timeout=600,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError("pdb2pqr/propka execution failed: executable not found") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"pdb2pqr/propka execution failed: {exc}") from exc

    if completed.returncode != 0 or not output_pqr.is_file():
        detail = ((completed.stderr or "") + "\n" + (completed.stdout or "")).strip()[-1200:]
        raise RuntimeError(f"pdb2pqr failed (rc={completed.returncode}): {detail}")


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def assign_static_protonation(
    source_pdb: Path | str,
    output_pdb: Path | str,
    ph: float,
    receipt_path: Path | str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> dict[str, Any]:
    """Assign static pH protonation states via PROPKA3 + PDB2PQR and emit clean AMBER PDB + receipt."""
    ph_value = _validate_ph(ph)
    src = Path(source_pdb).expanduser().resolve()
    dst = Path(output_pdb).expanduser().resolve()
    receipt_file = Path(receipt_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"source structure does not exist: {src}")

    source_text = src.read_text(encoding="utf-8", errors="strict")
    with tempfile.TemporaryDirectory(prefix="bms-propka-") as tmp:
        work_dir = Path(tmp)
        work_input = work_dir / "input.pdb"
        if any(line.lstrip().startswith("_atom_site.") for line in source_text.splitlines()):
            _convert_mmcif_to_single_model_pdb(source_text, work_input)
            source_text = work_input.read_text(encoding="utf-8", errors="strict")
        else:
            work_input.write_text(source_text, encoding="utf-8")

        orig_resnames, source_cyx_keys = _extract_source_pdb_metadata(source_text)
        pqr_path = work_dir / "protonated.pqr"
        _run_pdb2pqr(work_input, pqr_path, ph_value, work_dir=work_dir, runner=runner)

        pqr_text = pqr_path.read_text(encoding="utf-8", errors="replace")
        pdb_text, assigned_resnames, net_charge = pqr_to_amber_pdb(
            pqr_text,
            source_cyx_keys=source_cyx_keys,
            source_resnames=orig_resnames,
        )

        pka_candidates = sorted(
            [*work_dir.glob("*.pka"), *work_dir.glob("*.propka"), *work_dir.glob("*.log")],
            key=lambda p: p.name,
        )
        pka_map: dict[tuple[str, int], tuple[str, float | None]] = {}
        for cand in pka_candidates:
            pka_text = cand.read_text(encoding="utf-8", errors="replace")
            parsed = parse_propka_pka(pka_text)
            if parsed:
                pka_map = parsed
                break

        keys_to_record: set[tuple[str, int]] = set(pka_map.keys())
        for key, assigned in assigned_resnames.items():
            if assigned in _NONDEFAULT_AMBER_STATES:
                keys_to_record.add(key)
            elif key in orig_resnames and orig_resnames[key] in _TITRATABLE_RESNAMES:
                keys_to_record.add(key)

        residue_states: list[dict[str, Any]] = []
        for chain, resid in sorted(keys_to_record, key=lambda item: (item[0], item[1])):
            assigned = assigned_resnames.get((chain, resid))
            pka_entry = pka_map.get((chain, resid))
            if assigned is None and pka_entry is None:
                continue
            orig = orig_resnames.get((chain, resid))
            if orig is None and pka_entry is not None:
                orig = pka_entry[0]
            if orig is None and assigned is not None:
                orig = _CANONICAL_PARENT_RESNAME.get(assigned, assigned)
            if assigned is None:
                assigned = orig or ""
            predicted_pka = pka_entry[1] if pka_entry is not None else None
            residue_states.append(
                {
                    "chain": chain,
                    "resid": int(resid),
                    "orig_resname": orig,
                    "assigned_resname": assigned,
                    "predicted_pka": predicted_pka,
                }
            )

        receipt: dict[str, Any] = {
            "schema": PROTONATION_RECEIPT_SCHEMA,
            "method": PROTONATION_METHOD,
            "ph": ph_value,
            "residue_states": residue_states,
            "net_charge": net_charge,
        }
        _atomic_write_text(dst, pdb_text)
        _atomic_write_text(
            receipt_file,
            json.dumps(receipt, indent=2, sort_keys=True) + "\n",
        )
        return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bms-md-protonation",
        description="Assign static-pH AMBER protonation states via PROPKA3 + PDB2PQR",
    )
    parser.add_argument("--input", type=Path, required=True, help="Input PDB or mmCIF structure")
    parser.add_argument("--output", type=Path, required=True, help="Output AMBER-named PDB")
    parser.add_argument("--ph", type=float, required=True, help="Target pH (0.0-14.0)")
    parser.add_argument("--receipt", type=Path, required=True, help="Output protonation_receipt.json path")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    assign_static_protonation(args.input, args.output, args.ph, args.receipt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
