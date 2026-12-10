#!/usr/bin/env python3
"""Host-side warm Protenix V2 (colabfold-cuda) refolding oracle daemon.

Stdlib-only (runs via host Python without torch/numpy/biotite). Mirrors the
upstream ``af3_daemon.py`` Unix-socket JSON-line protocol so RFD4-Proteina
generation, beam search, and evaluation runs can refold batches scalably on
a single resident ``cf-af3 --family=protenix2 --serve=<dir>`` GPU server with
overlapped CPU ``af3-featurise`` prefetching and read-only (:ro) weights.

Environment variables (resolved by BMS asset owners):
    PROTENIX_IMAGE      Path to colabfold_cuda.sif
    PROTENIX_MODEL_DIR  Path to pre-decompressed colabfold_cuda/af3am-protenix2
    PROTENIX_CCD_PATH   Path to protenix/common/components.cif

Socket protocol (line-delimited JSON):
    {"cmd": "ping"} -> {"status": "ok"}
    {"cmd": "prewarm"} -> {"status": "ok"}
    {"cmd": "fold", "manifest": "...", "save_full_outputs": false}
        -> {"status": "ok", "n_ok": N, "n_total": N}
    {"cmd": "release"} -> {"status": "ok", "released": bool}
    {"cmd": "shutdown"} -> {"status": "ok"}
"""
from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence

# Allow importing stdlib helpers from sibling scripts/lib/.
_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
_LIB_DIR = _SCRIPTS_DIR / "lib"
for _path in (str(_LIB_DIR), str(_SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from cf_af3_common import (  # noqa: E402
    DEFAULT_SCHEDULE,
    DEFAULT_UPDATE,
    build_cf_af3_serve_job_flags,
    build_cf_af3_serve_server_cmd,
    build_featurise_cmd,
)
from cf_serve_batch import ServeBatchError, ServeBatchServer  # noqa: E402

_REQUIRED_ENV_VARS = ("PROTENIX_IMAGE", "PROTENIX_MODEL_DIR", "PROTENIX_CCD_PATH")
_DEFAULT_RECYCLES = 5
_DEFAULT_SAMPLES = 1
_DEFAULT_STEPS = 200
_DEFAULT_SEED = 42


def _deduped_bind_specs(*specs: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in specs:
        spec = raw.strip()
        if spec and spec not in seen:
            seen.add(spec)
            out.append(spec)
    return out


def _bind_args(specs: Sequence[str]) -> list[str]:
    args: list[str] = []
    for spec in specs:
        args.extend(("--bind", spec))
    return args


def _base_bind_specs(
    *,
    model_dir: Path,
    ccd_path: Path,
    extra_rw_dirs: Sequence[Path] = (),
) -> list[str]:
    specs: list[str] = []
    raw_env = os.environ.get("APPTAINER_BIND_PATHS", "").strip()
    if raw_env:
        specs.extend(part.strip() for part in raw_env.split(";") if part.strip())
    specs.append("/tmp:/tmp")
    tmp_root = tempfile.gettempdir()
    if tmp_root:
        specs.append(f"{tmp_root}:{tmp_root}")
    for d in extra_rw_dirs:
        resolved = str(Path(d).resolve())
        specs.append(f"{resolved}:{resolved}")
    resolved_model = str(model_dir.resolve())
    resolved_ccd_parent = str(ccd_path.resolve().parent)
    specs.append(f"{resolved_model}:{resolved_model}:ro")
    specs.append(f"{resolved_ccd_parent}:{resolved_ccd_parent}:ro")
    return _deduped_bind_specs(*specs)


def _gpu_env_args(gpu_device: int | None) -> list[str]:
    args = ["--env", "CUDA_DEVICE_ORDER=PCI_BUS_ID"]
    if gpu_device is not None:
        args.extend(("--env", f"CUDA_VISIBLE_DEVICES={int(gpu_device)}"))
    return args


def _build_apptainer_serve_cmd(
    *,
    image: Path,
    model_dir: Path,
    ccd_path: Path,
    serve_dir: Path,
    gpu_device: int | None,
    update: str = DEFAULT_UPDATE,
    schedule: str = DEFAULT_SCHEDULE,
    no_fp8: bool = False,
    extra_rw_dirs: Sequence[Path] = (),
) -> list[str]:
    inner_cmd = build_cf_af3_serve_server_cmd(
        cf_af3_bin="cf-af3",
        bundle_dir=model_dir.resolve(),
        family="protenix2",
        serve_dir=serve_dir.resolve(),
        no_fp8=no_fp8,
        update=update,
        schedule=schedule,
    )
    binds = _base_bind_specs(
        model_dir=model_dir,
        ccd_path=ccd_path,
        extra_rw_dirs=[serve_dir, *extra_rw_dirs],
    )
    return [
        "apptainer",
        "exec",
        "--no-home",
        "--nv",
        *_gpu_env_args(gpu_device),
        *_bind_args(binds),
        str(image),
        *inner_cmd,
    ]


def _build_apptainer_featurise_cmd(
    *,
    image: Path,
    model_dir: Path,
    ccd_path: Path,
    work_dir: Path,
    job_json: Path,
    extra_rw_dirs: Sequence[Path] = (),
) -> list[str]:
    inner_cmd = build_featurise_cmd(
        featurise_bin="af3-featurise",
        work_dir=work_dir.resolve(),
        family="protenix2",
        job_json=job_json.resolve(),
        ccd_path=ccd_path.resolve(),
    )
    binds = _base_bind_specs(
        model_dir=model_dir,
        ccd_path=ccd_path,
        extra_rw_dirs=[work_dir, job_json.parent, *extra_rw_dirs],
    )
    return [
        "apptainer",
        "exec",
        "--no-home",
        *_bind_args(binds),
        str(image),
        *inner_cmd,
    ]


def _expected_cf_chain_ids_from_entry(entry: Mapping[str, Any]) -> list[str] | None:
    raw = entry.get("chain_ids")
    if isinstance(raw, list) and raw:
        return [str(cid) for cid in raw]
    af3_job = entry.get("af3_job")
    if not isinstance(af3_job, Mapping):
        return None
    seqs = af3_job.get("sequences")
    if not isinstance(seqs, list) or not seqs:
        return None
    polymers: list[str] = []
    ligands: list[str] = []
    for item in seqs:
        if not isinstance(item, Mapping) or len(item) != 1:
            continue
        kind, body = next(iter(item.items()))
        if not isinstance(body, Mapping) or "id" not in body:
            continue
        raw_id = body["id"]
        ids = [str(x) for x in raw_id] if isinstance(raw_id, list) else [str(raw_id)]
        if kind == "ligand":
            ligands.extend(ids)
        else:
            polymers.extend(ids)
    ordered = polymers + ligands
    return ordered or None


def augment_summary_confidences(
    *,
    confidence_path: Path,
    summary_path: Path,
    output_summary_path: Path,
    expected_chain_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compute RFProteina's exact AF3-format summary confidence fields (stdlib only).

    Mirrors ``rfproteina.af3.af3_runtime._augment_summary_confidences``:
    - Deduplicates ``chain_ids`` from ``token_chain_ids`` in first-appearance order
      (``cf-af3`` emits per-token ``chain_ids``, not per-chain).
    - Computes per-chain mean ``chain_plddt`` on 0..1 (``cf-af3`` emits 0..100).
    - Computes ``overall_plddt`` (0..1), ``overall_pae``, ``chain_pae``, and
      ``chain_pair_pae`` from ``atom_plddts``, ``atom_chain_ids``,
      ``token_chain_ids``, and ``pae`` in ``*_confidences.json``.
    """
    if not confidence_path.is_file() or not summary_path.is_file():
        raise FileNotFoundError(
            f"Missing confidence outputs: conf={confidence_path} summary={summary_path}"
        )

    full_confidence = json.loads(confidence_path.read_text(encoding="utf-8"))
    summary = json.loads(summary_path.read_text(encoding="utf-8"))

    atom_plddts = full_confidence.get("atom_plddts") or []
    atom_chain_ids = full_confidence.get("atom_chain_ids") or []
    token_chain_ids = full_confidence.get("token_chain_ids") or []
    pae = full_confidence.get("pae") or []

    if not atom_plddts or len(atom_plddts) != len(atom_chain_ids):
        raise ValueError(
            f"Invalid atom_plddts/atom_chain_ids in {confidence_path}: "
            f"{len(atom_plddts)} vs {len(atom_chain_ids)}"
        )
    if not token_chain_ids or len(pae) != len(token_chain_ids):
        raise ValueError(
            f"Invalid token_chain_ids/pae in {confidence_path}: "
            f"{len(token_chain_ids)} vs {len(pae)}"
        )

    chain_ids = list(dict.fromkeys(token_chain_ids))

    # Per-chain atom pLDDT means (0..1 scale)
    atom_sum: dict[str, float] = {cid: 0.0 for cid in chain_ids}
    atom_cnt: dict[str, int] = {cid: 0 for cid in chain_ids}
    total_plddt = 0.0
    for val, cid in zip(atom_plddts, atom_chain_ids):
        fval = float(val)
        total_plddt += fval
        if cid in atom_sum:
            atom_sum[cid] += fval
            atom_cnt[cid] += 1

    chain_plddt = [
        round((atom_sum[cid] / atom_cnt[cid]) / 100.0, 4) if atom_cnt[cid] > 0 else 0.0
        for cid in chain_ids
    ]
    overall_plddt = round((total_plddt / len(atom_plddts)) / 100.0, 4)

    # Per-chain token indices and PAE means
    chain_tokens: dict[str, list[int]] = {cid: [] for cid in chain_ids}
    for idx, cid in enumerate(token_chain_ids):
        chain_tokens[cid].append(idx)

    n_tokens = len(token_chain_ids)
    total_pae = 0.0
    for row in pae:
        if len(row) != n_tokens:
            raise ValueError(f"Non-square PAE matrix in {confidence_path}")
        total_pae += sum(float(v) for v in row)
    overall_pae = round(total_pae / (n_tokens * n_tokens), 4)

    chain_pae: list[float] = []
    chain_pair_pae: list[list[float]] = []
    for cid in chain_ids:
        t_i = chain_tokens[cid]
        intra = 0.0
        for i in t_i:
            row = pae[i]
            for j in t_i:
                intra += float(row[j])
        chain_pae.append(round(intra / (len(t_i) * len(t_i)), 4))

        pair_row: list[float] = []
        for other_cid in chain_ids:
            t_j = chain_tokens[other_cid]
            inter = 0.0
            for i in t_i:
                row = pae[i]
                for j in t_j:
                    inter += float(row[j])
            pair_row.append(round(inter / (len(t_i) * len(t_j)), 4))
        chain_pair_pae.append(pair_row)

    if expected_chain_ids is not None:
        out_chain_ids = [str(cid) for cid in expected_chain_ids]
        if len(out_chain_ids) != len(chain_ids):
            raise ValueError(
                f"cf-af3 chain count mismatch for {output_summary_path.name}: "
                f"expected {len(out_chain_ids)} ({out_chain_ids}) vs cf-af3 {len(chain_ids)} ({chain_ids})"
            )
    else:
        out_chain_ids = chain_ids

    summary.update(
        {
            "chain_ids": out_chain_ids,
            "chain_plddt": chain_plddt,
            "chain_pae": chain_pae,
            "chain_pair_pae": chain_pair_pae,
            "overall_plddt": overall_plddt,
            "overall_pae": overall_pae,
        }
    )
    output_summary_path.parent.mkdir(parents=True, exist_ok=True)
    output_summary_path.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    return summary


def _select_best_cf_output(stage_dir: Path, stem: str) -> tuple[Path, Path, Path]:
    """Locate the highest-ranking (cif, confidences.json, summary_confidences.json) triple."""
    # Single-sample output: <stem>.cif, <stem>_confidences.json, <stem>_summary_confidences.json
    single_cif = stage_dir / f"{stem}.cif"
    single_conf = stage_dir / f"{stem}_confidences.json"
    single_sum = stage_dir / f"{stem}_summary_confidences.json"
    if single_cif.is_file() and single_conf.is_file() and single_sum.is_file():
        return single_cif, single_conf, single_sum

    # Multi-sample / multi-seed output: <stem>_[seedX_]sampleK.{cif,_confidences.json,_summary_confidences.json}
    pattern = re.compile(
        rf"^({re.escape(stem)}(?:_seed\d+)?_sample\d+)_summary_confidences\.json\Z"
    )
    candidates: list[tuple[float, str, Path, Path, Path]] = []
    for p in sorted(stage_dir.iterdir()):
        if not p.is_file():
            continue
        m = pattern.match(p.name)
        if not m:
            continue
        prefix = m.group(1)
        cif = stage_dir / f"{prefix}.cif"
        conf = stage_dir / f"{prefix}_confidences.json"
        if not (cif.is_file() and conf.is_file()):
            continue
        try:
            score_raw = json.loads(p.read_text(encoding="utf-8")).get("ranking_score")
            score = float(score_raw) if score_raw is not None else float("-inf")
        except (OSError, ValueError, TypeError):
            score = float("-inf")
        candidates.append((score, prefix, cif, conf, p))

    if not candidates:
        raise FileNotFoundError(
            f"cf-af3 produced no complete (cif, confidences, summary_confidences) under {stage_dir} for stem {stem!r}"
        )
    # Highest ranking_score wins; deterministic tie-break on prefix name.
    candidates.sort(key=lambda item: (-item[0], item[1]))
    _, _, cif, conf, summ = candidates[0]
    return cif, conf, summ


def _stage_design_outputs(
    *,
    stage_dir: Path,
    stem: str,
    output_dir: Path,
    job_name: str,
    save_full_outputs: bool,
    expected_chain_ids: Sequence[str] | None = None,
) -> None:
    cif_src, conf_src, summ_src = _select_best_cf_output(stage_dir, stem)
    output_dir.mkdir(parents=True, exist_ok=True)
    cif_dst = output_dir / f"{job_name}_model.cif"
    summ_dst = output_dir / f"{job_name}_summary_confidences.json"
    shutil.copy2(cif_src, cif_dst)
    augment_summary_confidences(
        confidence_path=conf_src,
        summary_path=summ_src,
        output_summary_path=summ_dst,
        expected_chain_ids=expected_chain_ids,
    )
    if save_full_outputs:
        shutil.copy2(conf_src, output_dir / f"{job_name}_confidences.json")


class ProtenixWarmDaemon:
    """Manages one resident ``cf-af3 --family=protenix2 --serve`` GPU worker."""

    def __init__(
        self,
        *,
        image: Path,
        model_dir: Path,
        ccd_path: Path,
        gpu_device: int | None = None,
        startup_timeout: float = 300.0,
        job_timeout: float = 3600.0,
    ) -> None:
        self.image = image.resolve()
        self.model_dir = model_dir.resolve()
        self.ccd_path = ccd_path.resolve()
        self.gpu_device = gpu_device
        self.startup_timeout = float(startup_timeout)
        self.job_timeout = float(job_timeout)

        self._work_root = Path(tempfile.mkdtemp(prefix="bms_protenix_serve_"))
        self._serve_dir = self._work_root / "serve"
        self._serve_dir.mkdir(parents=True, exist_ok=True)
        self._server: ServeBatchServer | None = None
        self._server_key: tuple[str, str, bool] | None = None
        self._job_seq = 0
        self._lock = threading.Lock()
        self._warmup_thread: threading.Thread | None = None
        self._warmup_error: Exception | None = None
        self._warmup_key: tuple[str, str, bool] | None = None

    def _join_warmup_unlocked(self, timeout: float | None = None) -> None:
        t = self._warmup_thread
        if t is not None:
            t.join(timeout=timeout)
            self._warmup_thread = None

    def _start_server_locked(
        self,
        *,
        update: str = DEFAULT_UPDATE,
        schedule: str = DEFAULT_SCHEDULE,
        no_fp8: bool = False,
        extra_rw_dirs: Sequence[Path] = (),
    ) -> ServeBatchServer:
        key = (update, schedule, bool(no_fp8))
        if self._server is not None and self._server.is_alive and self._server_key == key:
            return self._server
        self._release_server_locked()
        cmd = _build_apptainer_serve_cmd(
            image=self.image,
            model_dir=self.model_dir,
            ccd_path=self.ccd_path,
            serve_dir=self._serve_dir,
            gpu_device=self.gpu_device,
            update=update,
            schedule=schedule,
            no_fp8=no_fp8,
            extra_rw_dirs=(self._work_root, *extra_rw_dirs),
        )
        server = ServeBatchServer(
            cmd,
            serve_dir=self._serve_dir,
            startup_timeout=self.startup_timeout,
            shutdown_timeout=15.0,
            gpus=1,
        )
        server.start()
        self._server = server
        self._server_key = key
        return server

    def _ensure_server_locked(
        self,
        *,
        update: str = DEFAULT_UPDATE,
        schedule: str = DEFAULT_SCHEDULE,
        no_fp8: bool = False,
        extra_rw_dirs: Sequence[Path] = (),
    ) -> ServeBatchServer:
        key = (update, schedule, bool(no_fp8))
        if self._warmup_error is not None and self._warmup_key == key:
            err = self._warmup_error
            self._warmup_error = None
            raise RuntimeError(f"Protenix V2 worker warmup failed: {err}") from err
        self._warmup_error = None
        return self._start_server_locked(
            update=update,
            schedule=schedule,
            no_fp8=no_fp8,
            extra_rw_dirs=extra_rw_dirs,
        )

    def start_prewarm_async(
        self,
        *,
        update: str = DEFAULT_UPDATE,
        schedule: str = DEFAULT_SCHEDULE,
        no_fp8: bool = False,
    ) -> dict[str, Any]:
        """Kick off background warmup and return immediately (matches af3_daemon.py)."""
        key = (update, schedule, bool(no_fp8))
        if (
            (self._server is not None and self._server.is_alive and self._server_key == key)
            or (self._warmup_thread is not None and self._warmup_thread.is_alive() and self._warmup_key == key)
        ):
            return {"status": "ok"}

        self._warmup_error = None
        self._warmup_key = key

        def _bg_warmup() -> None:
            try:
                with self._lock:
                    self._start_server_locked(
                        update=update,
                        schedule=schedule,
                        no_fp8=no_fp8,
                        extra_rw_dirs=(self._work_root,),
                    )
            except Exception as exc:
                print(f"[protenix-daemon] warm worker failed: {exc}", file=sys.stderr, flush=True)
                self._warmup_error = exc

        t = threading.Thread(target=_bg_warmup, daemon=True, name="protenix-warmup")
        self._warmup_thread = t
        t.start()
        return {"status": "ok"}

    def _release_server_locked(self) -> bool:
        if self._server is None:
            return False
        server = self._server
        self._server = None
        self._server_key = None
        try:
            server.close()
        except Exception:
            pass
        return True

    def release(self) -> bool:
        self._join_warmup_unlocked(timeout=self.startup_timeout + 30.0)
        with self._lock:
            self._warmup_error = None
            self._warmup_key = None
            return self._release_server_locked()

    def close(self) -> None:
        self.release()
        shutil.rmtree(self._work_root, ignore_errors=True)

    def _featurise_entry(
        self,
        entry: Mapping[str, Any],
        batch_scratch: Path,
        index: int,
    ) -> tuple[Path, Path, Path]:
        job_name = str(entry["name"])
        item_dir = batch_scratch / f"item_{index:05d}"
        feat_dir = item_dir / "feat"
        stage_dir = item_dir / "stage"
        feat_dir.mkdir(parents=True, exist_ok=True)
        stage_dir.mkdir(parents=True, exist_ok=True)

        job_json = item_dir / "af3_job.json"
        af3_job = entry.get("af3_job")
        if not isinstance(af3_job, Mapping):
            raise ValueError(f"Manifest entry {job_name!r} missing 'af3_job' mapping")
        job_json.write_text(json.dumps(af3_job), encoding="utf-8")

        cmd = _build_apptainer_featurise_cmd(
            image=self.image,
            model_dir=self.model_dir,
            ccd_path=self.ccd_path,
            work_dir=feat_dir,
            job_json=job_json,
            extra_rw_dirs=(batch_scratch,),
        )
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip()[-2000:]
            raise RuntimeError(
                f"af3-featurise failed for {job_name!r} (rc={proc.returncode}): {err_tail}"
            )
        return item_dir, feat_dir, stage_dir

    def fold_manifest(
        self,
        manifest_path: Path,
        *,
        save_full_outputs: bool = False,
    ) -> dict[str, Any]:
        entries = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(entries, list) or not entries:
            return {"status": "error", "message": "empty manifest"}

        first = entries[0]
        update = str(first.get("update") or DEFAULT_UPDATE)
        schedule = str(first.get("schedule") or DEFAULT_SCHEDULE)
        no_fp8 = bool(first.get("no_fp8", False))

        # Keep scratch under _work_root (which is in /tmp, always bound into the warm server).
        batch_scratch = Path(tempfile.mkdtemp(prefix="batch_", dir=self._work_root))
        t0 = time.perf_counter()
        n_ok = 0
        errors: list[str] = []

        try:
            self._join_warmup_unlocked(timeout=self.startup_timeout + 30.0)
            with self._lock:
                server = self._ensure_server_locked(
                    update=update,
                    schedule=schedule,
                    no_fp8=no_fp8,
                    extra_rw_dirs=(self._work_root,),
                )

                # Pipeline CPU featurisation of item i+1 with GPU folding of item i.
                pending: dict[int, Future[tuple[Path, Path, Path]]] = {}
                with ThreadPoolExecutor(max_workers=1, thread_name_prefix="protenix-feat") as pool:
                    pending[0] = pool.submit(self._featurise_entry, entries[0], batch_scratch, 0)
                    next_idx = 1

                    for idx, entry in enumerate(entries):
                        # Submit prefetch for next design before waiting/folding current one.
                        if next_idx < len(entries):
                            pending[next_idx] = pool.submit(
                                self._featurise_entry, entries[next_idx], batch_scratch, next_idx
                            )
                            next_idx += 1

                        fut = pending.pop(idx)
                        job_name = str(entry["name"])
                        output_dir = Path(entry["output_dir"])
                        item_dir: Path | None = None
                        try:
                            item_dir, feat_dir, stage_dir = fut.result()
                            recycles = int(entry.get("recycles", _DEFAULT_RECYCLES))
                            samples = int(entry.get("samples", _DEFAULT_SAMPLES))
                            steps = int(entry.get("steps", _DEFAULT_STEPS))
                            raw_seeds = entry.get("seeds")
                            if isinstance(raw_seeds, list) and raw_seeds:
                                seeds = [int(s) for s in raw_seeds]
                            elif entry.get("seed") is not None:
                                seeds = [int(entry["seed"])]
                            else:
                                seeds = [_DEFAULT_SEED]

                            safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", job_name).strip("._-") or f"design_{idx:05d}"
                            out_cif = stage_dir / f"{safe_stem}.cif"
                            flags = build_cf_af3_serve_job_flags(
                                recycles=recycles,
                                samples=samples,
                                steps=steps,
                                seeds=seeds,
                                out_cif=out_cif,
                            )
                            self._job_seq += 1
                            job_id = f"p{self._job_seq:06d}"
                            rc, log_text = server.submit(
                                job_id,
                                feat_dir,
                                flags,
                                timeout=self.job_timeout,
                            )
                            if rc != 0:
                                raise RuntimeError(
                                    f"cf-af3 failed for {job_name!r} (rc={rc}): {log_text[-1500:]}"
                                )
                            _stage_design_outputs(
                                stage_dir=stage_dir,
                                stem=safe_stem,
                                output_dir=output_dir,
                                job_name=job_name,
                                save_full_outputs=save_full_outputs,
                                expected_chain_ids=_expected_cf_chain_ids_from_entry(entry),
                            )
                            n_ok += 1
                        except ServeBatchError as exc:
                            # Warm server died or timed out; tear down so next request recovers cleanly.
                            self._release_server_locked()
                            errors.append(f"{job_name}: {exc}")
                            # Cancel unstarted prefetch futures and abort this batch.
                            for rem_fut in pending.values():
                                rem_fut.cancel()
                            break
                        except Exception as exc:
                            errors.append(f"{job_name}: {exc}")
                        finally:
                            if item_dir is not None:
                                shutil.rmtree(item_dir, ignore_errors=True)
        finally:
            shutil.rmtree(batch_scratch, ignore_errors=True)

        wall_s = time.perf_counter() - t0
        print(
            f"Protenix V2 CUDA daemon: {n_ok}/{len(entries)} succeeded in {wall_s:.1f}s "
            f"({wall_s / max(len(entries), 1):.2f}s/example)",
            file=sys.stderr,
            flush=True,
        )
        if n_ok != len(entries):
            detail = "; ".join(errors[:3])
            return {
                "status": "error",
                "n_ok": n_ok,
                "n_total": len(entries),
                "message": f"{len(entries) - n_ok}/{len(entries)} designs failed ({detail})",
            }
        return {"status": "ok", "n_ok": n_ok, "n_total": len(entries)}


def _resolve_required_env() -> tuple[Path, Path, Path] | None:
    missing = [k for k in _REQUIRED_ENV_VARS if not os.environ.get(k, "").strip()]
    if missing:
        return None
    return (
        Path(os.environ["PROTENIX_IMAGE"]).expanduser(),
        Path(os.environ["PROTENIX_MODEL_DIR"]).expanduser(),
        Path(os.environ["PROTENIX_CCD_PATH"]).expanduser(),
    )


def _serve(args: argparse.Namespace) -> int:
    resolved = _resolve_required_env()
    if resolved is None:
        if args.skip_if_no_env:
            print(
                f"Protenix daemon skipped: missing required env ({', '.join(_REQUIRED_ENV_VARS)})",
                file=sys.stderr,
                flush=True,
            )
            return 0
        raise SystemExit(f"Missing required environment variables: {', '.join(_REQUIRED_ENV_VARS)}")

    image, model_dir, ccd_path = resolved
    sock_path = Path(args.socket_path)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()

    daemon = ProtenixWarmDaemon(
        image=image,
        model_dir=model_dir,
        ccd_path=ccd_path,
        gpu_device=args.gpu_device,
    )

    stop_requested = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_requested.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGHUP, _on_signal)

    server_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server_sock.bind(str(sock_path))
    server_sock.listen(16)
    server_sock.settimeout(1.0)

    try:
        if not args.lazy_warmup:
            daemon.start_prewarm_async()

        while not stop_requested.is_set():
            try:
                conn, _ = server_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            with conn:
                conn.settimeout(30.0)
                buf = bytearray()
                while True:
                    try:
                        chunk = conn.recv(65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\n" in chunk:
                        break
                raw = buf.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    req = json.loads(raw)
                except json.JSONDecodeError as exc:
                    resp = {"status": "error", "message": f"invalid JSON: {exc}"}
                else:
                    cmd = req.get("cmd")
                    if cmd == "ping":
                        resp = {"status": "ok"}
                    elif cmd == "prewarm":
                        try:
                            resp = daemon.start_prewarm_async(
                                update=str(req.get("update") or DEFAULT_UPDATE),
                                schedule=str(req.get("schedule") or DEFAULT_SCHEDULE),
                                no_fp8=bool(req.get("no_fp8", False)),
                            )
                        except Exception as exc:
                            resp = {"status": "error", "message": f"prewarm failed: {exc}"}
                    elif cmd == "fold":
                        manifest = req.get("manifest")
                        if not manifest:
                            resp = {"status": "error", "message": "fold request missing 'manifest' key"}
                        else:
                            try:
                                resp = daemon.fold_manifest(
                                    Path(manifest),
                                    save_full_outputs=bool(req.get("save_full_outputs", False)),
                                )
                            except Exception as exc:
                                resp = {"status": "error", "message": f"fold failed: {exc}"}
                    elif cmd == "release":
                        released = daemon.release()
                        resp = {"status": "ok", "released": released}
                    elif cmd == "shutdown":
                        resp = {"status": "ok"}
                        try:
                            conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                        except OSError:
                            pass
                        stop_requested.set()
                        continue
                    else:
                        resp = {"status": "error", "message": f"unknown command: {cmd!r}"}

                try:
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                except OSError:
                    pass
    finally:
        try:
            server_sock.close()
        except OSError:
            pass
        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        daemon.close()

    return 0


def _oneshot(args: argparse.Namespace) -> int:
    resolved = _resolve_required_env()
    if resolved is None:
        raise SystemExit(f"Missing required environment variables: {', '.join(_REQUIRED_ENV_VARS)}")
    image, model_dir, ccd_path = resolved
    daemon = ProtenixWarmDaemon(
        image=image,
        model_dir=model_dir,
        ccd_path=ccd_path,
        gpu_device=args.gpu_device,
    )
    try:
        result = daemon.fold_manifest(
            Path(args.manifest),
            save_full_outputs=bool(args.save_full_outputs),
        )
    finally:
        daemon.close()
    if result.get("status") != "ok":
        print(json.dumps(result), file=sys.stderr, flush=True)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Host-side Protenix V2 CUDA refolding oracle daemon")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_serve = sub.add_parser("serve", help="Run a persistent Unix-socket Protenix V2 CUDA daemon")
    p_serve.add_argument("--socket-path", required=True)
    p_serve.add_argument("--gpu-device", type=int, default=None)
    p_serve.add_argument("--lazy-warmup", action="store_true")
    p_serve.add_argument("--skip-if-no-env", action="store_true")

    p_fold = sub.add_parser("fold", help="Fold one manifest directly (no persistent socket)")
    p_fold.add_argument("--manifest", required=True)
    p_fold.add_argument("--gpu-device", type=int, default=None)
    p_fold.add_argument("--save-full-outputs", action="store_true")

    args = parser.parse_args(argv)
    if args.subcommand == "serve":
        return _serve(args)
    return _oneshot(args)


if __name__ == "__main__":
    raise SystemExit(main())
