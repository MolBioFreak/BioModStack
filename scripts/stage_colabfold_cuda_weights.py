#!/usr/bin/env python3
"""Stage and pre-decompress colabfold-cuda weight bundles for read-only (:ro) mounts.

Mirrors af3/src/common.cuh blobShards() and npzShards() byte-for-byte so untouched
colabfold-cuda binaries can read pre-decompressed `.raw/NNN` + `done` directories
from read-only container bind mounts without EROFS lock or decompression crashes.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

BLOB_SHARD = 256 << 20  # 256 MiB, matching af3/src/common.cuh:564

AF3_ANY_MODEL = "https://huggingface.co/sokrypton/af3-any-model/resolve/"
RFD4P_INT8 = (
    "https://raw.githubusercontent.com/sokrypton/rfd4-proteina-webgpu/"
    "7e93c47674eb04febff48c24e34388209f8718c3/weights/"
)

# Pinned directly from untouched sokrypton/colabfold-cuda cpp/featurise/fetch.h
MODEL_SPECS: dict[str, dict[str, Any]] = {
    "protenix2": {
        "subdir": "af3am-protenix2",
        "blob": "protenix2.int8.bin.zst",
        "url": AF3_ANY_MODEL + "98f787eacd6e49cdba88e044622773a8702f03fe/protenix/protenix2.int8.bin.zst",
        "license": "Protenix-v2-proprietary",
    },
    "boltz2": {
        "subdir": "af3am-boltz2",
        "blob": "boltz2.int8.bin.zst",
        "url": AF3_ANY_MODEL + "ba282d31e471ec044458e8653dcbbe22150ff346/boltz2/boltz2.int8.bin.zst",
        "license": "MIT",
    },
    "opendde_v2": {
        "subdir": "af3am-opendde_v2",
        "blob": "opendde_v2.int8.bin.zst",
        "url": AF3_ANY_MODEL + "73fab36883c193147799069fe40ce9d3b7eb0b10/opendde/opendde_v2.int8.bin.zst",
        "license": "OpenDDE-v2 Community License",
    },
    "bioemu2": {
        "subdir": "af3am-bioemu2",
        "blob": "bioemu2.int8.bin.zst",
        "url": AF3_ANY_MODEL + "cd1c01aa9a963a5e4e45782f456680b299c63fcb/bioemu2/bioemu2.int8.bin.zst",
        "license": "MIT",
    },
    "esmc": {
        "subdir": "af3am-esmc",
        "blob": "esmc.bin.zst",
        "url": AF3_ANY_MODEL + "6527d516857d9006063536809505951e2c30df9f/lm/esmc.bin.zst",
        "license": "Cambrian-Open-License",
    },
    "esmfold2_1": {
        "subdir": "af3am-esmfold2_1",
        "blob": "esmfold2_1.int8.bin.zst",
        "url": AF3_ANY_MODEL + "a6d5b4833d57d5707dd1c22653e9de9e5da186be/esmfold2/esmfold2_1.int8.bin.zst",
        "companion": "esmfold2_1.lm.npz",
        "companion_url": AF3_ANY_MODEL + "a6d5b4833d57d5707dd1c22653e9de9e5da186be/esmfold2/esmfold2_1.lm.npz",
        "license": "Cambrian-Open-License",
    },
    "esmfold2_1_fast": {
        "subdir": "af3am-esmfold2_1_fast",
        "blob": "esmfold2_1_fast.int8.bin.zst",
        "url": AF3_ANY_MODEL + "a6d5b4833d57d5707dd1c22653e9de9e5da186be/esmfold2/esmfold2_1_fast.int8.bin.zst",
        "companion": "esmfold2_1_fast.lm.npz",
        "companion_url": AF3_ANY_MODEL + "a6d5b4833d57d5707dd1c22653e9de9e5da186be/esmfold2/esmfold2_1_fast.lm.npz",
        "license": "Cambrian-Open-License",
    },
    "rfd4p": {
        "subdir": "model-rfd4p-int8",
        "url": RFD4P_INT8,
        "rfd4p_bundle": True,
        "license": "BSD-3-Clause",
    },
}


class _ZstdIn(ctypes.Structure):
    _fields_ = [("src", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


class _ZstdOut(ctypes.Structure):
    _fields_ = [("dst", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


def _load_libzstd() -> ctypes.CDLL:
    for candidate in ("libzstd.so.1", "libzstd.so"):
        try:
            lib = ctypes.CDLL(candidate)
            break
        except OSError:
            continue
    else:
        raise RuntimeError("libzstd.so.1 is required to pre-decompress colabfold-cuda blobs")
    lib.ZSTD_createDStream.restype = ctypes.c_void_p
    lib.ZSTD_initDStream.argtypes = [ctypes.c_void_p]
    lib.ZSTD_initDStream.restype = ctypes.c_size_t
    lib.ZSTD_decompressStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ZstdOut), ctypes.POINTER(_ZstdIn)]
    lib.ZSTD_decompressStream.restype = ctypes.c_size_t
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
    lib.ZSTD_isError.restype = ctypes.c_uint
    lib.ZSTD_getErrorName.argtypes = [ctypes.c_size_t]
    lib.ZSTD_getErrorName.restype = ctypes.c_char_p
    lib.ZSTD_freeDStream.argtypes = [ctypes.c_void_p]
    lib.ZSTD_freeDStream.restype = ctypes.c_size_t
    return lib


def predecompress_blob(blob_path: Path) -> list[Path]:
    """Decompress <blob>.bin.zst into <blob>.bin.zst.raw/NNN + done, matching common.cuh."""
    raw_dir = Path(f"{blob_path}.raw")
    done_file = raw_dir / "done"
    if done_file.is_file():
        listed = [raw_dir / line.strip() for line in done_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        if listed and all(p.is_file() for p in listed):
            return listed

    lib = _load_libzstd()
    ds = lib.ZSTD_createDStream()
    if not ds:
        raise RuntimeError("ZSTD_createDStream failed")
    tmp_dir = Path(f"{raw_dir}.part.{os.getpid()}")
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    pending = bytearray()
    names: list[str] = []
    out_fh = None
    in_shard = 0

    def emit(flush_all: bool) -> None:
        nonlocal out_fh, in_shard
        at = 0
        mv = memoryview(pending)
        nbytes = len(pending)
        while nbytes - at >= 20:
            h0, h1, h2, h3, h4 = struct.unpack_from("<4iI", mv, at)
            rec_len = 20 + h0 + h1 + h2 + 4 * h3 + h4
            if nbytes - at < rec_len:
                break
            nm_start = at + 20 + h0
            nm = bytes(mv[nm_start : nm_start + h1])
            is_scale = nm.endswith(b"__q_scale")
            if out_fh is None or (in_shard > 0 and in_shard + rec_len > BLOB_SHARD and not is_scale):
                if out_fh is not None:
                    out_fh.close()
                fname = f"{len(names):03d}"
                names.append(fname)
                out_fh = open(tmp_dir / fname, "wb")
                in_shard = 0
            out_fh.write(mv[at : at + rec_len])
            in_shard += rec_len
            at += rec_len
        mv.release()
        if at:
            del pending[:at]
        if flush_all and pending:
            raise RuntimeError(f"{blob_path}: truncated trailing record ({len(pending)} bytes)")

    try:
        lib.ZSTD_initDStream(ds)
        out_buf = ctypes.create_string_buffer(4 << 20)
        out_ptr = ctypes.cast(out_buf, ctypes.c_void_p)
        last = 1
        with open(blob_path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                in_buf = ctypes.create_string_buffer(chunk, len(chunk))
                zi = _ZstdIn(ctypes.cast(in_buf, ctypes.c_void_p), len(chunk), 0)
                while zi.pos < zi.size:
                    zo = _ZstdOut(out_ptr, len(out_buf), 0)
                    last = lib.ZSTD_decompressStream(ds, ctypes.byref(zo), ctypes.byref(zi))
                    if lib.ZSTD_isError(last):
                        raise RuntimeError(f"{blob_path}: {lib.ZSTD_getErrorName(last).decode()}")
                    if zo.pos:
                        pending.extend(out_buf.raw[: zo.pos])
                        if len(pending) > (64 << 20):
                            emit(False)
        while last != 0:
            zi = _ZstdIn(None, 0, 0)
            zo = _ZstdOut(out_ptr, len(out_buf), 0)
            last = lib.ZSTD_decompressStream(ds, ctypes.byref(zo), ctypes.byref(zi))
            if lib.ZSTD_isError(last):
                raise RuntimeError(f"{blob_path}: {lib.ZSTD_getErrorName(last).decode()}")
            if zo.pos:
                pending.extend(out_buf.raw[: zo.pos])
            elif last != 0:
                break
        if last != 0:
            raise RuntimeError(f"{blob_path}: truncated zstd stream")
        emit(True)
        if out_fh is not None:
            out_fh.close()
            out_fh = None
        (tmp_dir / "done").write_text("\n".join(names) + "\n", encoding="utf-8")
        if raw_dir.exists():
            shutil.rmtree(raw_dir)
        tmp_dir.rename(raw_dir)
        return [raw_dir / n for n in names]
    except Exception:
        if out_fh is not None:
            out_fh.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    finally:
        lib.ZSTD_freeDStream(ds)


def predecompress_npz(npz_path: Path) -> Path:
    """Convert <model>.lm.npz into <model>.lm.npz.raw/000 + done, matching common.cuh."""
    import numpy as np

    raw_dir = Path(f"{npz_path}.raw")
    done_file = raw_dir / "done"
    shard_file = raw_dir / "000"
    if done_file.is_file() and shard_file.is_file():
        return shard_file

    tmp_dir = Path(f"{raw_dir}.part.{os.getpid()}")
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(npz_path, "r") as zf, open(tmp_dir / "000", "wb") as out_fh:
            for info in zf.infolist():
                if info.compress_type != zipfile.ZIP_STORED:
                    raise RuntimeError(f"{npz_path}: member {info.filename} is compressed")
                with zf.open(info, "r") as member:
                    arr = np.lib.format.read_array(member, allow_pickle=False)
                arr_c = np.ascontiguousarray(arr, dtype="<f4")
                key = info.filename[:-4] if info.filename.endswith(".npy") else info.filename
                scope = b"lm"
                key_b = key.encode("utf-8")
                dtype_b = b"float32"
                shape = [int(d) for d in arr_c.shape]
                payload = arr_c.tobytes(order="C")
                out_fh.write(struct.pack("<4iI", len(scope), len(key_b), len(dtype_b), len(shape), len(payload)))
                out_fh.write(scope)
                out_fh.write(key_b)
                out_fh.write(dtype_b)
                if shape:
                    out_fh.write(struct.pack(f"<{len(shape)}i", *shape))
                out_fh.write(payload)
        (tmp_dir / "done").write_text("000\n", encoding="utf-8")
        if raw_dir.exists():
            shutil.rmtree(raw_dir)
        tmp_dir.rename(raw_dir)
        return shard_file
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(f"{dest}.part")
    subprocess.run(
        ["curl", "-f", "-s", "-S", "-L", "--retry", "3", "--max-time", "3600", "-o", str(part), url],
        check=True,
    )
    part.replace(dest)


def stage_model(weights_root: Path, model_key: str, *, fetch: bool = True, fetch_weights_bin: str | None = None) -> dict[str, Any]:
    if model_key not in MODEL_SPECS:
        raise KeyError(f"Unknown colabfold-cuda model key: {model_key}")
    spec = MODEL_SPECS[model_key]
    dest_dir = weights_root / spec["subdir"]
    dest_dir.mkdir(parents=True, exist_ok=True)

    if spec.get("rfd4p_bundle"):
        manifest_path = dest_dir / "manifest.json"
        if fetch and not manifest_path.is_file():
            if fetch_weights_bin:
                subprocess.run([fetch_weights_bin, f"--weights-dir={weights_root}", "rfd4p"], check=True)
            else:
                _download(spec["url"] + "int8/manifest.json", dest_dir / "manifest.json.fetching")
                manifest = json.loads((dest_dir / "manifest.json.fetching").read_text(encoding="utf-8"))
                _download(spec["url"] + "config.json", dest_dir / "config.json")
                shards_dir = dest_dir / "shards"
                shards_dir.mkdir(parents=True, exist_ok=True)
                for shard in manifest.get("shards") or []:
                    fname = shard["file"]
                    target = shards_dir / fname
                    expected_bytes = shard.get("bytes")
                    if not target.is_file() or (expected_bytes is not None and target.stat().st_size != expected_bytes):
                        _download(spec["url"] + "int8/" + fname, target)
                (dest_dir / ".source").write_text(spec["url"], encoding="utf-8")
                (dest_dir / "manifest.json.fetching").replace(manifest_path)
        ready = manifest_path.is_file() and (dest_dir / "config.json").is_file()
        return {
            "model": model_key,
            "dir": str(dest_dir),
            "ready": ready,
            "license": spec["license"],
            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest() if manifest_path.is_file() else None,
        }

    blob_path = dest_dir / spec["blob"]
    source_path = dest_dir / ".source"
    if fetch and (not blob_path.is_file() or not source_path.is_file() or source_path.read_text(encoding="utf-8").strip() != spec["url"]):
        fw_alias = {"esmfold2_1": "ef2.1", "esmfold2_1_fast": "ef2.1-fast", "esmc": "ef2.1-fast"}.get(model_key, model_key)
        if fetch_weights_bin:
            subprocess.run([fetch_weights_bin, f"--weights-dir={weights_root}", fw_alias], check=True)
        else:
            _download(spec["url"], blob_path)
            if spec.get("companion"):
                _download(spec["companion_url"], dest_dir / spec["companion"])
            source_path.write_text(spec["url"], encoding="utf-8")

    shards: list[Path] = []
    if blob_path.is_file():
        shards = predecompress_blob(blob_path)
    companion_raw = None
    if spec.get("companion"):
        comp_path = dest_dir / spec["companion"]
        if fetch and not comp_path.is_file():
            _download(spec["companion_url"], comp_path)
        if comp_path.is_file():
            companion_raw = predecompress_npz(comp_path)

    ready = (
        blob_path.is_file()
        and (Path(f"{blob_path}.raw") / "done").is_file()
        and (not spec.get("companion") or (companion_raw is not None and companion_raw.is_file()))
    )
    return {
        "model": model_key,
        "dir": str(dest_dir),
        "blob": str(blob_path),
        "ready": ready,
        "raw_shards": len(shards),
        "companion_ready": companion_raw is not None if spec.get("companion") else None,
        "license": spec["license"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights-dir", type=Path, required=True)
    parser.add_argument("--models", nargs="+", default=list(MODEL_SPECS.keys()))
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--fetch-weights-bin", default=None)
    args = parser.parse_args(argv)

    results = {}
    all_ready = True
    for model_key in args.models:
        if args.verify_only:
            spec = MODEL_SPECS[model_key]
            dest_dir = args.weights_dir / spec["subdir"]
            if spec.get("rfd4p_bundle"):
                ready = (dest_dir / "manifest.json").is_file() and (dest_dir / "config.json").is_file()
            else:
                blob_path = dest_dir / spec["blob"]
                ready = blob_path.is_file() and (Path(f"{blob_path}.raw") / "done").is_file()
                if spec.get("companion"):
                    ready = ready and (Path(f"{dest_dir / spec['companion']}.raw") / "done").is_file()
            results[model_key] = {"dir": str(dest_dir), "ready": ready, "license": spec["license"]}
            all_ready = all_ready and ready
        else:
            info = stage_model(args.weights_dir, model_key, fetch=True, fetch_weights_bin=args.fetch_weights_bin)
            results[model_key] = info
            all_ready = all_ready and bool(info["ready"])

    payload = {
        "schema": "bms.colabfold_cuda.weights_readiness.v1",
        "weights_dir": str(args.weights_dir),
        "all_ready": all_ready,
        "models": results,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if all_ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
