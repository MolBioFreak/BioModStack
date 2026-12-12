#!/usr/bin/env python3
"""Run offline BioEmu2 conformational mapping sampling inside bioemu2.sif.

Zero network access (HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1, AF_INET/AF_INET6 guard,
ColabFold disabled). Loads sealed weights read-only via one-copy logical reference.
Emits raw upstream topology.cif, samples.xtc, physicality.json, system.yaml, unpacked
canonical per-candidate mmCIF files, optional raw pairwise CA-RMSD distance matrix
(zero bespoke statistics or MDS), and observed runtime attestation.
"""

from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import gc
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import socket
import sys
import tempfile
from typing import Any, Iterator, Mapping, Sequence

# Allow running both from <repo>/scripts/ and from staged preflight bms-wrapper/.
def _bootstrap_repo_imports() -> None:
    import types

    here = Path(__file__).resolve()
    candidates = [here.parent, here.parents[1] / "platform" / "api"]
    env_code_root = os.environ.get("BMS_CODE_ROOT")
    if env_code_root:
        candidates.insert(0, Path(env_code_root) / "platform" / "api")
    for cand in candidates:
        cm_dir = cand / "services" / "conformational_mapping"
        if (cm_dir / "bioemu2.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            # Avoid pulling FastAPI/aiohttp from platform/api/services/__init__.py inside containers.
            if "services" not in sys.modules:
                svc_pkg = types.ModuleType("services")
                svc_pkg.__path__ = [str(cand / "services")]
                sys.modules["services"] = svc_pkg
            if "services.conformational_mapping" not in sys.modules:
                cm_pkg = types.ModuleType("services.conformational_mapping")
                cm_pkg.__path__ = [str(cm_dir)]
                sys.modules["services.conformational_mapping"] = cm_pkg
            return


_bootstrap_repo_imports()

from services.conformational_mapping.bioemu2 import (  # noqa: E402
    BioEmu2MappingError,
    _atomic_json,
    _resolve_weight_member,
    bioemu2_candidate_id,
    canonical_json_bytes,
    canonical_sha256,
    compute_pairwise_ca_rmsd_matrix,
    kabsch_rmsd_angstrom,
    measure_pinned_file,
    validate_rollout_rmsd_payload,
)
from services.conformational_mapping.bioemu2_contract import (  # noqa: E402
    BIOEMU2_BACKEND,
    BIOEMU2_HF_REPO,
    BIOEMU2_HF_REVISION,
    BIOEMU2_MODEL_ID,
    BIOEMU2_PAIRWISE_RMSD_FILENAME,
    BIOEMU2_ROLLOUT_RMSD_FILENAME,
    BIOEMU2_UNCHECKED_PHYSICALITY_MODE,
    BIOEMU2_UPSTREAM_COMMIT,
    BIOEMU2_UPSTREAM_REPO,
    BIOEMU2_UPSTREAM_TAG,
    bioemu2_target_storage_slug,
    build_bioemu2_trajectory_frame_boundary,
    is_bioemu2_propagation_settings,
    normalize_cm_bioemu2_settings,
)

DEFAULT_PROVENANCE_PATH = Path("/opt/bioemu2/BUILD_PROVENANCE.json")
_SAMPLER_PRESET_MAP = {
    "default": "edm",
    "physicality": "edm_gd",
}


@contextlib.contextmanager
def _block_inet_sockets() -> Iterator[list[str]]:
    """Block all outbound AF_INET/AF_INET6 connections during offline BioEmu2 execution."""
    blocked: list[str] = []
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex

    def _guarded_connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            blocked.append(f"connect:{address!r}")
            raise RuntimeError(f"Outbound network blocked during offline BioEmu2 CM run: {address!r}")
        return orig_connect(self, address)

    def _guarded_connect_ex(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            blocked.append(f"connect_ex:{address!r}")
            raise RuntimeError(f"Outbound network blocked during offline BioEmu2 CM run: {address!r}")
        return orig_connect_ex(self, address)

    socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
    try:
        yield blocked
    finally:
        socket.socket.connect = orig_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = orig_connect_ex  # type: ignore[method-assign]


_BIOTITE_CCD_SINGLETON: Any = None


def _get_biotite_ccd() -> Any:
    global _BIOTITE_CCD_SINGLETON
    if _BIOTITE_CCD_SINGLETON is None:
        import biotite.structure.info as info

        _BIOTITE_CCD_SINGLETON = info.get_ccd()
    return _BIOTITE_CCD_SINGLETON


def _export_ccd_cif_from_biotite(ccd_code: str, out_path: Path) -> Path:
    """Materialize a CCD mmCIF entry from biotite's bundled offline CCD dictionary."""
    import biotite.structure.io.pdbx as pdbx
    import numpy as np

    code = ccd_code.strip().upper()
    ccd = _get_biotite_ccd()
    cc = ccd["chem_comp"]
    mask_cc = cc["id"].as_array() == code
    if not np.any(mask_cc):
        raise KeyError(f"CCD component {code!r} not found in offline biotite CCD")
    cif = pdbx.CIFFile()
    block = pdbx.CIFBlock()
    block["chem_comp"] = pdbx.CIFCategory({k: cc[k].as_array()[mask_cc] for k in cc})
    cca = ccd["chem_comp_atom"]
    mask_a = cca["comp_id"].as_array() == code
    if np.any(mask_a):
        block["chem_comp_atom"] = pdbx.CIFCategory({k: cca[k].as_array()[mask_a] for k in cca})
    ccb = ccd["chem_comp_bond"]
    mask_b = ccb["comp_id"].as_array() == code
    if np.any(mask_b):
        block["chem_comp_bond"] = pdbx.CIFCategory({k: ccb[k].as_array()[mask_b] for k in ccb})
    cif[code] = block
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{code}.", suffix=".cif", dir=out_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        cif.write(str(tmp_path))
        os.replace(tmp_path, out_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return out_path


class _OfflineBiotiteRDKitCCD:
    """Lazy offline dict[ccd_code -> rdkit.Chem.Mol] backed by biotite's bundled CCD."""

    def __init__(self) -> None:
        self._cache: dict[str, Any] = {}

    def get(self, ccd_code: str, default: Any = None) -> Any:
        code = str(ccd_code).strip().upper()
        if code in self._cache:
            return self._cache[code]
        mol = self._build_mol(code)
        self._cache[code] = mol
        return default if mol is None else mol

    def _build_mol(self, code: str) -> Any:
        import numpy as np
        from rdkit import Chem

        ccd = _get_biotite_ccd()
        cca = ccd["chem_comp_atom"]
        mask_a = cca["comp_id"].as_array() == code
        if not np.any(mask_a):
            return None
        atom_ids = [str(v) for v in cca["atom_id"].as_array()[mask_a].tolist()]
        symbols = [str(v) for v in cca["type_symbol"].as_array()[mask_a].tolist()]
        charges = [str(v) for v in cca["charge"].as_array()[mask_a].tolist()]
        xs = cca["pdbx_model_Cartn_x_ideal"].as_array()[mask_a].tolist()
        ys = cca["pdbx_model_Cartn_y_ideal"].as_array()[mask_a].tolist()
        zs = cca["pdbx_model_Cartn_z_ideal"].as_array()[mask_a].tolist()
        if any(str(v) in {"?", ".", ""} for v in (*xs, *ys, *zs)):
            xs = cca["model_Cartn_x"].as_array()[mask_a].tolist()
            ys = cca["model_Cartn_y"].as_array()[mask_a].tolist()
            zs = cca["model_Cartn_z"].as_array()[mask_a].tolist()

        rw = Chem.RWMol()
        name_to_idx: dict[str, int] = {}
        coords_ok = True
        coords: list[tuple[float, float, float]] = []
        for aid, sym, chg, x, y, z in zip(atom_ids, symbols, charges, xs, ys, zs):
            if sym.upper() == "H" or sym.upper() == "D":
                continue
            elem = sym[0].upper() + sym[1:].lower() if sym else "C"
            atom = Chem.Atom(elem)
            atom.SetProp("name", aid)
            if chg not in {"?", ".", ""}:
                try:
                    atom.SetFormalCharge(int(round(float(chg))))
                except ValueError:
                    pass
            idx = rw.AddAtom(atom)
            name_to_idx[aid] = idx
            try:
                coords.append((float(x), float(y), float(z)))
            except (TypeError, ValueError):
                coords_ok = False

        bond_map = {
            "SING": Chem.BondType.SINGLE,
            "DOUB": Chem.BondType.DOUBLE,
            "TRIP": Chem.BondType.TRIPLE,
            "AROM": Chem.BondType.AROMATIC,
        }
        ccb = ccd["chem_comp_bond"]
        mask_b = ccb["comp_id"].as_array() == code
        if np.any(mask_b):
            a1s = ccb["atom_id_1"].as_array()[mask_b].tolist()
            a2s = ccb["atom_id_2"].as_array()[mask_b].tolist()
            orders = ccb["value_order"].as_array()[mask_b].tolist()
            aroms = ccb["pdbx_aromatic_flag"].as_array()[mask_b].tolist()
            for a1, a2, order, arom in zip(a1s, a2s, orders, aroms):
                i1 = name_to_idx.get(str(a1))
                i2 = name_to_idx.get(str(a2))
                if i1 is None or i2 is None or i1 == i2:
                    continue
                btype = Chem.BondType.AROMATIC if str(arom).upper() == "Y" else bond_map.get(str(order).upper(), Chem.BondType.SINGLE)
                rw.AddBond(i1, i2, btype)

        mol = rw.GetMol()
        if coords_ok and len(coords) == mol.GetNumAtoms() and mol.GetNumAtoms() > 0:
            conf = Chem.Conformer(mol.GetNumAtoms())
            for idx, (x, y, z) in enumerate(coords):
                conf.SetAtomPosition(idx, (x, y, z))
            mol.AddConformer(conf, assignId=True)
        try:
            Chem.SanitizeMol(mol)
        except Exception:
            mol.UpdatePropertyCache(strict=False)
        try:
            if mol.GetNumConformers() > 0:
                Chem.AssignStereochemistryFrom3D(mol)
            Chem.AssignStereochemistry(mol, force=True, cleanIt=True)
        except Exception:
            pass
        return mol


@contextlib.contextmanager
def _disable_bioemu2_network_entrypoints() -> Iterator[None]:
    """Block ColabFold/HF/RCSB network entrypoints and serve CCDs offline from biotite."""
    import bioemu2
    import bioemu2.checkpoints as _be_ckpts
    import bioemu2.data_interface.system as _be_sys
    import bioemu2.denoising.steering.feats as _be_sfeats
    import bioemu2.msa.alignment as _be_align
    import bioemu2.msa.colabfold as _be_cf
    import bioemu2.structure.templates as _be_tpl

    def _forbidden_colabfold(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("ColabFold MSA network fetch is forbidden in BioModStack BioEmu2 worker")

    def _forbidden_hf(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("HuggingFace Hub download is forbidden in BioModStack BioEmu2 worker")

    def _forbidden_rcsb(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("RCSB network fetch is forbidden in BioModStack BioEmu2 worker")

    def _offline_get_ccd_path(ccd_code: str) -> Path:
        code = str(ccd_code).strip().upper()
        cache_root = Path(
            os.environ.get("BIOEMU2_CCD_CACHE", Path.home() / ".cache" / "bioemu2" / "ccd")
        ).expanduser()
        path = cache_root / f"{code}.cif"
        if path.exists():
            return path
        try:
            return _export_ccd_cif_from_biotite(code, path)
        except KeyError as exc:
            raise _be_tpl.CCDTemplateError(f"CCD component {code!r} was not found in offline biotite CCD") from exc

    offline_rdkit_ccd = _OfflineBiotiteRDKitCCD()

    def _offline_load_steering_ccd() -> Any:
        return offline_rdkit_ccd

    saved = (
        bioemu2.get_msa,
        _be_align.get_msa,
        _be_cf.run_colabfold_msa,
        _be_cf.cached_colabfold_msa,
        _be_ckpts.get_checkpoint_files,
        _be_sys.System.__dict__.get("from_pdb_id"),
        _be_tpl._get_ccd_path,
        _be_sfeats._load_ccd,
    )
    bioemu2.get_msa = _forbidden_colabfold  # type: ignore[assignment]
    _be_align.get_msa = _forbidden_colabfold  # type: ignore[assignment]
    _be_cf.run_colabfold_msa = _forbidden_colabfold  # type: ignore[assignment]
    _be_cf.cached_colabfold_msa = _forbidden_colabfold  # type: ignore[assignment]
    _be_ckpts.get_checkpoint_files = _forbidden_hf  # type: ignore[assignment]
    _be_sys.System.from_pdb_id = classmethod(_forbidden_rcsb)  # type: ignore[method-assign]
    _be_tpl._get_ccd_path = _offline_get_ccd_path  # type: ignore[assignment]
    _be_sfeats._load_ccd = _offline_load_steering_ccd  # type: ignore[assignment]
    _be_tpl._load_ccd_cifwrapper.cache_clear()
    try:
        yield
    finally:
        (
            bioemu2.get_msa,
            _be_align.get_msa,
            _be_cf.run_colabfold_msa,
            _be_cf.cached_colabfold_msa,
            _be_ckpts.get_checkpoint_files,
            orig_from_pdb_id,
            _be_tpl._get_ccd_path,
            _be_sfeats._load_ccd,
        ) = saved
        if orig_from_pdb_id is not None:
            _be_sys.System.from_pdb_id = orig_from_pdb_id  # type: ignore[method-assign]
        _be_tpl._load_ccd_cifwrapper.cache_clear()


def _ensure_offline_env() -> tuple[bool, bool]:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    hf_offline = str(os.environ.get("HF_HUB_OFFLINE", "")).strip() == "1"
    tf_offline = str(os.environ.get("TRANSFORMERS_OFFLINE", "")).strip() == "1"
    if not (hf_offline and tf_offline):
        raise BioEmu2MappingError(
            "HF_HUB_OFFLINE=1 and TRANSFORMERS_OFFLINE=1 are required for offline BioEmu2 execution"
        )
    return hf_offline, tf_offline


def _configure_writable_caches(base_dir: Path) -> None:
    cache_root = base_dir / ".bioemu2_cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    for key, sub in (
        ("XDG_CACHE_HOME", "xdg"),
        ("TRITON_CACHE_DIR", "triton"),
        ("BIOEMU2_EMBEDS_CACHE", "embeds"),
        ("BIOEMU2_CCD_CACHE", "ccd"),
        ("BIOEMU2_TEMPLATE_CACHE", "templates"),
        ("MPLCONFIGDIR", "matplotlib"),
    ):
        if not os.environ.get(key):
            d = cache_root / sub
            d.mkdir(parents=True, exist_ok=True)
            os.environ[key] = str(d)


def _remap_cif_block_identities(
    block: Any,
    chain_output_map: Mapping[str, Mapping[str, str]],
) -> None:
    """Consistently remap atom_site AND struct_asym/entity/entity_poly/pdbx_entity_nonpoly/struct_conn."""
    import biotite.structure.io.pdbx as pdbx
    import numpy as np

    if not chain_output_map:
        return
    atom_site = block["atom_site"]
    raw_label_asym = [str(v) for v in atom_site["label_asym_id"].as_array().tolist()]
    raw_entity = [str(v) for v in atom_site["label_entity_id"].as_array().tolist()]
    new_entity = list(raw_entity)
    new_label_asym = list(raw_label_asym)
    new_auth_asym = [str(v) for v in atom_site["auth_asym_id"].as_array().tolist()]
    atom_old_asym_to_entity: dict[str, str] = {}
    for idx, asym_val in enumerate(raw_label_asym):
        atom_old_asym_to_entity.setdefault(asym_val, raw_entity[idx])
        info = chain_output_map.get(asym_val)
        if info is not None:
            new_entity[idx] = str(info["output_entity_id"])
            new_label_asym[idx] = str(info["output_label_asym_id"])
            new_auth_asym[idx] = str(info["output_auth_asym_id"])
    atom_site["label_entity_id"] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_entity, dtype=str)))
    atom_site["label_asym_id"] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_label_asym, dtype=str)))
    atom_site["auth_asym_id"] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_auth_asym, dtype=str)))

    out_entity_to_old: dict[str, str] = {}
    out_entity_strands: dict[str, list[str]] = {}
    if "struct_asym" in block:
        sa = block["struct_asym"]
        sa_cols = {k: [str(v) for v in sa[k].as_array().tolist()] for k in sa.keys()}
        old_ids = sa_cols.get("id", [])
        old_ents = sa_cols.get("entity_id", [])
        new_sa_ids: list[str] = []
        new_sa_ents: list[str] = []
        for old_asym, old_ent in zip(old_ids, old_ents):
            info = chain_output_map.get(old_asym)
            out_asym = str(info["output_label_asym_id"]) if info is not None else old_asym
            out_ent = str(info["output_entity_id"]) if info is not None else old_ent
            new_sa_ids.append(out_asym)
            new_sa_ents.append(out_ent)
            out_entity_to_old.setdefault(out_ent, old_ent)
            out_entity_strands.setdefault(out_ent, []).append(out_asym)
        sa["id"] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_sa_ids, dtype=str)))
        sa["entity_id"] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_sa_ents, dtype=str)))
    else:
        for old_asym, old_ent in atom_old_asym_to_entity.items():
            info = chain_output_map.get(old_asym)
            out_asym = str(info["output_label_asym_id"]) if info is not None else old_asym
            out_ent = str(info["output_entity_id"]) if info is not None else old_ent
            out_entity_to_old.setdefault(out_ent, old_ent)
            out_entity_strands.setdefault(out_ent, []).append(out_asym)

    def _rebuild_entity_table(cat_name: str, key_col: str, update_strands: bool = False) -> None:
        if cat_name not in block:
            return
        cat = block[cat_name]
        col_names = list(cat.keys())
        if key_col not in col_names:
            return
        col_vals = {k: [str(v) for v in cat[k].as_array().tolist()] for k in col_names}
        rows_by_old: dict[str, list[dict[str, str]]] = {}
        n_rows = len(col_vals[key_col])
        for r_idx in range(n_rows):
            row = {k: col_vals[k][r_idx] for k in col_names}
            rows_by_old.setdefault(row[key_col], []).append(row)
        rebuilt_rows: list[dict[str, str]] = []
        for out_ent, old_ent in out_entity_to_old.items():
            for src_row in rows_by_old.get(old_ent, []):
                cloned = dict(src_row)
                cloned[key_col] = out_ent
                if update_strands and "pdbx_strand_id" in cloned:
                    cloned["pdbx_strand_id"] = ",".join(out_entity_strands.get(out_ent, []))
                rebuilt_rows.append(cloned)
        if not rebuilt_rows:
            return
        new_cat = pdbx.CIFCategory({
            k: np.array([r[k] for r in rebuilt_rows], dtype=str) for k in col_names
        })
        block[cat_name] = new_cat

    _rebuild_entity_table("entity", "id")
    _rebuild_entity_table("entity_poly", "entity_id", update_strands=True)
    _rebuild_entity_table("pdbx_entity_nonpoly", "entity_id")
    _rebuild_entity_table("entity_poly_seq", "entity_id")

    if "struct_conn" in block:
        sc = block["struct_conn"]
        for prefix in ("ptnr1", "ptnr2"):
            lbl_col = f"{prefix}_label_asym_id"
            auth_col = f"{prefix}_auth_asym_id"
            if lbl_col in sc:
                orig_lbl = [str(v) for v in sc[lbl_col].as_array().tolist()]
                new_lbl = [
                    str(chain_output_map[v]["output_label_asym_id"]) if v in chain_output_map else v
                    for v in orig_lbl
                ]
                sc[lbl_col] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_lbl, dtype=str)))
                if auth_col in sc:
                    orig_auth = [str(v) for v in sc[auth_col].as_array().tolist()]
                    new_auth = [
                        str(chain_output_map[orig_lbl[i]]["output_auth_asym_id"]) if orig_lbl[i] in chain_output_map else orig_auth[i]
                        for i in range(len(orig_lbl))
                    ]
                    sc[auth_col] = pdbx.CIFColumn(pdbx.CIFData(np.array(new_auth, dtype=str)))


def _write_canonical_candidate_mmcif(
    *,
    template_structure: Any,
    system: Any,
    coords_angstrom: Any,
    chain_output_map: Mapping[str, Mapping[str, str]],
    out_path: Path,
) -> None:
    """Write one canonical mmCIF preserving consistent chain/entity/residue IDs + occupancy/B-factor."""
    import biotite.structure.io.pdbx as pdbx
    import numpy as np
    from bioemu2.sampling import save_topology_cif

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{out_path.name}.", suffix=".cif", dir=out_path.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        save_topology_cif(template_structure, system, coords_angstrom, temp_path)
        cif_file = pdbx.CIFFile.read(str(temp_path))
        block = cif_file.block
        atom_site = block["atom_site"]
        n_atoms = len(atom_site["id"].as_array())
        if "occupancy" not in atom_site:
            atom_site["occupancy"] = pdbx.CIFColumn(pdbx.CIFData(np.full(n_atoms, "1.00", dtype="<U4")))
        if "B_iso_or_equiv" not in atom_site:
            atom_site["B_iso_or_equiv"] = pdbx.CIFColumn(pdbx.CIFData(np.full(n_atoms, "0.00", dtype="<U4")))
        _remap_cif_block_identities(block, chain_output_map)
        out_cif = pdbx.CIFFile()
        out_cif[out_path.stem] = block
        out_cif.write(str(temp_path))
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, out_path)
    finally:
        temp_path.unlink(missing_ok=True)


def _build_target_msa(
    *,
    system: Any,
    target_id: str,
    translation: Mapping[str, Any],
    msa_plan: Mapping[str, Any],
    preflight_dir: Path,
    staged_runtime_msa_dir: Path,
) -> tuple[Any, list[str]]:
    from bioemu2 import MSA, load_a3m_msa

    protein_chains = list(translation.get("protein_chains") or [])
    if not protein_chains:
        return MSA({}), []

    target_plan = (msa_plan.get("targets") or {}).get(target_id) or {}
    chains_plan = target_plan.get("chains") or {}
    if msa_plan.get("mode") == "precomputed_bms_a3m":
        unpaired_paths: dict[str, Path] = {}
        paired_paths: dict[str, Path] = {}
        copied_relpaths: list[str] = []
        target_storage_slug = str(
            translation.get("target_storage_slug")
            or target_plan.get("target_storage_slug")
            or translation["target_slug"]
        )
        for chain in protein_chains:
            asym_id = str(chain["asym_id"])
            cplan = chains_plan.get(asym_id)
            if not isinstance(cplan, Mapping) or not cplan.get("a3m_relative_path"):
                raise BioEmu2MappingError(f"staged BMS A3M missing for target {target_id!r} chain {asym_id!r}")
            src = preflight_dir / Path(*PurePosixPath(str(cplan["a3m_relative_path"])).parts)
            digest, _, _ = measure_pinned_file(src)
            if digest != cplan.get("a3m_sha256"):
                raise BioEmu2MappingError(f"staged BMS A3M SHA256 mismatch for chain {asym_id!r}")
            unpaired_paths[asym_id] = src
            dst = staged_runtime_msa_dir / target_storage_slug / f"{asym_id}.a3m"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied_relpaths.append(f"runtime/msa/{target_storage_slug}/{asym_id}.a3m")
            if cplan.get("paired_a3m_relative_path"):
                psrc = preflight_dir / Path(*PurePosixPath(str(cplan["paired_a3m_relative_path"])).parts)
                pdigest, _, _ = measure_pinned_file(psrc)
                if pdigest != cplan.get("paired_a3m_sha256"):
                    raise BioEmu2MappingError(f"staged BMS paired A3M SHA256 mismatch for chain {asym_id!r}")
                paired_paths[asym_id] = psrc
                pdst = staged_runtime_msa_dir / target_storage_slug / f"{asym_id}.paired.a3m"
                shutil.copy2(psrc, pdst)
                copied_relpaths.append(f"runtime/msa/{target_storage_slug}/{asym_id}.paired.a3m")
        unpaired_msa = load_a3m_msa(system, unpaired_paths)
        if paired_paths:
            if set(paired_paths) != set(unpaired_paths):
                raise BioEmu2MappingError(
                    f"incomplete paired BMS A3Ms for target {target_id!r}: have {sorted(paired_paths)}, expected {sorted(unpaired_paths)}"
                )
            paired_msa = load_a3m_msa(system, paired_paths)
            return MSA(unpaired_a3m=dict(unpaired_msa.unpaired_a3m), paired_a3m=dict(paired_msa.unpaired_a3m)), copied_relpaths
        return unpaired_msa, copied_relpaths

    # Explicit MSA-free mode: single-sequence query-only A3M per protein chain (zero ColabFold calls).
    single_seq_a3ms = {
        str(chain["asym_id"]): f">query\n{str(chain['sequence']).strip().upper()}\n"
        for chain in protein_chains
    }
    return MSA(single_seq_a3ms), []


def _load_build_provenance(path: Path = DEFAULT_PROVENANCE_PATH) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _resolve_runtime_image_record(
    *,
    image_receipt_path: Path | None,
    runtime_image_path: Path | None,
    build_provenance: Mapping[str, Any] | None,
    registry: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str, str]:
    prov_sha = canonical_sha256(build_provenance or {"bioemu2_commit": BIOEMU2_UPSTREAM_COMMIT})
    declared_digest: str | None = None
    if registry and isinstance(registry.get("container_digest"), str):
        cand = str(registry["container_digest"]).removeprefix("sha256:")
        if len(cand) == 64:
            declared_digest = cand

    if image_receipt_path is not None and image_receipt_path.is_file():
        receipt = json.loads(image_receipt_path.read_text(encoding="utf-8"))
        receipt_sha, receipt_bytes, _ = measure_pinned_file(image_receipt_path)
        if runtime_image_path is not None and runtime_image_path.is_file():
            img_sha, img_bytes, _ = measure_pinned_file(runtime_image_path, immutable=True)
            measurement = "verified_host_snapshot_rehashed_inside_executing_container"
        else:
            img_sha = str(receipt["verified_snapshot"]["sha256"])
            img_bytes = int(receipt["verified_snapshot"]["bytes"])
            measurement = "verified_host_preflight_receipt"
        record = {
            "sha256": img_sha,
            "bytes": img_bytes,
            "declared_digest": declared_digest,
            "build_provenance_sha256": prov_sha,
            "measurement": measurement,
            "host_observed_source": receipt.get("observed_source"),
            "host_verified_snapshot": receipt.get("verified_snapshot"),
            "receipt": {
                "schema_name": receipt["schema_name"],
                "schema_version": receipt["schema_version"],
                "status": receipt["status"],
                "sha256": receipt_sha,
                "bytes": receipt_bytes,
            },
        }
        return record, f"sha256:{img_sha}", f"bioemu2-sif-sha256:{img_sha}"

    if runtime_image_path is not None and runtime_image_path.is_file():
        img_sha, img_bytes, _ = measure_pinned_file(runtime_image_path, immutable=True)
        return {
            "sha256": img_sha,
            "bytes": img_bytes,
            "declared_digest": declared_digest,
            "build_provenance_sha256": prov_sha,
            "measurement": "direct_runtime_image_measured",
            "host_observed_source": None,
            "host_verified_snapshot": None,
            "receipt": None,
        }, f"sha256:{img_sha}", f"bioemu2-sif-sha256:{img_sha}"

    if declared_digest is not None:
        return {
            "sha256": None,
            "bytes": None,
            "declared_digest": declared_digest,
            "build_provenance_sha256": prov_sha,
            "measurement": "registry_declared_container_digest_unmeasured",
            "host_observed_source": None,
            "host_verified_snapshot": None,
            "receipt": None,
        }, f"sha256:{declared_digest}", f"bioemu2-declared-digest-sha256:{declared_digest}"

    return {
        "sha256": None,
        "bytes": None,
        "declared_digest": None,
        "build_provenance_sha256": prov_sha,
        "measurement": "in_container_build_provenance_only",
        "host_observed_source": None,
        "host_verified_snapshot": None,
        "receipt": None,
    }, f"sha256:{'0' * 64}", f"bioemu2-build-provenance-sha256:{prov_sha}"


def _atomic_save_npy(path: Path, array: Any) -> None:
    import numpy as np

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".npy", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            np.save(handle, array, allow_pickle=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _atomic_save_rng_state(path: Path, state: Mapping[str, Any]) -> None:
    import torch

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".pt", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            torch.save(dict(state), handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, 0o644)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _derive_bioemu2_batch_seed(
    *,
    request_id: str,
    target_id: str,
    mode: str,
    x0_source_sha256: str,
    ordered_seed: int,
    batch_idx: int,
) -> int:
    """Collision-free deterministic 31-bit seed stream per (request, target, x0, ordered_seed, batch_idx)."""
    payload = canonical_json_bytes({
        "domain": "bms.bioemu2.batch_seed.v1",
        "request_id": str(request_id),
        "target_id": str(target_id),
        "mode": str(mode),
        "x0_source_sha256": str(x0_source_sha256),
        "ordered_seed": int(ordered_seed),
        "batch_idx": int(batch_idx),
    })
    digest = hashlib.sha256(payload).digest()
    return 1 + (int.from_bytes(digest[:8], "big") % ((2**31) - 1))


def _write_partial_done_marker(done_path: Path, npy_path: Path, shape: tuple[int, ...]) -> None:
    npy_sha = hashlib.sha256(npy_path.read_bytes()).hexdigest()
    _atomic_json(done_path, {"sha256": npy_sha, "shape": list(shape)})


def _load_verified_partial_npy(npy_path: Path, done_path: Path, expected_shape: tuple[int, ...]) -> Any:
    import numpy as np

    raw_marker = done_path.read_text(encoding="utf-8").strip()
    expected_sha: str | None = None
    if raw_marker:
        try:
            marker_doc = json.loads(raw_marker)
            if isinstance(marker_doc, Mapping) and isinstance(marker_doc.get("sha256"), str):
                expected_sha = marker_doc["sha256"]
        except json.JSONDecodeError as exc:
            raise BioEmu2MappingError(f"corrupt partial marker {done_path}: {exc}") from exc
    if expected_sha is not None:
        actual_sha = hashlib.sha256(npy_path.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            raise BioEmu2MappingError(f"corrupt cached partial array digest in {npy_path}")
    arr = np.load(npy_path, allow_pickle=False)
    if tuple(arr.shape) != tuple(expected_shape):
        raise BioEmu2MappingError(f"corrupt cached partial array shape in {npy_path}: {arr.shape} != {expected_shape}")
    if expected_sha is None and not np.isfinite(arr).all():
        raise BioEmu2MappingError(f"corrupt cached partial array in {npy_path}")
    return arr


def _verify_or_write_partial_fingerprint(run_partial_dir: Path, fingerprint: Mapping[str, Any]) -> None:
    run_partial_dir.mkdir(parents=True, exist_ok=True)
    fp_path = run_partial_dir / "run_fingerprint.json"
    expected = canonical_json_bytes(dict(fingerprint))
    if fp_path.is_file():
        if fp_path.read_bytes() != expected:
            raise BioEmu2MappingError(
                f"partial_dir checkpoint fingerprint mismatch in {run_partial_dir}; refusing mixed resume"
            )
        return
    _atomic_json(fp_path, fingerprint)


def _remap_x0_atom_array_to_system(
    ref_arr: Any,
    system: Any,
    translation: Mapping[str, Any] | None,
) -> Any:
    import numpy as np

    target_chains = set(str(c) for c in system.chain_ids)
    observed_chains = set(str(c) for c in ref_arr.chain_id.tolist())
    if observed_chains == target_chains or not translation:
        return ref_arr
    chain_output_map = translation.get("chain_output_map") or {}
    candidate_maps: list[dict[str, str]] = []
    # 1. Exact inverse of output_label_asym_id -> internal system asym_id
    inv_label: dict[str, str] = {}
    for asym_id, info in chain_output_map.items():
        out_lbl = str(info.get("output_label_asym_id") or "")
        if out_lbl:
            inv_label[out_lbl] = str(asym_id)
    if len(inv_label) == len(chain_output_map) and set(inv_label.values()) == target_chains:
        candidate_maps.append(inv_label)
    # 2. Exact inverse of output_auth_asym_id / source_instance_id -> internal system asym_id
    inv_auth: dict[str, str] = {}
    for asym_id, info in chain_output_map.items():
        out_auth = str(info.get("output_auth_asym_id") or info.get("source_instance_id") or "")
        if out_auth:
            inv_auth[out_auth] = str(asym_id)
    if len(inv_auth) == len(chain_output_map) and set(inv_auth.values()) == target_chains:
        candidate_maps.append(inv_auth)
    source_to_asym = translation.get("source_to_asym") or {}
    if source_to_asym and len(source_to_asym) == len(target_chains) and set(source_to_asym.values()) == target_chains:
        candidate_maps.append({str(k): str(v) for k, v in source_to_asym.items()})

    for mapping in candidate_maps:
        if observed_chains == set(mapping.keys()):
            remapped = ref_arr.copy()
            remapped.chain_id = np.array([mapping[str(c)] for c in ref_arr.chain_id.tolist()], dtype=str)
            return remapped
    return ref_arr


def _load_and_verify_staged_x0_trajs(
    *,
    preflight: Path,
    exec_snap: Mapping[str, Any],
    propagation_cfg: Mapping[str, Any],
    system: Any,
    translation: Mapping[str, Any] | None = None,
) -> list[tuple[dict[str, Any], Any]]:
    import numpy as np
    from bioemu2.trajectory_io import ensure_loaded_ref_struct, map_cif_atom_order

    x0_plan = exec_snap.get("x0_plan")
    if not isinstance(x0_plan, Mapping):
        raise BioEmu2MappingError("execution snapshot is missing x0_plan for propagation run")
    plan_sources = x0_plan.get("sources")
    req_sources = propagation_cfg["x0_sources"]
    if not isinstance(plan_sources, list) or len(plan_sources) != len(req_sources):
        raise BioEmu2MappingError("execution snapshot x0_plan sources count disagrees with request")
    x0_plan_file = preflight / "x0_plan.json"
    if not x0_plan_file.is_file():
        raise BioEmu2MappingError("preflight x0_plan.json is missing for propagation run")
    x0_plan_doc = json.loads(x0_plan_file.read_text(encoding="utf-8"))
    if x0_plan_doc.get("sources") != plan_sources:
        raise BioEmu2MappingError("preflight x0_plan.json disagrees with execution snapshot receipt")

    verified: list[tuple[dict[str, Any], Any]] = []
    for req_x0, plan_x0 in zip(req_sources, plan_sources, strict=True):
        x0_index = int(req_x0["x0_index"])
        expected_sha = str(req_x0["content_sha256"])
        if (
            plan_x0.get("x0_index") != x0_index
            or plan_x0.get("source_id") != req_x0["source_id"]
            or plan_x0.get("expected_sha256") != expected_sha
            or plan_x0.get("verified_snapshot", {}).get("sha256") != expected_sha
        ):
            raise BioEmu2MappingError(f"x0_plan entry {x0_index} disagrees with request x0_sources")
        snap_rel = str(plan_x0["snapshot_path"])
        x0_cif_path = preflight / Path(*PurePosixPath(snap_rel).parts)
        obs_sha, obs_bytes, _ = measure_pinned_file(x0_cif_path, resolve_source=False)
        if obs_sha != expected_sha or obs_bytes != int(plan_x0["verified_snapshot"]["bytes"]):
            raise BioEmu2MappingError(
                f"staged x0 CIF digest changed after preflight for x0_index={x0_index}: {snap_rel}"
            )
        try:
            chain_output_map = (translation or {}).get("chain_output_map") or {}
            has_non_identity = any(
                str(info.get("output_label_asym_id") or asym) != str(asym)
                or str(info.get("output_auth_asym_id") or asym) != str(asym)
                for asym, info in chain_output_map.items()
            )
            if has_non_identity:
                ref_arr = ensure_loaded_ref_struct(x0_cif_path).copy()
                ref_arr = _remap_x0_atom_array_to_system(ref_arr, system, translation)
                x0_traj = map_cif_atom_order(system, ref_arr)
            else:
                x0_traj = map_cif_atom_order(system, x0_cif_path)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            raise BioEmu2MappingError(
                f"x0 CIF atom/topology mismatch for x0_index={x0_index} ({req_x0['source_id']}): {exc}"
            ) from exc
        if x0_traj.n_frames != 1 or x0_traj.topology != system.topology:
            raise BioEmu2MappingError(
                f"x0 CIF did not map to a single-frame matching topology for x0_index={x0_index}"
            )
        if not np.isfinite(x0_traj.xyz).all():
            raise BioEmu2MappingError(f"x0 CIF contains non-finite coordinates for x0_index={x0_index}")
        verified.append((dict(req_x0), x0_traj))
    return verified


def _ca_correspondence_signature(
    topology: Any,
    chain_output_map: Mapping[str, Mapping[str, str]],
) -> tuple[Any, tuple[tuple[str, int, str], ...]]:
    ca_indices = topology.select("name CA")
    if len(ca_indices) == 0:
        return ca_indices, ()
    chain_res_counters: dict[int, int] = {}
    res_pos_map: dict[int, int] = {}
    for res in topology.residues:
        c_idx = int(res.chain.index)
        pos = chain_res_counters.get(c_idx, 0) + 1
        chain_res_counters[c_idx] = pos
        res_pos_map[int(res.index)] = pos
    sig: list[tuple[str, int, str]] = []
    for atom_idx in ca_indices:
        atom = topology.atom(int(atom_idx))
        raw_cid = str(getattr(atom.residue.chain, "chain_id", None) or atom.residue.chain.index)
        mapped_cid = str(chain_output_map[raw_cid]["output_label_asym_id"]) if raw_cid in chain_output_map else raw_cid
        sig.append((mapped_cid, res_pos_map[int(atom.residue.index)], str(atom.residue.name)))
    return ca_indices, tuple(sig)


def _extract_physicality_report_records(phys_report: Any, expected_frames: int) -> list[dict[str, Any]]:
    """Convert an upstream PhysicalityReport (or saved list) into exact frame-indexed records."""
    if isinstance(phys_report, list):
        records = list(phys_report)
    else:
        passed_seq = list(phys_report.passed)
        reasons_seq = list(phys_report.reasons)
        checked_flag = bool(getattr(phys_report, "checked", True))
        mode_val = str(getattr(phys_report, "mode", ""))
        if len(passed_seq) != len(reasons_seq):
            raise BioEmu2MappingError("physicality report passed/reasons length mismatch")
        records = []
        for frame_idx, (passed, reason) in enumerate(zip(passed_seq, reasons_seq)):
            if not checked_flag or mode_val == BIOEMU2_UNCHECKED_PHYSICALITY_MODE:
                status = "not_checked"
            else:
                status = "passed" if bool(passed) else "rejected"
            records.append({"frame": frame_idx, "status": status, "reason": reason})
    if len(records) != expected_frames:
        raise BioEmu2MappingError(
            f"physicality checker returned {len(records)} records != expected {expected_frames}"
        )
    return records


def check_trajectory_physicality_boundary(
    *,
    traj: Any,
    expected_frames: int,
    system: Any,
    phys_mode: Any,
    check_physicality_fn: Any | None = None,
) -> tuple[dict[str, Any], float]:
    """Evaluate physicality at the trajectory boundary before finite-only slicing/publication.

    Applies upstream check_physicality(traj, phys_mode, system=system) on the full logical
    trajectory (exact frames, topology, system, and nm units), never swallows checker errors,
    and preserves original frame index -> finite storage -> retained row mapping.
    """
    import time
    import numpy as np

    if traj.n_frames != expected_frames:
        raise BioEmu2MappingError(f"sampled frame count {traj.n_frames} != expected {expected_frames}")
    finite_mask = [bool(np.isfinite(traj.xyz[i]).all()) for i in range(expected_frames)]
    mode_str = str(getattr(phys_mode, "value", phys_mode))

    checker = check_physicality_fn
    if checker is None:
        from bioemu2 import check_physicality as _upstream_check_physicality
        checker = _upstream_check_physicality

    t0 = time.perf_counter()
    try:
        phys_report = checker(traj, phys_mode, system=system)
    except BioEmu2MappingError:
        raise
    except Exception as exc:
        raise BioEmu2MappingError(f"BioEmu2 physicality checker failed: {exc}") from exc
    elapsed_s = time.perf_counter() - t0

    raw_records = _extract_physicality_report_records(phys_report, expected_frames)
    boundary = build_bioemu2_trajectory_frame_boundary(
        expected_frames=expected_frames,
        finite_mask=finite_mask,
        raw_physicality_records=raw_records,
        physicality_filter_mode=mode_str,
    )
    return boundary, elapsed_s


def _save_and_reload_run_trajectory(
    *,
    traj: Any,
    expected_frames: int,
    system: Any,
    template_structure: Any,
    mode: str,
    contacts: Any,
    phys_mode: Any,
    run_dir: Path,
    xtc_filename: str,
    check_physicality_fn: Any | None = None,
) -> tuple[list[dict[str, Any]], list[bool], Any | None, dict[int, int]]:
    """Persist raw physicality/topology/finite-only XTC so one NaN frame never breaks unaffected frames."""
    import mdtraj
    from bioemu2.sampling import save_topology_cif, write_sampling_system

    boundary, _check_elapsed_s = check_trajectory_physicality_boundary(
        traj=traj,
        expected_frames=expected_frames,
        system=system,
        phys_mode=phys_mode,
        check_physicality_fn=check_physicality_fn,
    )
    finite_mask = boundary["finite_mask"]
    finite_indices = boundary["finite_frame_indices"]
    nonfinite_indices = boundary["nonfinite_frame_indices"]
    phys_records = boundary["physicality_records"]

    write_sampling_system(system, mode=mode, contacts=contacts, out=run_dir)
    phys_path = run_dir / "physicality.json"
    _atomic_json(phys_path, phys_records)

    if nonfinite_indices:
        _atomic_json(run_dir / "xtc_frame_map.json", boundary["xtc_frame_map"])

    if not finite_indices:
        return phys_records, finite_mask, None, {}

    first_finite = finite_indices[0]
    save_topology_cif(
        template_structure,
        system,
        traj.xyz[first_finite] * 10.0,
        run_dir / "topology.cif",
    )
    finite_traj = traj if len(finite_indices) == expected_frames else traj[finite_indices]
    xtc_path = run_dir / xtc_filename
    finite_traj.save_xtc(str(xtc_path))
    reloaded = mdtraj.load(str(xtc_path), top=str(run_dir / "topology.cif"))
    if reloaded.n_frames != len(finite_indices):
        raise BioEmu2MappingError(
            f"reloaded {xtc_filename} frame count {reloaded.n_frames} != expected finite count {len(finite_indices)}"
        )
    finite_xtc_pos = dict(boundary["original_to_finite_storage"])
    return phys_records, finite_mask, reloaded, finite_xtc_pos


def _run_endpoints_propagation(
    *,
    system: Any,
    trunk_embeddings: Any,
    x0_traj: Any,
    lag_time_ns: float,
    model: Any,
    samples_per_seed: int,
    batch_size: int,
    configured_sampler: Any,
    seed: int,
    run_partial_dir: Path | None,
    partial_fingerprint: Mapping[str, Any],
    request_id: str = "",
    target_id: str = "",
    x0_source_sha256: str = "",
) -> Any:
    import mdtraj
    import numpy as np
    from bioemu2.propagation import propagate_with_embeddings

    eff_batch = min(batch_size, samples_per_seed)
    if run_partial_dir is not None:
        _verify_or_write_partial_fingerprint(run_partial_dir, partial_fingerprint)
    batch_trajs: list[Any] = []
    n_atoms = system.topology.n_atoms
    for start in range(0, samples_per_seed, eff_batch):
        size = min(eff_batch, samples_per_seed - start)
        batch_idx = start // eff_batch
        batch_seed = _derive_bioemu2_batch_seed(
            request_id=request_id,
            target_id=target_id,
            mode="endpoints",
            x0_source_sha256=x0_source_sha256,
            ordered_seed=seed,
            batch_idx=batch_idx,
        )
        batch_path = (run_partial_dir / f"endpoints_{start:06d}-{start + size:06d}.npy") if run_partial_dir is not None else None
        done_marker = batch_path.with_suffix(".done") if batch_path is not None else None
        if batch_path is not None and done_marker is not None and batch_path.is_file() and done_marker.is_file():
            arr = _load_verified_partial_npy(batch_path, done_marker, (size, n_atoms, 3))
            batch_trajs.append(mdtraj.Trajectory(xyz=arr, topology=system.topology))
            continue
        if done_marker is not None:
            done_marker.unlink(missing_ok=True)
        x0_rep = x0_traj[[0] * size]
        batch_traj = propagate_with_embeddings(
            system,
            trunk_embeddings,
            x0=x0_rep,
            lag_time_ns=lag_time_ns,
            model=model,
            batch_size=size,
            sampler=configured_sampler,
            seed=batch_seed,
            progress=False,
        )
        if batch_path is not None and done_marker is not None:
            arr_out = np.asarray(batch_traj.xyz, dtype=np.float32)
            _atomic_save_npy(batch_path, arr_out)
            _write_partial_done_marker(done_marker, batch_path, tuple(arr_out.shape))
        batch_trajs.append(batch_traj)
    traj = mdtraj.join(batch_trajs)
    traj.time = np.full(samples_per_seed, lag_time_ns * 1000.0, dtype=np.float32)
    return traj


def _run_rollout_propagation(
    *,
    system: Any,
    trunk_embeddings: Any,
    x0_traj: Any,
    lag_time_ns: float,
    rollout_steps: int,
    model: Any,
    samples_per_seed: int,
    batch_size: int,
    configured_sampler: Any,
    seed: int,
    resolved_device: Any,
    run_partial_dir: Path | None,
    partial_fingerprint: Mapping[str, Any],
) -> list[Any]:
    import mdtraj
    import numpy as np
    import torch
    from bioemu2.propagation import join_trajectory_steps, propagate_with_embeddings
    from bioemu2.sampling import rng_seed

    if (
        getattr(configured_sampler, "resampling_interval", None) is not None
        or getattr(configured_sampler, "ess_threshold", None) is not None
    ):
        raise BioEmu2MappingError(
            "Multi-step rollout propagation does not support samplers with resampling enabled"
        )
    eff_batch = min(batch_size, samples_per_seed)
    n_atoms = system.topology.n_atoms
    step_frames: list[Any] = [x0_traj[[0] * samples_per_seed]]
    last_done = 0
    if run_partial_dir is not None:
        _verify_or_write_partial_fingerprint(run_partial_dir, partial_fingerprint)
        for step_k in range(1, rollout_steps + 1):
            npy_path = run_partial_dir / f"step_{step_k:06d}.npy"
            rng_path = run_partial_dir / f"step_{step_k:06d}.rng.pt"
            done_path = run_partial_dir / f"step_{step_k:06d}.done"
            if npy_path.is_file() and rng_path.is_file() and done_path.is_file():
                arr = _load_verified_partial_npy(npy_path, done_path, (samples_per_seed, n_atoms, 3))
                step_frames.append(mdtraj.Trajectory(xyz=arr, topology=system.topology))
                last_done = step_k
            else:
                done_path.unlink(missing_ok=True)
                break
    if last_done < rollout_steps:
        with rng_seed(seed):
            if last_done > 0 and run_partial_dir is not None:
                rng_path = run_partial_dir / f"step_{last_done:06d}.rng.pt"
                rng_state = torch.load(rng_path, map_location="cpu", weights_only=True)
                torch.set_rng_state(rng_state["cpu"])
                if resolved_device.type == "cuda":
                    if rng_state.get("cuda") is None:
                        raise BioEmu2MappingError(f"missing CUDA RNG state in {rng_path}")
                    torch.cuda.set_rng_state(rng_state["cuda"], resolved_device)
            for step_k in range(last_done + 1, rollout_steps + 1):
                if run_partial_dir is not None:
                    (run_partial_dir / f"step_{step_k:06d}.done").unlink(missing_ok=True)
                next_frame = propagate_with_embeddings(
                    system,
                    trunk_embeddings,
                    x0=step_frames[-1],
                    lag_time_ns=lag_time_ns,
                    model=model,
                    batch_size=eff_batch,
                    sampler=configured_sampler,
                    seed=None,
                    progress=False,
                )
                step_frames.append(next_frame)
                if run_partial_dir is not None:
                    arr_out = np.asarray(next_frame.xyz, dtype=np.float32)
                    npy_out = run_partial_dir / f"step_{step_k:06d}.npy"
                    _atomic_save_npy(npy_out, arr_out)
                    state_payload: dict[str, Any] = {
                        "cpu": torch.get_rng_state(),
                        "cuda": torch.cuda.get_rng_state(resolved_device) if resolved_device.type == "cuda" else None,
                    }
                    _atomic_save_rng_state(run_partial_dir / f"step_{step_k:06d}.rng.pt", state_payload)
                    _write_partial_done_marker(run_partial_dir / f"step_{step_k:06d}.done", npy_out, tuple(arr_out.shape))
    return join_trajectory_steps(step_frames, lag_time_ns=lag_time_ns)


def run_bioemu2_conformational_mapping(
    *,
    preflight_dir: Path,
    weights_root: Path,
    out_dir: Path,
    partial_dir: Path | None = None,
    device: str | None = None,
    image_receipt_path: Path | None = None,
    runtime_image_path: Path | None = None,
    command_argv: Sequence[str] | None = None,
) -> dict[str, Any]:
    started_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    hf_offline, tf_offline = _ensure_offline_env()

    preflight = preflight_dir.resolve(strict=True)
    out = out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    _configure_writable_caches(out.parent)

    request_path = preflight / "request" / "cm_request_v1.json"
    exec_snap_path = preflight / "cm_bioemu2_execution_snapshot_v1.json"
    bundle_path = preflight / "bioemu2_bundle.json"
    msa_plan_path = preflight / "msa_plan.json"
    audits_path = preflight / "cm_bioemu2_composition_audits_v1.json"
    coord_ctx_path = preflight / "cm_bioemu2_coordinate_context_v1.json"
    registry_path = preflight / "request" / "cm_runtime_registry_v1.json"

    request = json.loads(request_path.read_text(encoding="utf-8"))
    if request.get("backend") != BIOEMU2_BACKEND:
        raise BioEmu2MappingError(f"expected backend {BIOEMU2_BACKEND!r}, got {request.get('backend')!r}")
    exec_snap = json.loads(exec_snap_path.read_text(encoding="utf-8"))
    exec_snap_sha, exec_snap_bytes, _ = measure_pinned_file(exec_snap_path)
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    msa_plan = json.loads(msa_plan_path.read_text(encoding="utf-8"))
    registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.is_file() else None

    settings = normalize_cm_bioemu2_settings(request.get("bioemu2"))
    is_propagation = is_bioemu2_propagation_settings(settings)
    propagation_cfg = settings["propagation"] if is_propagation else None
    propagation_mode = str(propagation_cfg["propagation_mode"]) if propagation_cfg is not None else None
    ordered_seeds = [int(s) for s in request["ordered_seeds"]]
    samples_per_seed = int(request["samples_per_seed"])

    # Verify one-copy sealed checkpoint & config from read-only weights_root.
    ckpt_spec = exec_snap["checkpoint"]
    cfg_spec = exec_snap["config"]
    if ckpt_spec["verified_snapshot"].get("logical_reference_only") is not True:
        raise BioEmu2MappingError("execution snapshot must reference checkpoint logically without copy")
    ckpt_path, _ = _resolve_weight_member(weights_root, str(ckpt_spec["source_path"]))
    cfg_path, _ = _resolve_weight_member(weights_root, str(cfg_spec["source_path"]))
    ckpt_sha, ckpt_bytes, ckpt_stat = measure_pinned_file(ckpt_path, immutable=True, resolve_source=False)
    if ckpt_sha != ckpt_spec["verified_snapshot"]["sha256"] or ckpt_bytes != ckpt_spec["verified_snapshot"]["bytes"]:
        raise BioEmu2MappingError("sealed BioEmu2 checkpoint changed after preflight verification")
    cfg_sha, cfg_bytes, cfg_stat = measure_pinned_file(cfg_path, immutable=True, resolve_source=False)
    if cfg_sha != cfg_spec["verified_snapshot"]["sha256"] or cfg_bytes != cfg_spec["verified_snapshot"]["bytes"]:
        raise BioEmu2MappingError("sealed BioEmu2 config.yaml changed after preflight verification")

    # Verify executed wrapper integrity against preflight receipt.
    wrapper_rel = str(exec_snap["wrapper"]["snapshot_path"])
    staged_wrapper = preflight / "execution-snapshot" / Path(*PurePosixPath(wrapper_rel).parts)
    wrapper_sha, wrapper_bytes, _ = measure_pinned_file(staged_wrapper)
    if wrapper_sha != exec_snap["wrapper"]["verified_snapshot"]["sha256"]:
        raise BioEmu2MappingError("staged BioEmu2 runner wrapper digest mismatch")

    # Populate runtime metadata files in native output tree.
    runtime_dir = out / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    _atomic_json(runtime_dir / "feature-policy.json", request["feature_policy"])
    _atomic_json(runtime_dir / "config.json", settings)
    shutil.copy2(audits_path, runtime_dir / "composition-audit.json")
    shutil.copy2(coord_ctx_path, runtime_dir / "coordinate-context.json")
    shutil.copy2(msa_plan_path, runtime_dir / "msa-record.json")
    shutil.copy2(exec_snap_path, runtime_dir / "execution-snapshot-receipt.json")
    if is_propagation:
        x0_plan_path = preflight / "x0_plan.json"
        if not x0_plan_path.is_file():
            raise BioEmu2MappingError("preflight x0_plan.json missing for propagation run")
        shutil.copy2(x0_plan_path, runtime_dir / "x0-plan.json")
    resolved_img_receipt = image_receipt_path
    if resolved_img_receipt is None and (preflight / "runtime-image-receipt.json").is_file():
        resolved_img_receipt = preflight / "runtime-image-receipt.json"
    if resolved_img_receipt is not None and resolved_img_receipt.is_file():
        shutil.copy2(resolved_img_receipt, runtime_dir / "runtime-image-receipt.json")

    ledger_path = out / "cm_bioemu2_coordinate_ledger_v1.jsonl"
    ledger_lines: list[str] = []
    ca_candidate_ids: list[str] = []
    ca_coords_list: list[Any] = []
    ca_correspondence_sig: tuple[tuple[str, int, str], ...] | None = None
    ca_compatible = bool(settings["compute_pairwise_rmsd"])
    rollout_rmsd_entries: list[dict[str, Any]] = []
    rollout_ca_compatible = (propagation_mode == "rollout")

    with _block_inet_sockets() as blocked_attempts:
        import mdtraj
        import numpy as np
        import torch
        from bioemu2 import (
            EmuSession,
            check_physicality,
            load_model,
            load_system_and_contacts,
        )
        from bioemu2.physicality import PhysicalityFilterMode
        from bioemu2.sampling import sampler_from_preset, save_topology_cif, write_sampling_system
        from bioemu2.structure import AllAtomStructure

        with _disable_bioemu2_network_entrypoints():
            resolved_device = torch.device(
                device if device is not None else ("cuda" if torch.cuda.is_available() else "cpu")
            )
            model = load_model(
                checkpoint_path=ckpt_path,
                device=resolved_device,
                precision=settings["precision"],
                matmul_precision=settings["matmul_precision"] if resolved_device.type == "cuda" else None,
            )
            if is_propagation and not getattr(model, "supports_propagation", False):
                raise BioEmu2MappingError("Loaded BioEmu2 checkpoint does not support time-lagged propagation")
            upstream_sampler_preset = _SAMPLER_PRESET_MAP[settings["sampler_preset"]]
            configured_sampler = sampler_from_preset(
                upstream_sampler_preset,
                mode=settings["mode"],
                num_steps=int(settings["num_steps"]),
            )
            phys_mode = PhysicalityFilterMode(settings["physicality_filter_mode"])

            if is_propagation and len(bundle["targets"]) != 1:
                raise BioEmu2MappingError("BioEmu2 propagation requires exactly one target complex")

            request_id_str = str(request.get("request_id") or "")
            for target in bundle["targets"]:
                target_id = str(target["target_id"])
                target_slug = str(target["target_slug"])
                translation = target["translation"]
                target_storage_slug = str(
                    target.get("target_storage_slug")
                    or translation.get("target_storage_slug")
                    or bioemu2_target_storage_slug(target_id)
                )
                system_yaml_path = preflight / "targets" / target_storage_slug / "system.yaml"
                if not system_yaml_path.is_file():
                    legacy_yaml = preflight / "targets" / target_slug / "system.yaml"
                    if legacy_yaml.is_file():
                        system_yaml_path = legacy_yaml
                system_yaml_sha, _, _ = measure_pinned_file(system_yaml_path)
                target_msa_sha = canonical_sha256({
                    "mode": msa_plan.get("mode"),
                    "target": (msa_plan.get("targets") or {}).get(target_id),
                })
                system, contacts = load_system_and_contacts(system_yaml_path)
                msa, _copied_msas = _build_target_msa(
                    system=system,
                    target_id=target_id,
                    translation=translation,
                    msa_plan=msa_plan,
                    preflight_dir=preflight,
                    staged_runtime_msa_dir=runtime_dir / "msa",
                )
                template_structure = AllAtomStructure.from_system(
                    system,
                    mode=settings["mode"],
                    contacts=contacts,
                )
                chain_output_map = translation.get("chain_output_map") or {}
                base_partial_fp = {
                    "fingerprint_version": 2,
                    "target_id": target_id,
                    "target_storage_slug": target_storage_slug,
                    "system_yaml_sha256": system_yaml_sha,
                    "msa_plan_sha256": target_msa_sha,
                    "model_id": BIOEMU2_MODEL_ID,
                    "checkpoint_sha256": ckpt_sha,
                    "config_sha256": cfg_sha,
                    "mode": settings["mode"],
                    "sampler_preset": settings["sampler_preset"],
                    "num_steps": int(settings["num_steps"]),
                    "batch_size": int(settings["batch_size"]),
                    "precision": settings["precision"],
                    "matmul_precision": settings["matmul_precision"],
                    "samples_per_seed": samples_per_seed,
                }

                if is_propagation:
                    assert propagation_cfg is not None
                    verified_x0_items = _load_and_verify_staged_x0_trajs(
                        preflight=preflight,
                        exec_snap=exec_snap,
                        propagation_cfg=propagation_cfg,
                        system=system,
                        translation=translation,
                    )
                    lag_time_ns = float(propagation_cfg["lag_time_ns"])
                    rollout_steps = int(propagation_cfg["rollout_steps"])
                    trunk_embeddings = model.embed(
                        system,
                        msa=msa,
                        mode="equilibrium",
                        contacts=contacts,
                    )
                    for req_x0, x0_traj in verified_x0_items:
                        x0_index = int(req_x0["x0_index"])
                        x0_sha = str(req_x0["content_sha256"])
                        x0_cid = req_x0.get("x0_candidate_id")
                        for seed in ordered_seeds:
                            seed_partial_dir = (
                                (partial_dir / target_storage_slug / f"x0_{x0_index}" / f"seed_{seed}")
                                if partial_dir is not None
                                else None
                            )
                            partial_fp = {
                                **base_partial_fp,
                                "x0_index": x0_index,
                                "x0_source_sha256": x0_sha,
                                "ordered_seed": seed,
                                "propagation_mode": propagation_mode,
                                "lag_time_ns": lag_time_ns,
                                "rollout_steps": rollout_steps,
                            }
                            if propagation_mode == "endpoints":
                                run_rel = f"runs/{target_storage_slug}/x0_{x0_index}/seed_{seed}"
                                run_dir = out / Path(*PurePosixPath(run_rel).parts)
                                run_dir.mkdir(parents=True, exist_ok=True)
                                traj = _run_endpoints_propagation(
                                    system=system,
                                    trunk_embeddings=trunk_embeddings,
                                    x0_traj=x0_traj,
                                    lag_time_ns=lag_time_ns,
                                    model=model,
                                    samples_per_seed=samples_per_seed,
                                    batch_size=int(settings["batch_size"]),
                                    configured_sampler=configured_sampler,
                                    seed=seed,
                                    run_partial_dir=seed_partial_dir,
                                    partial_fingerprint=partial_fp,
                                    request_id=request_id_str,
                                    target_id=target_id,
                                    x0_source_sha256=x0_sha,
                                )
                                phys_records, finite_mask, reloaded, finite_xtc_pos = _save_and_reload_run_trajectory(
                                    traj=traj,
                                    expected_frames=samples_per_seed,
                                    system=system,
                                    template_structure=template_structure,
                                    mode=settings["mode"],
                                    contacts=contacts,
                                    phys_mode=phys_mode,
                                    run_dir=run_dir,
                                    xtc_filename="samples.xtc",
                                )
                                ca_indices = None
                                if reloaded is not None:
                                    ca_indices, run_ca_sig = _ca_correspondence_signature(reloaded.topology, chain_output_map)
                                    if not run_ca_sig:
                                        ca_compatible = False
                                    elif ca_correspondence_sig is None:
                                        ca_correspondence_sig = run_ca_sig
                                    elif run_ca_sig != ca_correspondence_sig:
                                        ca_compatible = False

                                for sample_index in range(samples_per_seed):
                                    coords = {
                                        "backend": BIOEMU2_BACKEND,
                                        "target_id": target_id,
                                        "ordered_seed": seed,
                                        "sample_index": sample_index,
                                        "sampling_kind": "propagation",
                                        "propagation_mode": "endpoints",
                                        "x0_index": x0_index,
                                        "x0_source_sha256": x0_sha,
                                        "x0_candidate_id": x0_cid,
                                        "lag_time_ns": lag_time_ns,
                                        "step_index": 1,
                                        "time_ns": lag_time_ns,
                                    }
                                    cid = bioemu2_candidate_id(coords)
                                    raw_phys = phys_records[sample_index]
                                    phys_meta = {
                                        "status": str(raw_phys["status"]),
                                        "reason": raw_phys["reason"],
                                        "mode": settings["physicality_filter_mode"],
                                        "checked": str(raw_phys["status"]) != "not_checked",
                                    }
                                    if not finite_mask[sample_index] or reloaded is None:
                                        ledger_row = {
                                            "coordinates": coords,
                                            "candidate_id": cid,
                                            "run_dir": run_rel,
                                            "frame_index": sample_index,
                                            "nonfinite_omitted": True,
                                            "physicality": phys_meta,
                                            "artifacts": [],
                                        }
                                        ledger_lines.append(canonical_json_bytes(ledger_row).decode("utf-8"))
                                        continue
                                    cif_rel = f"conformers/{cid}.cif"
                                    cif_path = out / Path(*PurePosixPath(cif_rel).parts)
                                    frame_coords_angstrom = reloaded.xyz[finite_xtc_pos[sample_index]] * 10.0
                                    _write_canonical_candidate_mmcif(
                                        template_structure=template_structure,
                                        system=system,
                                        coords_angstrom=frame_coords_angstrom,
                                        chain_output_map=chain_output_map,
                                        out_path=cif_path,
                                    )
                                    cif_sha, cif_bytes, _ = measure_pinned_file(cif_path)
                                    ledger_row = {
                                        "coordinates": coords,
                                        "candidate_id": cid,
                                        "run_dir": run_rel,
                                        "frame_index": sample_index,
                                        "physicality": phys_meta,
                                        "artifacts": [
                                            {
                                                "semantic_role": "authoritative_cif",
                                                "relative_path": cif_rel,
                                                "sha256": cif_sha,
                                                "bytes": cif_bytes,
                                            }
                                        ],
                                    }
                                    ledger_lines.append(canonical_json_bytes(ledger_row).decode("utf-8"))
                                    if ca_compatible and ca_indices is not None:
                                        ca_xyz = frame_coords_angstrom[ca_indices]
                                        if np.isfinite(ca_xyz).all():
                                            ca_candidate_ids.append(cid)
                                            ca_coords_list.append(ca_xyz)
                            else:
                                rollout_trajs = _run_rollout_propagation(
                                    system=system,
                                    trunk_embeddings=trunk_embeddings,
                                    x0_traj=x0_traj,
                                    lag_time_ns=lag_time_ns,
                                    rollout_steps=rollout_steps,
                                    model=model,
                                    samples_per_seed=samples_per_seed,
                                    batch_size=int(settings["batch_size"]),
                                    configured_sampler=configured_sampler,
                                    seed=seed,
                                    resolved_device=resolved_device,
                                    run_partial_dir=seed_partial_dir,
                                    partial_fingerprint=partial_fp,
                                )
                                for sample_index, r_traj in enumerate(rollout_trajs):
                                    run_rel = f"runs/{target_storage_slug}/x0_{x0_index}/seed_{seed}/rollout_{sample_index}"
                                    run_dir = out / Path(*PurePosixPath(run_rel).parts)
                                    run_dir.mkdir(parents=True, exist_ok=True)
                                    expected_frames = rollout_steps + 1
                                    phys_records, finite_mask, reloaded, finite_xtc_pos = _save_and_reload_run_trajectory(
                                        traj=r_traj,
                                        expected_frames=expected_frames,
                                        system=system,
                                        template_structure=template_structure,
                                        mode=settings["mode"],
                                        contacts=contacts,
                                        phys_mode=phys_mode,
                                        run_dir=run_dir,
                                        xtc_filename="rollout.xtc",
                                    )
                                    ca_indices = None
                                    this_rollout_ca_ok = rollout_ca_compatible and reloaded is not None and all(finite_mask)
                                    if reloaded is not None:
                                        ca_indices, run_ca_sig = _ca_correspondence_signature(reloaded.topology, chain_output_map)
                                        if not run_ca_sig:
                                            ca_compatible = False
                                            rollout_ca_compatible = False
                                            this_rollout_ca_ok = False
                                        elif ca_correspondence_sig is None:
                                            ca_correspondence_sig = run_ca_sig
                                        elif run_ca_sig != ca_correspondence_sig:
                                            ca_compatible = False

                                    rollout_cids: list[str] = []
                                    rollout_steps_list: list[int] = []
                                    rollout_times_list: list[float] = []
                                    rollout_rmsds_list: list[float] = []
                                    x0_ca_angstrom = (
                                        (reloaded.xyz[finite_xtc_pos[0]] * 10.0)[ca_indices]
                                        if (this_rollout_ca_ok and reloaded is not None and ca_indices is not None and 0 in finite_xtc_pos)
                                        else None
                                    )
                                    for step_index in range(0, rollout_steps + 1):
                                        step_time_ns = round(step_index * lag_time_ns, 9)
                                        coords = {
                                            "backend": BIOEMU2_BACKEND,
                                            "target_id": target_id,
                                            "ordered_seed": seed,
                                            "sample_index": sample_index,
                                            "sampling_kind": "propagation",
                                            "propagation_mode": "rollout",
                                            "x0_index": x0_index,
                                            "x0_source_sha256": x0_sha,
                                            "x0_candidate_id": x0_cid,
                                            "lag_time_ns": lag_time_ns,
                                            "step_index": step_index,
                                            "time_ns": step_time_ns,
                                        }
                                        cid = bioemu2_candidate_id(coords)
                                        raw_phys = phys_records[step_index]
                                        phys_meta = {
                                            "status": str(raw_phys["status"]),
                                            "reason": raw_phys["reason"],
                                            "mode": settings["physicality_filter_mode"],
                                            "checked": str(raw_phys["status"]) != "not_checked",
                                        }
                                        if not finite_mask[step_index] or reloaded is None:
                                            this_rollout_ca_ok = False
                                            ledger_row = {
                                                "coordinates": coords,
                                                "candidate_id": cid,
                                                "run_dir": run_rel,
                                                "frame_index": step_index,
                                                "nonfinite_omitted": True,
                                                "physicality": phys_meta,
                                                "artifacts": [],
                                            }
                                            ledger_lines.append(canonical_json_bytes(ledger_row).decode("utf-8"))
                                            continue
                                        cif_rel = f"conformers/{cid}.cif"
                                        cif_path = out / Path(*PurePosixPath(cif_rel).parts)
                                        frame_coords_angstrom = reloaded.xyz[finite_xtc_pos[step_index]] * 10.0
                                        _write_canonical_candidate_mmcif(
                                            template_structure=template_structure,
                                            system=system,
                                            coords_angstrom=frame_coords_angstrom,
                                            chain_output_map=chain_output_map,
                                            out_path=cif_path,
                                        )
                                        cif_sha, cif_bytes, _ = measure_pinned_file(cif_path)
                                        ledger_row = {
                                            "coordinates": coords,
                                            "candidate_id": cid,
                                            "run_dir": run_rel,
                                            "frame_index": step_index,
                                            "physicality": phys_meta,
                                            "artifacts": [
                                                {
                                                    "semantic_role": "authoritative_cif",
                                                    "relative_path": cif_rel,
                                                    "sha256": cif_sha,
                                                    "bytes": cif_bytes,
                                                }
                                            ],
                                        }
                                        ledger_lines.append(canonical_json_bytes(ledger_row).decode("utf-8"))
                                        if ca_compatible and ca_indices is not None:
                                            ca_xyz = frame_coords_angstrom[ca_indices]
                                            if np.isfinite(ca_xyz).all():
                                                ca_candidate_ids.append(cid)
                                                ca_coords_list.append(ca_xyz)
                                        if this_rollout_ca_ok and x0_ca_angstrom is not None and ca_indices is not None:
                                            step_ca = frame_coords_angstrom[ca_indices]
                                            if np.isfinite(step_ca).all() and np.isfinite(x0_ca_angstrom).all():
                                                rmsd_val = (
                                                    0.0
                                                    if step_index == 0
                                                    else round(float(kabsch_rmsd_angstrom(step_ca, x0_ca_angstrom)), 6)
                                                )
                                                rollout_cids.append(cid)
                                                rollout_steps_list.append(step_index)
                                                rollout_times_list.append(step_time_ns)
                                                rollout_rmsds_list.append(rmsd_val)
                                            else:
                                                this_rollout_ca_ok = False
                                    if this_rollout_ca_ok and len(rollout_cids) == expected_frames:
                                        rollout_rmsd_entries.append(
                                            {
                                                "rollout_id": f"x{x0_index}_s{seed}_r{sample_index}",
                                                "target_id": target_id,
                                                "x0_index": x0_index,
                                                "x0_source_sha256": x0_sha,
                                                "x0_candidate_id": x0_cid,
                                                "ordered_seed": seed,
                                                "sample_index": sample_index,
                                                "candidate_ids": rollout_cids,
                                                "step_indices": rollout_steps_list,
                                                "time_ns": rollout_times_list,
                                                "rmsd_to_x0_angstrom": rollout_rmsds_list,
                                            }
                                        )
                    del trunk_embeddings
                    gc.collect()
                    if resolved_device.type == "cuda":
                        torch.cuda.empty_cache()
                    continue

                session = EmuSession(
                    system,
                    model=model,
                    mode=settings["mode"],
                    msa=msa,
                    contacts=contacts,
                )

                for seed in ordered_seeds:
                    run_rel = f"runs/{target_storage_slug}/seed_{seed}"
                    run_dir = out / Path(*PurePosixPath(run_rel).parts)
                    run_dir.mkdir(parents=True, exist_ok=True)
                    seed_partial_dir = (
                        (partial_dir / target_storage_slug / f"seed_{seed}")
                        if partial_dir is not None
                        else None
                    )
                    if seed_partial_dir is not None:
                        eq_partial_fp = {
                            **base_partial_fp,
                            "ordered_seed": seed,
                            "sampling_kind": "equilibrium",
                        }
                        _verify_or_write_partial_fingerprint(seed_partial_dir, eq_partial_fp)
                    traj = session.sample(
                        num_samples=samples_per_seed,
                        batch_size=min(int(settings["batch_size"]), samples_per_seed),
                        sampler=configured_sampler,
                        seed=seed,
                        progress=False,
                        partial_dir=seed_partial_dir,
                    )
                    phys_records, finite_mask, reloaded, finite_xtc_pos = _save_and_reload_run_trajectory(
                        traj=traj,
                        expected_frames=samples_per_seed,
                        system=system,
                        template_structure=template_structure,
                        mode=settings["mode"],
                        contacts=contacts,
                        phys_mode=phys_mode,
                        run_dir=run_dir,
                        xtc_filename="samples.xtc",
                    )
                    ca_indices = None
                    if reloaded is not None:
                        ca_indices, run_ca_sig = _ca_correspondence_signature(reloaded.topology, chain_output_map)
                        if not run_ca_sig:
                            ca_compatible = False
                        elif ca_correspondence_sig is None:
                            ca_correspondence_sig = run_ca_sig
                        elif run_ca_sig != ca_correspondence_sig:
                            ca_compatible = False

                    for sample_index in range(samples_per_seed):
                        coords = {
                            "backend": BIOEMU2_BACKEND,
                            "target_id": target_id,
                            "ordered_seed": seed,
                            "sample_index": sample_index,
                        }
                        cid = bioemu2_candidate_id(coords)
                        raw_phys = phys_records[sample_index]
                        phys_meta = {
                            "status": str(raw_phys["status"]),
                            "reason": raw_phys["reason"],
                            "mode": settings["physicality_filter_mode"],
                            "checked": str(raw_phys["status"]) != "not_checked",
                        }
                        if not finite_mask[sample_index] or reloaded is None:
                            ledger_row = {
                                "coordinates": coords,
                                "candidate_id": cid,
                                "run_dir": run_rel,
                                "frame_index": sample_index,
                                "nonfinite_omitted": True,
                                "physicality": phys_meta,
                                "artifacts": [],
                            }
                            ledger_lines.append(canonical_json_bytes(ledger_row).decode("utf-8"))
                            continue
                        cif_rel = f"conformers/{cid}.cif"
                        cif_path = out / Path(*PurePosixPath(cif_rel).parts)
                        frame_coords_angstrom = reloaded.xyz[finite_xtc_pos[sample_index]] * 10.0
                        _write_canonical_candidate_mmcif(
                            template_structure=template_structure,
                            system=system,
                            coords_angstrom=frame_coords_angstrom,
                            chain_output_map=chain_output_map,
                            out_path=cif_path,
                        )
                        cif_sha, cif_bytes, _ = measure_pinned_file(cif_path)
                        ledger_row = {
                            "coordinates": coords,
                            "candidate_id": cid,
                            "run_dir": run_rel,
                            "frame_index": sample_index,
                            "physicality": phys_meta,
                            "artifacts": [
                                {
                                    "semantic_role": "authoritative_cif",
                                    "relative_path": cif_rel,
                                    "sha256": cif_sha,
                                    "bytes": cif_bytes,
                                }
                            ],
                        }
                        ledger_lines.append(canonical_json_bytes(ledger_row).decode("utf-8"))
                        if ca_compatible and ca_indices is not None:
                            ca_xyz = frame_coords_angstrom[ca_indices]
                            if np.isfinite(ca_xyz).all():
                                ca_candidate_ids.append(cid)
                                ca_coords_list.append(ca_xyz)
                del session
                gc.collect()
                if resolved_device.type == "cuda":
                    torch.cuda.empty_cache()
            del model
            gc.collect()
            if resolved_device.type == "cuda":
                torch.cuda.empty_cache()

    if blocked_attempts:
        raise BioEmu2MappingError(f"Blocked outbound network attempts during BioEmu2 run: {blocked_attempts}")

    ledger_path.write_text("\n".join(ledger_lines) + "\n", encoding="utf-8")

    # Optional raw pairwise CA-RMSD distance matrix (zero stats, zero MDS)
    if ca_compatible and ca_candidate_ids:
        rmsd_payload = compute_pairwise_ca_rmsd_matrix(ca_candidate_ids, ca_coords_list)
        _atomic_json(out / BIOEMU2_PAIRWISE_RMSD_FILENAME, rmsd_payload)

    # Raw deterministic CA-RMSD-to-x0 rollout geometry (zero stats)
    if propagation_mode == "rollout" and rollout_ca_compatible and rollout_rmsd_entries:
        assert propagation_cfg is not None
        rollout_rmsd_payload = {
            "schema_name": "bioemu2_rollout_rmsd",
            "schema_version": 1,
            "lag_time_ns": float(propagation_cfg["lag_time_ns"]),
            "atom_selection": "CA",
            "units": "angstrom",
            "time_units": "ns",
            "rollouts": rollout_rmsd_entries,
        }
        validate_rollout_rmsd_payload(
            rollout_rmsd_payload,
            expected_lag_time_ns=float(propagation_cfg["lag_time_ns"]),
            expected_rollout_steps=int(propagation_cfg["rollout_steps"]),
        )
        _atomic_json(out / BIOEMU2_ROLLOUT_RMSD_FILENAME, rollout_rmsd_payload)

    completed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    build_provenance = _load_build_provenance()
    try:
        bioemu2_version = importlib.metadata.version("bioemu2")
    except importlib.metadata.PackageNotFoundError:
        bioemu2_version = str((build_provenance or {}).get("packages", {}).get("bioemu2", "0.1.0rc0"))
    backend_commit = str((build_provenance or {}).get("upstream_commit", BIOEMU2_UPSTREAM_COMMIT))
    runtime_image_record, container_digest, runtime_identity_prefix = _resolve_runtime_image_record(
        image_receipt_path=resolved_img_receipt,
        runtime_image_path=runtime_image_path,
        build_provenance=build_provenance,
        registry=registry,
    )
    prov_digest = canonical_sha256(build_provenance) if build_provenance is not None else None
    runtime_identity = (
        f"{runtime_identity_prefix}"
        f"+checkpoint-sha256:{ckpt_sha}"
        f"+config-sha256:{cfg_sha}"
        f"+wrapper-sha256:{wrapper_sha}"
    )
    global_artifacts = [
        {"semantic_role": "feature_policy", "relative_path": "runtime/feature-policy.json"},
        {"semantic_role": "runtime_config", "relative_path": "runtime/config.json"},
        {"semantic_role": "composition_audit", "relative_path": "runtime/composition-audit.json"},
        {"semantic_role": "coordinate_context", "relative_path": "runtime/coordinate-context.json"},
        {"semantic_role": "msa_record", "relative_path": "runtime/msa-record.json"},
        {"semantic_role": "execution_snapshot_receipt", "relative_path": "runtime/execution-snapshot-receipt.json"},
        {"semantic_role": "coordinate_ledger", "relative_path": "cm_bioemu2_coordinate_ledger_v1.jsonl"},
        {"semantic_role": "runtime_attestation", "relative_path": "runtime/bioemu2-runtime-attestation.json"},
    ]
    if (runtime_dir / "runtime-image-receipt.json").is_file():
        global_artifacts.append({
            "semantic_role": "runtime_image_receipt",
            "relative_path": "runtime/runtime-image-receipt.json",
        })
    if (runtime_dir / "x0-plan.json").is_file():
        global_artifacts.append({
            "semantic_role": "runtime_input",
            "relative_path": "runtime/x0-plan.json",
        })
    if (out / BIOEMU2_PAIRWISE_RMSD_FILENAME).is_file():
        global_artifacts.append({
            "semantic_role": "optional_analytics",
            "relative_path": BIOEMU2_PAIRWISE_RMSD_FILENAME,
        })
    if (out / BIOEMU2_ROLLOUT_RMSD_FILENAME).is_file():
        global_artifacts.append({
            "semantic_role": "optional_analytics",
            "relative_path": BIOEMU2_ROLLOUT_RMSD_FILENAME,
        })

    cmd_list = list(command_argv) if command_argv else [Path(__file__).name, *sys.argv[1:]]
    attestation_body: dict[str, Any] = {
        "schema_name": "cm_bioemu2_runtime_attestation",
        "schema_version": 1,
        "status": "observed_and_verified",
        "runtime_image": runtime_image_record,
        "execution_snapshot": {
            "receipt": exec_snap,
            "sha256": exec_snap_sha,
            "bytes": exec_snap_bytes,
        },
        "checkpoint": {
            "sha256": ckpt_sha,
            "bytes": ckpt_bytes,
            "relative_path": str(ckpt_spec["source_path"]),
            "logical_reference_only": True,
            "device": int(ckpt_stat.st_dev),
            "inode": int(ckpt_stat.st_ino),
        },
        "config": {
            "sha256": cfg_sha,
            "bytes": cfg_bytes,
            "relative_path": str(cfg_spec["source_path"]),
            "logical_reference_only": True,
            "device": int(cfg_stat.st_dev),
            "inode": int(cfg_stat.st_ino),
        },
        "backend_source": {
            "distribution": "bioemu2",
            "distribution_version": bioemu2_version,
            "commit": backend_commit,
            "upstream_repo": BIOEMU2_UPSTREAM_REPO,
            "upstream_tag": BIOEMU2_UPSTREAM_TAG,
            "hf_repo": BIOEMU2_HF_REPO,
            "hf_revision": BIOEMU2_HF_REVISION,
            "measurement": "build_provenance_and_package_metadata",
            "manifest_sha256": prov_digest,
        },
        "executed_wrapper": {
            "relative_path": wrapper_rel,
            "sha256": wrapper_sha,
            "bytes": wrapper_bytes,
        },
        "backend_version": bioemu2_version,
        "backend_commit": backend_commit,
        "runtime_identity": runtime_identity,
        "container_digest": container_digest,
        "checkpoint_sha256": ckpt_sha,
        "config_sha256": cfg_sha,
        "model_id": BIOEMU2_MODEL_ID,
        "offline_enforcement": {
            "hf_hub_offline": hf_offline,
            "transformers_offline": tf_offline,
            "network_guard_active": True,
            "blocked_network_attempts": list(blocked_attempts),
        },
        "build_provenance": build_provenance,
        "started_at": started_at,
        "completed_at": completed_at,
        "command": cmd_list,
        "global_artifacts": global_artifacts,
    }
    attestation = {
        **attestation_body,
        "attestation_sha256": canonical_sha256(attestation_body),
    }
    _atomic_json(runtime_dir / "bioemu2-runtime-attestation.json", attestation)
    return attestation


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", type=Path, required=True)
    parser.add_argument("--weights-root", type=Path, default=Path("/weights/bioemu2"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--partial-dir", type=Path, default=None)
    parser.add_argument("--device", default=None)
    parser.add_argument("--image-receipt", type=Path, default=None)
    parser.add_argument("--runtime-image", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        run_bioemu2_conformational_mapping(
            preflight_dir=args.preflight,
            weights_root=args.weights_root,
            out_dir=args.out,
            partial_dir=args.partial_dir,
            device=args.device,
            image_receipt_path=args.image_receipt,
            runtime_image_path=args.runtime_image,
            command_argv=[Path(__file__).name, *(argv if argv is not None else sys.argv[1:])],
        )
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, json.JSONDecodeError, BioEmu2MappingError) as exc:
        parser.exit(2, f"BioEmu2 CM execution failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
