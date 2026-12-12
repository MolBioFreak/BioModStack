#!/usr/bin/env python3
"""Run one sequence designer over every input design for the resequence loop.

Each designer loads its model weights once per invocation across all input PDBs:
- LigandMPNN reuses a single in-process ``MPNNInferenceEngine`` instance.
- Caliby prepares a single multi-ensemble request, executes ``run_caliby_experimental``
  once, and partitions native outputs back into isolated per-PDB directories.
- ProtonPottsMPNN reuses a single in-process ``PottsMPNNPHEngine`` instance.

Position selection is explicit: ``--fixed-positions`` keeps residues,
``--designable-positions`` frees only those residues. The native outputs are then
converted to one PDB per design by designer_outputs_to_pdb.py. Nothing here chooses
scientific settings; ProtonPottsMPNN has no position control and ignores them.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = re.compile(r"^([A-Za-z]+)(-?\d+)([A-Za-z]?)(?:-(-?\d+)([A-Za-z]?))?$")


def _ensure_scripts_on_path() -> None:
    here = str(HERE)
    if here not in sys.path:
        sys.path.insert(0, here)


def expand(spec: str, pdb: Path | None = None) -> list[str]:
    """Resolve author selectors against the input; without it only range endpoints are known for insertions."""
    if pdb is not None:
        _ensure_scripts_on_path()
        from add_fixed_labels_from_spec import parse_position_spec, residue_token_from_line
        domain = list(dict.fromkeys(r for line in pdb.read_text().splitlines()
                                   if line.startswith("ATOM") and (r := residue_token_from_line(line))))
        selected = parse_position_spec(spec, domain)
        return [f"{c}{n}{i}" for c, n, i in domain if (c, n, i) in selected]
    out: list[str] = []
    for token in (t.strip() for t in spec.split(",")):
        if not token:
            continue
        m = SPEC.match(token)
        if not m:
            raise ValueError(f"unreadable position {token!r}; use e.g. A1-20,B5")
        chain, start, icode, end, end_icode = m.groups()
        if end is None:
            out.append(f"{chain}{start}{icode}")
        elif icode or end_icode:
            out.extend(dict.fromkeys((f"{chain}{start}{icode}", f"{chain}{end}{end_icode}")))
        else:
            out.extend(f"{chain}{n}" for n in range(min(int(start), int(end)), max(int(start), int(end)) + 1))
    return out


def residues_of(pdb: Path) -> list[str]:
    seen: dict[str, None] = {}
    for line in pdb.read_text().splitlines():
        if line.startswith("ATOM"):
            seen[f"{line[21].strip()}{line[22:26].strip()}{line[26].strip()}"] = None
    return list(seen)


def complement(pdb: Path, designable: list[str]) -> list[str]:
    free = set(designable)
    return [r for r in residues_of(pdb) if r not in free]


def spec_of(residues: list[str]) -> str:
    return ",".join(residues)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _default_run(command: list[str]) -> None:
    subprocess.run(command, check=True)


run = _default_run


def fixed_scope(template: dict, pdb: Path, fixed: str, designable: str, args) -> list[str]:
    """Compose selectors against this input, never another source's residue axis."""
    _ensure_scripts_on_path()
    chains = getattr(args, "design_chains", "") or template.get("loop_design_chains", "")
    selected_chains = {c.strip() for c in chains.split(",") if c.strip()}
    keep = set(expand(fixed, pdb))
    change = set(expand(designable, pdb)) if designable else None
    from add_fixed_labels_from_spec import residue_token_from_line
    outside = {f"{r[0]}{r[1]}{r[2]}" for line in pdb.read_text().splitlines()
               if (r := residue_token_from_line(line)) and selected_chains and r[0] not in selected_chains}
    return [r for r in residues_of(pdb) if r in keep or r in outside or (change is not None and r not in change)]


def _ligandmpnn_request(template: dict, pdb: Path, fixed: str, designable: str, args) -> dict:
    request = copy.deepcopy(template)
    options = request["options"]
    if fixed and designable:
        raise ValueError("choose fixed or designable positions, not both")
    request.pop("loop_design_chains", None)
    options["fixed_residues"] = fixed_scope(template, pdb, fixed, designable, args) or None
    options["designed_residues"] = None
    request["write_structures"] = True
    return request


def ligandmpnn(template: dict, pdb: Path, work: Path, fixed: str, designable: str, args,
               *, engine=None) -> Path:
    request = _ligandmpnn_request(template, pdb, fixed, designable, args)
    (work / "request.json").write_text(json.dumps(request))
    native = work / "native"
    if engine is None and run is not _default_run:
        run([sys.executable, str(HERE / "run_ligandmpnn_design.py"), "--request", str(work / "request.json"),
             "--input", str(pdb), "--output", str(native)])
        return native
    _ensure_scripts_on_path()
    import run_ligandmpnn_design  # noqa: E402
    if engine is None:
        run_ligandmpnn_design._configure_jit_cache()
    run_ligandmpnn_design.execute(request, pdb, native, engine=engine)
    return native


def ligandmpnn_batch(template: dict, items: list[tuple[Path, Path]], fixed: str, designable: str, args,
                     *, engine_class=None) -> list[Path]:
    if not items:
        return []
    if engine_class is None and run is not _default_run:
        return [ligandmpnn(template, pdb, work, fixed, designable, args) for pdb, work in items]
    prepared: list[tuple[Path, Path, dict]] = []
    for pdb, work in items:
        request = _ligandmpnn_request(template, pdb, fixed, designable, args)
        (work / "request.json").write_text(json.dumps(request))
        prepared.append((pdb, work, request))
    _ensure_scripts_on_path()
    import run_ligandmpnn_design  # noqa: E402
    run_ligandmpnn_design._configure_jit_cache()
    engine = run_ligandmpnn_design.build_engine(engine_class=engine_class, out_directory=None)
    outputs: list[Path] = []
    for pdb, work, request in prepared:
        native = work / "native"
        run_ligandmpnn_design.execute(request, pdb, native, engine=engine)
        outputs.append(native)
    return outputs


def _caliby_state(template: dict, pdb: Path, fixed: str, designable: str, args) -> dict:
    return {
        "state_id": "input",
        "path": str(pdb),
        "fixed_pos_seq": spec_of(fixed_scope(template, pdb, fixed, designable, args)),
        "fixed_pos_scn": "",
        "fixed_pos_override_seq": "",
        "pos_restrict_aatype": "",
        "symmetry_pos": "",
    }


def _caliby_request(template: dict, ensembles: list[dict]) -> dict:
    request = copy.deepcopy(template)
    request.pop("loop_design_chains", None)
    request["ensembles"] = ensembles
    return request


def _unique_ensemble_ids(pdbs: list[Path]) -> list[str]:
    stems = [pdb.stem for pdb in pdbs]
    if len(set(stems)) == len(stems):
        return stems
    used: set[str] = set()
    ids: list[str] = []
    for index, stem in enumerate(stems):
        candidate = f"{stem}__{index:06d}"
        while candidate in used:
            candidate += "_"
        used.add(candidate)
        ids.append(candidate)
    return ids


def caliby(template: dict, pdb: Path, work: Path, fixed: str, designable: str, args) -> Path:
    _ensure_scripts_on_path()
    from prep_caliby_request import prepare_request  # noqa: E402

    state = _caliby_state(template, pdb, fixed, designable, args)
    request = _caliby_request(template, [{"ensemble_id": pdb.stem, "states": [state]}])
    prepare_request(request, work / "request")
    native = work / "native"
    if run is _default_run:
        import run_caliby_experimental  # noqa: E402
        run_caliby_experimental.run((work / "request").resolve(), native.resolve())
    else:
        run([sys.executable, str(HERE / "run_caliby_experimental.py"), "--request-dir", str(work / "request"),
             "--output-dir", str(native)])
    return native


def _stage_per_pdb_caliby_request(template: dict, pdb: Path, state: dict,
                                  source_entry: dict, batch_req_dir: Path,
                                  per_pdb_req_dir: Path) -> dict:
    per_pdb_req_dir.mkdir(parents=True, exist_ok=True)
    rel_structure = Path(source_entry["path"])
    src_structure = (batch_req_dir / rel_structure).resolve()
    dst_structure = per_pdb_req_dir / rel_structure
    dst_structure.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_structure, dst_structure)
    dst_structure.chmod(0o444)

    per_requested = _caliby_request(template, [{"ensemble_id": pdb.stem, "states": [copy.deepcopy(state)]}])
    effective_state = copy.deepcopy(state)
    effective_state["path"] = source_entry["path"]
    per_effective = _caliby_request(template, [{"ensemble_id": pdb.stem, "states": [effective_state]}])
    per_doc = {
        "requested": per_requested,
        "effective": per_effective,
        "sources": [copy.deepcopy(source_entry)],
    }
    (per_pdb_req_dir / "request.json").write_text(json.dumps(per_doc, indent=2))
    return per_doc


def _partition_caliby_batch_outputs(
    template: dict,
    prepared: list[tuple[Path, Path, dict, str, dict]],
    batch_req_dir: Path,
    batch_native_dir: Path,
    *,
    allow_unstructured_fallback: bool,
) -> list[Path]:
    per_docs: list[dict] = []
    for pdb, work, state, _batch_ensemble_id, source_entry in prepared:
        per_docs.append(
            _stage_per_pdb_caliby_request(
                template, pdb, state, source_entry, batch_req_dir, work / "request"
            )
        )

    results_path = batch_native_dir / "caliby_results.json"
    if not results_path.is_file():
        if allow_unstructured_fallback:
            outputs: list[Path] = []
            for _pdb, work, _state, _ens_id, _src in prepared:
                dest_native = work / "native"
                shutil.copytree(batch_native_dir, dest_native)
                outputs.append(dest_native)
            return outputs
        raise FileNotFoundError(f"Expected Caliby native results document at {results_path}")

    batch_payload = json.loads(results_path.read_text())
    raw_results_path = batch_native_dir / "native_results.json"
    batch_raw_results = json.loads(raw_results_path.read_text()) if raw_results_path.is_file() else None

    by_native_id = {entry["native_example_id"]: idx for idx, (_, _, _, _, entry) in enumerate(prepared)}
    by_ensemble_id = {batch_ens_id: idx for idx, (_, _, _, batch_ens_id, _) in enumerate(prepared)}

    all_records = batch_payload.get("records", [])
    buckets: list[list[tuple[int, dict]]] = [[] for _ in prepared]
    for orig_idx, record in enumerate(all_records):
        native_block = record.get("native") or {}
        source_block = record.get("source") or {}
        example_id = native_block.get("example_id")
        ensemble_id = source_block.get("ensemble_id")
        idx_from_example = by_native_id.get(example_id) if example_id is not None else None
        idx_from_ensemble = by_ensemble_id.get(ensemble_id) if ensemble_id is not None else None
        if (
            idx_from_example is not None
            and idx_from_ensemble is not None
            and idx_from_example != idx_from_ensemble
        ):
            raise ValueError(
                f"Conflicting Caliby record attribution for record {record.get('record_id')!r}: "
                f"example_id={example_id!r} -> {idx_from_example}, "
                f"ensemble_id={ensemble_id!r} -> {idx_from_ensemble}"
            )
        target_idx = idx_from_example if idx_from_example is not None else idx_from_ensemble
        if target_idx is None:
            raise ValueError(
                f"Unmapped Caliby record {record.get('record_id')!r} "
                f"(example_id={example_id!r}, ensemble_id={ensemble_id!r})"
            )
        buckets[target_idx].append((orig_idx, record))

    batch_native_resolved = batch_native_dir.resolve()
    total_records = len(all_records)
    outputs = []
    for idx, (pdb, work, _state, _batch_ens_id, _src_entry) in enumerate(prepared):
        dest_native = work / "native"
        dest_native.mkdir(parents=True, exist_ok=True)
        dest_native_resolved = dest_native.resolve()
        per_doc = per_docs[idx]

        per_records: list[dict] = []
        matched_orig_indices: list[int] = []
        matched_dest_paths: list[str] = []
        for local_idx, (orig_idx, record) in enumerate(buckets[idx]):
            rel_path = Path(record["structure_path"])
            if rel_path.is_absolute():
                raise ValueError(f"Caliby structure_path must be relative: {record['structure_path']!r}")
            src_file = (batch_native_resolved / rel_path).resolve()
            if not src_file.is_relative_to(batch_native_resolved) or not src_file.is_file():
                raise ValueError(f"Missing or unowned Caliby structure: {record['structure_path']!r}")
            dst_file = (dest_native_resolved / rel_path).resolve()
            if not dst_file.is_relative_to(dest_native_resolved):
                raise ValueError(f"Caliby structure_path escapes output directory: {record['structure_path']!r}")
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst_file)

            part_record = copy.deepcopy(record)
            part_record["record_id"] = str(local_idx)
            if isinstance(part_record.get("native"), dict) and "out_pdb" in part_record["native"]:
                part_record["native"]["out_pdb"] = str(dst_file)
            if isinstance(part_record.get("source"), dict):
                part_record["source"] = {
                    **part_record["source"],
                    "ensemble_id": pdb.stem,
                    "conditioning_states": copy.deepcopy(per_doc["effective"]["ensembles"][0]["states"]),
                }
            per_records.append(part_record)
            matched_orig_indices.append(orig_idx)
            matched_dest_paths.append(str(dst_file))

        if isinstance(batch_raw_results, dict):
            per_raw = {}
            for key, values in batch_raw_results.items():
                if isinstance(values, list) and len(values) == total_records:
                    if key == "out_pdb":
                        per_raw[key] = list(matched_dest_paths)
                    else:
                        per_raw[key] = [copy.deepcopy(values[orig]) for orig in matched_orig_indices]
                else:
                    per_raw[key] = copy.deepcopy(values)
            (dest_native / "native_results.json").write_text(json.dumps(per_raw, indent=2) + "\n")

        per_payload = {
            **batch_payload,
            "request": copy.deepcopy(per_doc),
            "records": per_records,
        }
        (dest_native / "caliby_results.json").write_text(json.dumps(per_payload, indent=2) + "\n")
        outputs.append(dest_native)
    return outputs


def caliby_batch(template: dict, items: list[tuple[Path, Path]], fixed: str, designable: str, args,
                 *, batch_work: Path | None = None) -> list[Path]:
    if not items:
        return []
    _ensure_scripts_on_path()
    from prep_caliby_request import prepare_request  # noqa: E402

    ensemble_ids = _unique_ensemble_ids([pdb for pdb, _ in items])
    states: list[dict] = []
    ensembles: list[dict] = []
    for (pdb, _work), batch_ens_id in zip(items, ensemble_ids):
        state = _caliby_state(template, pdb, fixed, designable, args)
        states.append(state)
        ensembles.append({"ensemble_id": batch_ens_id, "states": [state]})

    batch_root = batch_work if batch_work is not None else (items[0][1].parent / "work_caliby_batch")
    batch_root.mkdir(parents=True, exist_ok=True)
    batch_req_dir = batch_root / "request"
    batch_native_dir = batch_root / "native"

    batch_request = _caliby_request(template, ensembles)
    batch_doc = prepare_request(batch_request, batch_req_dir)

    if run is _default_run:
        import run_caliby_experimental  # noqa: E402
        run_caliby_experimental.run(batch_req_dir.resolve(), batch_native_dir.resolve())
    else:
        run([
            sys.executable,
            str(HERE / "run_caliby_experimental.py"),
            "--request-dir", str(batch_req_dir),
            "--output-dir", str(batch_native_dir),
        ])

    prepared = [
        (pdb, work, state, batch_ens_id, source_entry)
        for (pdb, work), state, batch_ens_id, source_entry in zip(
            items, states, ensemble_ids, batch_doc["sources"]
        )
    ]
    return _partition_caliby_batch_outputs(
        template,
        prepared,
        batch_req_dir,
        batch_native_dir,
        allow_unstructured_fallback=(run is not _default_run),
    )


def _protonpotts_request(template: dict, pdb: Path) -> dict:
    request = copy.deepcopy(template)
    request["source"] = {"requested_path": pdb.name, "sha256": sha256(pdb)}
    return request


def protonpotts(template: dict, pdb: Path, work: Path, fixed: str, designable: str, args,
                *, engine=None, native_root: Path | None = None) -> Path:
    request = _protonpotts_request(template, pdb)
    (work / "request.json").write_text(json.dumps(request))
    native_out = work / "native"
    if engine is None and run is not _default_run:
        run([sys.executable, str(HERE / "run_protonpottsmpnn_design.py"), "--request", str(work / "request.json"),
             "--input", str(pdb), "--out", str(native_out), "--n-jobs", str(args.n_jobs), "--device", args.device])
        return native_out / "protonpottsmpnn_design"
    _ensure_scripts_on_path()
    import run_protonpottsmpnn_design  # noqa: E402
    root = native_root if native_root is not None else run_protonpottsmpnn_design.default_native_root()
    run_protonpottsmpnn_design.run(
        request, pdb, native_out, root,
        n_jobs=args.n_jobs, device=args.device, engine=engine,
    )
    return native_out / "protonpottsmpnn_design"


def protonpotts_batch(template: dict, items: list[tuple[Path, Path]], fixed: str, designable: str, args,
                      *, engine_class=None, native_root: Path | None = None) -> list[Path]:
    if not items:
        return []
    if engine_class is None and run is not _default_run:
        return [protonpotts(template, pdb, work, fixed, designable, args) for pdb, work in items]
    prepared: list[tuple[Path, Path, dict]] = []
    for pdb, work in items:
        request = _protonpotts_request(template, pdb)
        (work / "request.json").write_text(json.dumps(request))
        prepared.append((pdb, work, request))
    _ensure_scripts_on_path()
    import run_protonpottsmpnn_design  # noqa: E402
    root = native_root if native_root is not None else run_protonpottsmpnn_design.default_native_root()
    first_result_dir = prepared[0][1] / "native" / "protonpottsmpnn_design"
    engine = run_protonpottsmpnn_design.build_engine(
        prepared[0][2], root,
        out_directory=first_result_dir,
        device=args.device,
        engine_class=engine_class,
    )
    outputs: list[Path] = []
    for pdb, work, request in prepared:
        native_out = work / "native"
        run_protonpottsmpnn_design.run(
            request, pdb, native_out, root,
            n_jobs=args.n_jobs, device=args.device, engine=engine,
        )
        outputs.append(native_out / "protonpottsmpnn_design")
    return outputs


RUNNERS = {"ligandmpnn": ligandmpnn, "caliby": caliby, "protonpottsmpnn": protonpotts}
BATCH_RUNNERS = {
    "ligandmpnn": ligandmpnn_batch,
    "caliby": caliby_batch,
    "protonpottsmpnn": protonpotts_batch,
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=sorted(RUNNERS))
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--fixed-positions", default="")
    parser.add_argument("--designable-positions", default="")
    parser.add_argument("--design-chains", default="")
    parser.add_argument("--native-out-dir", type=Path, default=Path("native_results"))
    parser.add_argument("--n-jobs", type=int, default=1)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    if args.engine == "protonpottsmpnn" and (args.fixed_positions or args.designable_positions):
        print("note: ProtonPottsMPNN chooses its own sites; fixed/designable positions are not applied", file=sys.stderr)
    template = json.loads(args.template.read_text())
    inputs = sorted(args.input_dir.glob("*.pdb"))
    if not inputs:
        raise SystemExit(f"no input PDB files in {args.input_dir}")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    _ensure_scripts_on_path()
    import designer_outputs_to_pdb as convert  # noqa: E402

    items: list[tuple[Path, Path]] = []
    for index, pdb in enumerate(inputs):
        work = Path(f"work_{index:03d}")
        work.mkdir()
        items.append((pdb, work))

    native_dirs = BATCH_RUNNERS[args.engine](
        template, items, args.fixed_positions, args.designable_positions, args
    )

    for (pdb, work), native in zip(items, native_dirs):
        staging = work / "pdbs"
        staging.mkdir()
        if args.engine == "ligandmpnn":
            written = convert.ligandmpnn(native, staging)
        elif args.engine == "caliby":
            written = convert.caliby(native, staging)
        else:
            written = convert.protonpotts(native, pdb, staging)
        retained = args.native_out_dir / pdb.stem
        retained.mkdir(parents=True)
        # Keep the native publisher's tree intact, including relative artifact paths.
        shutil.copytree(native, retained / "native")
        if (work / "request.json").exists():
            shutil.copyfile(work / "request.json", retained / "request.json")
        if (work / "request").exists():
            shutil.copytree(work / "request", retained / "request")
        carriers = []
        for produced in written:
            name = f"{pdb.stem}__{args.engine}__{produced.name}"
            shutil.copyfile(produced, args.out_dir / name)
            carriers.append({"native_converted_name": produced.name, "candidate": name})
        (retained / "loop_conversion.json").write_text(json.dumps({
            "source": {"name": pdb.name, "sha256": sha256(pdb)}, "engine": args.engine,
            "requested_template": template, "carriers": carriers,
            "carrier_export": "required by loop; native observations retained unchanged",
        }, indent=2) + "\n")
    print(json.dumps({"engine": args.engine, "inputs": len(inputs), "designs": len(list(args.out_dir.glob('*.pdb')))}))


if __name__ == "__main__":
    main()
