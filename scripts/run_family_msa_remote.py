#!/usr/bin/env python3
"""Stdlib-only Family MSA runner executed inside msa_engines.sif.

Reads controller-prepared relative plan/inputs from --request-dir, runs the
selected native alignment binary (mafft, famsa, muscle, or twilight) without a
shell, and writes raw outputs plus engine-result.json into --output-dir.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

_TOKEN = re.compile(r"\s+|'(?:[^']|'')*'|[^\s(),:;]+|[(),:;]")


def _map_mafft_tree(tree: str, row_ids: list[str]) -> tuple[str, dict]:
    tokens = _TOKEN.findall(tree)
    expected = {f"{i}_{row_id}": row_id for i, row_id in enumerate(row_ids, 1)}
    used: list[str] = []
    unknown: list[str] = []
    expect_leaf = True
    for i, token in enumerate(tokens):
        if token.isspace():
            continue
        if token in ("(", ","):
            expect_leaf = True
        elif token in (")", ":", ";"):
            expect_leaf = False
        elif expect_leaf:
            label = token[1:-1].replace("''", "'") if token.startswith("'") else token
            if label in expected:
                replacement = expected[label]
                tokens[i] = "'" + replacement.replace("'", "''") + "'"
                used.append(replacement)
            else:
                unknown.append(label)
            expect_leaf = False
    return "".join(tokens), {
        "mapped": used,
        "unmapped": unknown,
        "missing": [r for r in row_ids if r not in used],
        "duplicate_mapped": sorted({r for r in used if used.count(r) > 1}),
    }


def _map_tree(tree: str, mapping: dict[str, str], expected: list[str]) -> tuple[str, dict]:
    tokens = _TOKEN.findall(tree)
    used: list[str] = []
    unknown: list[str] = []
    leaf = True
    for i, token in enumerate(tokens):
        if token.isspace():
            continue
        if token in ("(", ","):
            leaf = True
        elif token in (")", ":", ";"):
            leaf = False
        elif leaf:
            name = token[1:-1].replace("''", "'") if token.startswith("'") else token
            if name in mapping:
                target = mapping[name]
                tokens[i] = (
                    target
                    if re.fullmatch(r"[A-Za-z0-9.-]+", target)
                    else "'" + target.replace("'", "''") + "'"
                )
                used.append(target)
            else:
                unknown.append(name)
            leaf = False
    return "".join(tokens), {
        "mapped": used,
        "unmapped": unknown,
        "missing": [x for x in expected if x not in used],
        "duplicate_mapped": sorted({x for x in used if used.count(x) > 1}),
    }


def _copy_request_tree(request_dir: Path, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    for item in sorted(request_dir.iterdir()):
        dest = output_dir / item.name
        if item.is_dir():
            shutil.copytree(item, dest, dirs_exist_ok=True, symlinks=False)
        elif item.is_file():
            shutil.copy2(item, dest)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a pre-compiled Family MSA plan inside msa_engines.sif")
    parser.add_argument("--request-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)

    request_dir = args.request_dir.resolve()
    output_dir = args.output_dir.resolve()
    _copy_request_tree(request_dir, output_dir)

    plan_path = output_dir / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    engine = str(plan["engine"])
    cmd = [str(token) for token in plan["argv"]]
    stdout_to_alignment = bool(plan.get("stdout_to_alignment"))

    preparation = None
    tree_mapping = plan.get("tree_mapping")

    guide_plan = plan.get("twilight_mafft_guide")
    if isinstance(guide_plan, dict):
        prep_dir = output_dir / "guide-preparation"
        prep_dir.mkdir(parents=True, exist_ok=True)
        prep_input = prep_dir / "input.fasta"
        shutil.copy2(output_dir / "input.fasta", prep_input)
        prep_cmd = [str(token) for token in guide_plan["argv"]]
        prep_start = time.monotonic()
        with (prep_dir / "alignment.fasta").open("wb") as prep_out, (prep_dir / "engine.log").open("wb") as prep_err:
            prep_proc = subprocess.run(prep_cmd, stdout=prep_out, stderr=prep_err, cwd=prep_dir, check=False)
        preparation = {
            "attempt_dir": "guide-preparation",
            "returncode": prep_proc.returncode,
            "argv": prep_cmd,
            "wall_seconds": time.monotonic() - prep_start,
        }
        raw_tree_path = prep_dir / "input.fasta.tree"
        if not raw_tree_path.is_file():
            result = {
                "schema": "bms.family-msa.remote-engine-result.v1",
                "engine": engine,
                "argv": cmd,
                "returncode": prep_proc.returncode or 1,
                "wall_seconds": preparation["wall_seconds"],
                "preparation": preparation,
                "tree_mapping": tree_mapping,
                "error": "MAFFT guide tree unavailable",
            }
            (output_dir / "engine-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            (output_dir / "engine.log").write_text("MAFFT guide tree unavailable\n", encoding="utf-8")
            return int(result["returncode"])
        raw_tree = raw_tree_path.read_text(encoding="utf-8")
        ids = [str(item) for item in guide_plan["synthetic_ids"]]
        mapped, tree_mapping = _map_mafft_tree(raw_tree, ids)
        mapped, _ = _map_tree(mapped, {ident: ident for ident in ids}, ids)
        mapped = "".join(token for token in _TOKEN.findall(mapped) if not token.isspace()) + "\n"
        (output_dir / "guide.original.nwk").write_text(raw_tree, encoding="utf-8")
        (output_dir / "guide.submitted.nwk").write_text(mapped, encoding="utf-8")

    start = time.monotonic()
    if stdout_to_alignment:
        with (output_dir / "alignment.fasta").open("wb") as stdout_handle, (output_dir / "engine.log").open("wb") as stderr_handle:
            proc = subprocess.run(cmd, stdout=stdout_handle, stderr=stderr_handle, cwd=output_dir, check=False)
    else:
        with (output_dir / "engine.log").open("wb") as log_handle:
            proc = subprocess.run(cmd, stdout=log_handle, stderr=subprocess.STDOUT, cwd=output_dir, check=False)
    elapsed = time.monotonic() - start

    result = {
        "schema": "bms.family-msa.remote-engine-result.v1",
        "engine": engine,
        "argv": cmd,
        "returncode": proc.returncode,
        "wall_seconds": elapsed,
        "preparation": preparation,
        "tree_mapping": tree_mapping,
        "error": f"{engine} exited with status {proc.returncode}" if proc.returncode else None,
    }
    (output_dir / "engine-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return int(proc.returncode)


if __name__ == "__main__":
    sys.exit(main())
