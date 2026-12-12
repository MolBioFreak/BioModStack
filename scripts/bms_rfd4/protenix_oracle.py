"""Native Protenix V2 (colabfold-cuda) refolding oracle for RFD4-Proteina.

Subclasses ``rfproteina.metrics.oracles.af3_oracle.AF3Oracle`` without modifying
the upstream ``rfd4_proteina.sif`` image. Reuses upstream chain disambiguation,
covalent-modifier user-CCD synthesis, template selection (``template_query``),
per-chain MSA forwarding, output coordinate/B-factor transfer, inter-residue
bond validation, input-frame alignment, ``extract_confidence_metrics``, and
canonical on-disk caching so every native RFD4 refolding metric (scRMSD,
binder RMSD, motif RMSD, ligand RMSD, apo/holo RMSD) and every pass criterion
works natively.
"""
from __future__ import annotations

import atexit
import json
import os
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import biotite.structure as struc
import numpy as np
from atomworks.io.utils.annotator import ensure_annotations
from biotite.structure import AtomArray

from rfproteina.metrics.oracles.af3_oracle import (
    AF3Oracle,
    _AF3JobState,
    _is_backbone_link,
    _prewarm_daemon,
    _rename_covalent_modifiers_for_af3,
    _resolve_daemon_rank,
    _resolve_gpu_device,
    _resolve_local_rank,
    _send_to_daemon,
    _shutdown_daemon,
)
from rfproteina.metrics.oracles.oracle_metric import OracleJobInput
from rfproteina.utils.ddp import RankedLogger
from rfproteina.utils.mask_spec import resolve_mask

logger = RankedLogger(__name__, rank_zero_only=True)

_PROTENIX_DAEMON_SCRIPT = Path(__file__).resolve().parent / "protenix_daemon.py"
_MAX_SEED = 2**32 - 1


def _wait_for_socket(sock: Path, proc: subprocess.Popen, timeout_s: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if sock.exists():
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.1)
    return sock.exists()

_AA_3_TO_1: dict[str, str] = {
    "ALA": "A", "ARG": "R", "ASN": "N", "ASP": "D", "CYS": "C",
    "GLN": "Q", "GLU": "E", "GLY": "G", "HIS": "H", "ILE": "I",
    "LEU": "L", "LYS": "K", "MET": "M", "PHE": "F", "PRO": "P",
    "SER": "S", "THR": "T", "TRP": "W", "TYR": "Y", "VAL": "V",
    "UNK": "X",
}
_MODIFIED_AA_PARENT_1: dict[str, str] = {
    "MSE": "M", "SEP": "S", "TPO": "T", "PTR": "Y", "CSO": "C",
    "CSD": "C", "CSS": "C", "CME": "C", "OCS": "C", "HYP": "P",
    "MLY": "K", "M3L": "K", "ALY": "K", "LLP": "K", "KCX": "K",
    "PCA": "E", "CGU": "E", "SEC": "C", "PYL": "K", "DAL": "A",
    "DAR": "R", "DSG": "N", "DAS": "D", "DCY": "C", "DGN": "Q",
    "DGL": "E", "DHI": "H", "DIL": "I", "DLE": "L", "DLY": "K",
    "MED": "M", "DPN": "F", "DPR": "P", "DSN": "S", "DTH": "T",
    "DTR": "W", "DTY": "Y", "DVA": "V", "NLE": "L", "AIB": "A",
    "ORN": "K", "ABA": "A", "SAR": "G",
}
_DNA_3_TO_1: dict[str, str] = {"DA": "A", "DC": "C", "DG": "G", "DT": "T"}
_RNA_3_TO_1: dict[str, str] = {"A": "A", "C": "C", "G": "G", "U": "U"}


def release_protenix_daemon(timeout_s: float = 5.0) -> bool:
    """Ask this rank's Protenix V2 CUDA daemon to stop its warm worker, freeing GPU VRAM."""
    template = os.environ.get("PROTENIX_LAUNCHER_SOCKET_TEMPLATE")
    if not template:
        return False
    sock_path = template.format(rank=_resolve_daemon_rank(_resolve_local_rank()))
    try:
        resp = _send_to_daemon(sock_path, {"cmd": "release"}, timeout_s=timeout_s, connect_retry_s=0.0)
        return bool(resp.get("released", False))
    except Exception as exc:
        logger.debug(f"Protenix daemon release at {sock_path} skipped: {exc}")
        return False


def _ordered_chain_ids(atom_array: AtomArray) -> list[str]:
    _, first_occ = np.unique(atom_array.chain_id, return_index=True)
    return [str(cid) for cid in atom_array.chain_id[np.sort(first_occ)]]


def _infer_chain_kind(chain_atoms: AtomArray) -> str:
    """Classify one disambiguated chain as protein, dna, rna, or ligand."""
    ensure_annotations(chain_atoms, "is_polymer", "is_protein", "is_dna", "is_rna")
    if not np.any(chain_atoms.is_polymer):
        return "ligand"
    if np.any(chain_atoms.is_protein):
        return "protein"
    if np.any(chain_atoms.is_dna):
        return "dna"
    if np.any(chain_atoms.is_rna):
        return "rna"
    return "ligand"


def _extract_bonded_atom_pairs(atom_array: AtomArray) -> list[list[list[Any]]]:
    """Build AF3-dialect ``bondedAtomPairs`` from explicit inter-chain / non-backbone bonds."""
    if atom_array.bonds is None:
        return []
    ensure_annotations(atom_array, "is_polymer")

    n_atoms = atom_array.array_length()
    atom_chain = np.asarray(atom_array.chain_id, dtype=object)
    atom_name = np.asarray(atom_array.atom_name, dtype=object)
    atom_is_poly = np.asarray(atom_array.is_polymer, dtype=bool)

    # Map each atom to its 1-based residue index within its chain (AF3 JSON convention).
    atom_chain_res_idx = np.zeros(n_atoms, dtype=int)
    for chain_id in _ordered_chain_ids(atom_array):
        global_idx = np.where(atom_array.chain_id == chain_id)[0]
        chain_sub = atom_array[global_idx]
        res_starts = struc.get_residue_starts(chain_sub, add_exclusive_stop=True)
        for res_ordinal in range(len(res_starts) - 1):
            r0, r1 = int(res_starts[res_ordinal]), int(res_starts[res_ordinal + 1])
            atom_chain_res_idx[global_idx[r0:r1]] = res_ordinal + 1

    seen: set[tuple[tuple[str, int, str], tuple[str, int, str]]] = set()
    pairs: list[list[list[Any]]] = []
    for raw_i, raw_j in atom_array.bonds.as_array()[:, :2]:
        i, j = int(raw_i), int(raw_j)
        c_i, c_j = str(atom_chain[i]), str(atom_chain[j])
        r_i, r_j = int(atom_chain_res_idx[i]), int(atom_chain_res_idx[j])
        a_i, a_j = str(atom_name[i]), str(atom_name[j])

        # Skip intra-residue bonds (handled by CCD / userCCD).
        if c_i == c_j and r_i == r_j:
            continue

        poly_i, poly_j = bool(atom_is_poly[i]), bool(atom_is_poly[j])
        # Skip standard sequential polymer backbone links (implicit in AF3).
        if c_i == c_j and poly_i and poly_j and abs(r_i - r_j) == 1 and _is_backbone_link(a_i, a_j):
            continue

        ep_i = (c_i, r_i, a_i)
        ep_j = (c_j, r_j, a_j)
        key = (ep_i, ep_j) if ep_i <= ep_j else (ep_j, ep_i)
        if key in seen:
            continue
        seen.add(key)
        pairs.append([[key[0][0], key[0][1], key[0][2]], [key[1][0], key[1][1], key[1][2]]])

    pairs.sort()
    return pairs


def build_af3_job_from_atom_array(
    atom_array: AtomArray,
    *,
    job_name: str,
    seed: int,
    template_dict: dict[str, dict[str, Any]] | None = None,
    unpaired_msa: dict[str, str] | None = None,
    paired_msa: dict[str, str] | None = None,
    user_ccd: str | None = None,
) -> dict[str, Any]:
    """Convert a prepared, chain-disambiguated RFD4 AtomArray into an AF3-dialect job JSON.

    Matches ``rfproteina.af3.af3_runtime.build_fold_input_from_cif`` semantics:
    - Single-sequence ``unpairedMsa`` (``>query\\n<SEQ>\\n``) and empty ``pairedMsa``
      for protein chains unless an explicit per-chain A3M is passed.
    - Inline structural ``templates`` (``mmcif``, ``queryIndices``, ``templateIndices``)
      for protein chains selected by ``template_query`` (e.g. ``oracle_ppi``, ``oracle_dna``).
    - Preserves DNA, RNA, ligands, ions, modified polymer residues, ``userCCD``,
      and explicit inter-chain / non-backbone ``bondedAtomPairs``.
    """
    ensure_annotations(atom_array, "is_polymer", "is_protein", "is_dna", "is_rna")

    # af3-featurise always emits all polymer chains (protein/dna/rna) first in
    # sequences[] order followed by all ligand chains in sequences[] order, and
    # labels output chains sequentially A, B, C, ... Emitting polymers before
    # ligands keeps job["sequences"] 1:1 aligned with cf-af3's output order.
    polymer_sequences: list[dict[str, Any]] = []
    ligand_sequences: list[dict[str, Any]] = []
    for chain_id in _ordered_chain_ids(atom_array):
        chain_atoms = atom_array[atom_array.chain_id == chain_id]
        res_starts = struc.get_residue_starts(chain_atoms, add_exclusive_stop=True)
        res_names = [str(chain_atoms.res_name[int(s)]) for s in res_starts[:-1]]
        kind = _infer_chain_kind(chain_atoms)

        if kind == "protein":
            letters: list[str] = []
            modifications: list[dict[str, Any]] = []
            for pos_1based, res_name in enumerate(res_names, start=1):
                if res_name in _AA_3_TO_1:
                    letters.append(_AA_3_TO_1[res_name])
                else:
                    letters.append(_MODIFIED_AA_PARENT_1.get(res_name, "X"))
                    modifications.append({"ptmType": res_name, "ptmPosition": pos_1based})
            seq = "".join(letters)

            templates: list[dict[str, Any]] = []
            if template_dict and chain_id in template_dict:
                t = template_dict[chain_id]
                q_idx = t.get("query_indices")
                t_idx = t.get("template_indices")
                if q_idx is None:
                    q_idx = list(range(len(seq)))
                    t_idx = list(range(len(seq)))
                templates.append(
                    {
                        "mmcif": t["mmcif"],
                        "queryIndices": [int(v) for v in q_idx],
                        "templateIndices": [int(v) for v in t_idx],
                    }
                )

            chain_unpaired = (
                unpaired_msa[chain_id]
                if (unpaired_msa and chain_id in unpaired_msa)
                else f">query\n{seq}\n"
            )
            chain_paired = (
                paired_msa[chain_id]
                if (paired_msa and chain_id in paired_msa)
                else ""
            )
            protein_entry: dict[str, Any] = {
                "id": chain_id,
                "sequence": seq,
                "unpairedMsa": chain_unpaired,
                "pairedMsa": chain_paired,
                "templates": templates,
            }
            if modifications:
                protein_entry["modifications"] = modifications
            polymer_sequences.append({"protein": protein_entry})

        elif kind == "dna":
            letters = []
            modifications = []
            for pos_1based, res_name in enumerate(res_names, start=1):
                if res_name in _DNA_3_TO_1:
                    letters.append(_DNA_3_TO_1[res_name])
                else:
                    letters.append("N")
                    modifications.append({"modificationType": res_name, "basePosition": pos_1based})
            dna_entry: dict[str, Any] = {"id": chain_id, "sequence": "".join(letters)}
            if modifications:
                dna_entry["modifications"] = modifications
            polymer_sequences.append({"dna": dna_entry})

        elif kind == "rna":
            letters = []
            modifications = []
            for pos_1based, res_name in enumerate(res_names, start=1):
                if res_name in _RNA_3_TO_1:
                    letters.append(_RNA_3_TO_1[res_name])
                else:
                    letters.append("N")
                    modifications.append({"modificationType": res_name, "basePosition": pos_1based})
            rna_entry: dict[str, Any] = {
                "id": chain_id,
                "sequence": "".join(letters),
                "unpairedMsa": (
                    unpaired_msa[chain_id]
                    if (unpaired_msa and chain_id in unpaired_msa)
                    else ""
                ),
            }
            if modifications:
                rna_entry["modifications"] = modifications
            polymer_sequences.append({"rna": rna_entry})

        else:
            ligand_sequences.append({"ligand": {"id": chain_id, "ccdCodes": res_names}})

    sequences = polymer_sequences + ligand_sequences

    job: dict[str, Any] = {
        "name": job_name,
        "dialect": "alphafold3",
        "version": 1,
        "modelSeeds": [int(seed)],
        "sequences": sequences,
    }
    bonded_pairs = _extract_bonded_atom_pairs(atom_array)
    if bonded_pairs:
        job["bondedAtomPairs"] = bonded_pairs
    if user_ccd:
        job["userCCD"] = user_ccd
    return job


class ProtenixOracle(AF3Oracle):
    """Protenix V2 (colabfold-cuda) structure prediction oracle for RFD4-Proteina."""

    def __init__(
        self,
        oracle_name: str = "protenix",
        template_query: str | None = None,
        seed: int | None = None,
        preserve_res_id: bool = True,
        num_recycles: int = 5,
        num_diffusion_samples: int = 1,
        num_steps: int = 200,
        update: str = "exponential",
        schedule: str = "geometric",
        no_fp8: bool = False,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            oracle_name=oracle_name,
            template_query=template_query,
            seed=seed,
            preserve_res_id=preserve_res_id,
            **kwargs,
        )
        self.num_recycles = int(num_recycles)
        self.num_diffusion_samples = int(num_diffusion_samples)
        self.num_steps = int(num_steps)
        self.update = str(update)
        self.schedule = str(schedule)
        self.no_fp8 = bool(no_fp8)
        self._expected_chain_layout: dict[tuple[str, str], tuple[list[str], list[str]]] = {}

    def setup(self) -> None:
        """Prewarm this rank's host Protenix V2 CUDA daemon (or spawn one on direct host)."""
        # Skip AF3Oracle.setup() so we never touch AF3_LAUNCHER_SOCKET_TEMPLATE.
        super(AF3Oracle, self).setup()

        if template := os.environ.get("PROTENIX_LAUNCHER_SOCKET_TEMPLATE"):
            _prewarm_daemon(template.format(rank=_resolve_daemon_rank(_resolve_local_rank())))
            return

        local_rank = _resolve_local_rank()
        rank = _resolve_daemon_rank(local_rank)
        sock_dir = Path(tempfile.mkdtemp(prefix="protenix_daemon_"))
        sock = sock_dir / f"protenix_daemon_rank{rank}.sock"
        log = sock_dir / f"protenix_daemon_rank{rank}.log"
        with open(log, "wb") as log_fh:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(_PROTENIX_DAEMON_SCRIPT),
                    "serve",
                    "--skip-if-no-env",
                    "--socket-path",
                    str(sock),
                    "--gpu-device",
                    str(_resolve_gpu_device(local_rank)),
                ],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )

        if _wait_for_socket(sock, proc):
            os.environ["PROTENIX_LAUNCHER_SOCKET_TEMPLATE"] = f"{sock_dir}/protenix_daemon_rank{{rank}}.sock"
            atexit.register(_shutdown_daemon, proc, sock_dir)
            logger.info(f"Started Protenix V2 CUDA daemon at {sock} (log: {log})")
        else:
            log_tail = log.read_text(errors="replace")[-500:] if log.exists() else ""
            _shutdown_daemon(proc, sock_dir)
            logger.warning(f"Protenix V2 daemon did not start; falling back to direct fold. Log:\n{log_tail}")

    def _dispatch_fold(self, manifest_path: Path, daemon_rank: int, n_designs: int) -> None:
        """Route batch manifest to the warm Protenix V2 CUDA daemon (or direct fallback)."""
        sock_template = os.environ.get("PROTENIX_LAUNCHER_SOCKET_TEMPLATE")
        if sock_template:
            daemon_sock = sock_template.format(rank=daemon_rank)
            timeout_s = max(3600.0, n_designs * 120.0)
            logger.info(
                f"Protenix V2 fold_batch: routing {n_designs} designs via daemon at {daemon_sock} "
                f"(timeout={timeout_s / 3600:.1f}h)"
            )
            response = _send_to_daemon(
                daemon_sock,
                {
                    "cmd": "fold",
                    "manifest": str(manifest_path),
                    "save_full_outputs": False,
                },
                timeout_s=timeout_s,
            )
            if response.get("status") != "ok":
                raise RuntimeError(f"Protenix daemon error: {response.get('message')}")
            return

        gpu_device = _resolve_gpu_device(_resolve_local_rank())
        logger.info(
            f"Protenix V2 fold_batch: routing {n_designs} designs via direct call (gpu_device={gpu_device})"
        )
        cmd = [
            sys.executable,
            str(_PROTENIX_DAEMON_SCRIPT),
            "fold",
            "--manifest",
            str(manifest_path),
            "--gpu-device",
            str(gpu_device),
        ]
        rc = subprocess.run(cmd).returncode
        if rc != 0:
            raise RuntimeError(f"Protenix fold subprocess failed with rc={rc}")

    def _build_manifest(
        self, pending: list[OracleJobInput], af3_outputs_root: Path
    ) -> tuple[list[dict[str, Any]], list[_AF3JobState]]:
        """Translate pending RFD4 jobs into Protenix V2 AF3-dialect manifest entries."""
        manifest_entries: list[dict[str, Any]] = []
        job_states: list[_AF3JobState] = []

        for idx, job in enumerate(pending):
            input_atom_array = job.atom_array
            if np.any(input_atom_array.res_name == "UNL"):
                raise ValueError(
                    f"Input structure for {job.example_id!r} contains residues named 'UNL'. "
                    "Rename UNL residues to a different code (e.g. 'L;G') before evaluating with ProtenixOracle."
                )
            example_id = job.example_id
            job_name = self.manifest_job_name(job)
            template_mask = (
                resolve_mask(input_atom_array.copy(), self.template_query)
                if self.template_query
                else np.zeros(len(input_atom_array), dtype=bool)
            )

            disambiguated_atom_array, af3_chain_id_to_original_iid = self._disambiguate_chain_ids(input_atom_array)
            disambiguated_atom_array = _rename_covalent_modifiers_for_af3(disambiguated_atom_array)

            valid_mask = np.all(np.isfinite(disambiguated_atom_array.coord), axis=-1)
            disambiguated_valid = disambiguated_atom_array[valid_mask]
            template_mask = template_mask[valid_mask]

            disambiguated_valid.set_annotation("occupancy", np.ones(disambiguated_valid.array_length()))
            disambiguated_valid.set_annotation("b_factor", np.zeros(disambiguated_valid.array_length()))

            if not self.preserve_res_id:
                disambiguated_valid = self._renumber_res_ids_per_chain(disambiguated_valid)

            template_dict = self._build_af3_template_dict(disambiguated_valid, template_mask)
            user_ccd = self._build_user_ccd_string(disambiguated_valid)
            unpaired_msa = self._build_unpaired_msa_dict(job, disambiguated_atom_array)
            effective_seed = int(self.seed) if self.seed is not None else random.randint(1, _MAX_SEED)

            af3_job = build_af3_job_from_atom_array(
                disambiguated_valid,
                job_name=job_name,
                seed=effective_seed,
                template_dict=template_dict,
                unpaired_msa=unpaired_msa,
                user_ccd=user_ccd,
            )

            input_chain_order = _ordered_chain_ids(disambiguated_valid)
            cf_chain_order = [
                str(next(iter(seq_entry.values()))["id"])
                for seq_entry in af3_job["sequences"]
            ]
            output_dir = af3_outputs_root / f"{idx:04d}_{job_name}"
            self._expected_chain_layout[(str(output_dir), job_name)] = (
                cf_chain_order,
                input_chain_order,
            )
            manifest_entries.append(
                {
                    "name": job_name,
                    "output_dir": str(output_dir),
                    "af3_job": af3_job,
                    "chain_ids": cf_chain_order,
                    "recycles": self.num_recycles,
                    "samples": self.num_diffusion_samples,
                    "steps": self.num_steps,
                    "seeds": [effective_seed],
                    "update": self.update,
                    "schedule": self.schedule,
                    "no_fp8": self.no_fp8,
                }
            )
            job_states.append(
                _AF3JobState(
                    input_atom_array=input_atom_array,
                    example_id=example_id,
                    save_id=job.save_id,
                    out_dir=job.out_dir,
                    disambiguated_atom_array=disambiguated_atom_array,
                    af3_chain_id_to_original_iid=af3_chain_id_to_original_iid,
                    af3_output_dir=output_dir,
                    job_name=job_name,
                    chain_of_interest=job.chain_of_interest,
                )
            )

        self.assert_unique_output_dirs(manifest_entries)
        return manifest_entries, job_states

    def _parse_af3_predicted_structure(
        self, af3_output_dir: Path, job_name: str
    ) -> AtomArray | None:
        """Parse cf-af3 output CIF and restore input chain IDs and chain block order.

        ``cf-af3`` always labels output CIF chains sequentially (``A``, ``B``, ``C``, ...)
        in ``af3-featurise`` order (polymers first, ligands second), regardless of the
        ``id`` values requested in the AF3 job JSON (e.g. ``["B", "A"]`` when a designed
        binder precedes a conditioned target, or ``["H", "L", "T"]`` for antibodies).
        """
        predicted = super()._parse_af3_predicted_structure(af3_output_dir, job_name)
        layout = self._expected_chain_layout.pop((str(af3_output_dir), job_name), None)
        if predicted is None or layout is None:
            return predicted

        cf_chain_order, input_chain_order = layout
        raw_chains = list(dict.fromkeys(str(c) for c in predicted.chain_id.tolist()))
        if len(raw_chains) != len(cf_chain_order):
            raise ValueError(
                f"Protenix CIF chain count mismatch for {job_name!r}: "
                f"expected {len(cf_chain_order)} ({cf_chain_order}), "
                f"got {len(raw_chains)} ({raw_chains})"
            )

        if raw_chains != cf_chain_order:
            cf_to_expected = dict(zip(raw_chains, cf_chain_order))
            max_len = max(1, *(len(cid) for cid in cf_chain_order))
            remapped = np.array(
                [cf_to_expected[str(c)] for c in predicted.chain_id.tolist()],
                dtype=f"U{max_len}",
            )
            predicted.set_annotation("chain_id", remapped)

        if input_chain_order != cf_chain_order:
            perm = np.concatenate(
                [np.flatnonzero(predicted.chain_id == cid) for cid in input_chain_order]
            )
            predicted = predicted[perm]

        return predicted
