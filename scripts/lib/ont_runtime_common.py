"""Shared runtime utilities for ONT raw-signal, Squigualiser, and Squigulator scripts."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Iterator, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

HEX64 = re.compile(r"^[0-9a-f]{64}$")
CSS_EXTERNAL_RESOURCE = re.compile(
    r"(?:@import\s+(?:url\()?|url\()\s*['\"]?(?:https?:)?//", re.IGNORECASE
)
RECOGNIZED_BASECALL_MODEL = re.compile(
    r"^(?:dna|rna)[A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9_.-]*$", re.IGNORECASE
)

OPAQUE_SANDBOX_CSP_CONTENT = (
    "default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; "
    "connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
)
OPAQUE_SANDBOX_CSP_META = (
    f'<meta http-equiv="Content-Security-Policy" content="{OPAQUE_SANDBOX_CSP_CONTENT}">'
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


sha = sha256_file


def canonical_json_bytes(value: Any, *, ensure_ascii: bool = False) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=ensure_ascii
    ).encode("utf-8")


def write_json(path: Path, value: Any, *, indent: int | None = 2) -> None:
    if indent is None:
        payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    else:
        payload = json.dumps(value, indent=indent, sort_keys=True).encode("utf-8") + b"\n"
    path.write_bytes(payload)


def bounded_binary_lines(handle: Any, *, max_line_bytes: int = 16 * 1024 * 1024) -> Iterator[bytes]:
    while line := handle.readline(max_line_bytes + 1):
        if len(line) > max_line_bytes or not line.endswith(b"\n"):
            raise ValueError("PAF record exceeds the bounded line policy")
        yield line


def basecall_model_matches_molecule(basecall_model_id: str, molecule_type: str) -> bool:
    if molecule_type not in {"dna", "rna"}:
        return False
    if not basecall_model_id or RECOGNIZED_BASECALL_MODEL.fullmatch(basecall_model_id) is None:
        return False
    lowered = basecall_model_id.lower()
    if molecule_type == "dna":
        return bool(re.match(r"^dna(?:_|\d)", lowered))
    return bool(re.match(r"^rna(?:_|\d)", lowered))


def kmer_length_for_chemistry(basecall_model_id: str | None, molecule_type: str) -> int:
    """Return the pore k-mer length for the basecalling chemistry (R9 DNA=6, R9 RNA=5, R10/RNA004=9)."""
    model = (basecall_model_id or "").lower()
    if molecule_type == "rna":
        if "rna002" in model or "r9" in model or "70bps" in model:
            return 5
        return 9
    if molecule_type == "dna":
        if "r9" in model:
            return 6
        return 9
    raise ValueError(f"unsupported molecule type: {molecule_type}")


def verify_path_under_root(path: Path, root: Path, *, label: str = "path") -> Path:
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError(f"{label} escaped the governed root")
    return resolved_path


class ActiveResourceAudit(HTMLParser):
    """Reject network-active markup while allowing inert URLs inside bundled JavaScript."""

    RESOURCE_ATTRIBUTES = {
        "script": ("src",),
        "link": ("href",),
        "img": ("src", "srcset"),
        "source": ("src", "srcset"),
        "video": ("src", "poster"),
        "audio": ("src",),
        "track": ("src",),
        "form": ("action",),
        "base": ("href",),
        "image": ("href", "xlink:href"),
        "use": ("href", "xlink:href"),
    }

    def __init__(self, *, ban_embedded_frames: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.violations: list[str] = []
        self._in_style = False
        self._ban_embedded_frames = ban_embedded_frames

    @staticmethod
    def _local_resource(value: str) -> bool:
        normalized = value.strip().lower()
        return not normalized or normalized.startswith(("data:", "blob:", "#"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        values = {name.lower(): value or "" for name, value in attrs}
        if lowered == "style":
            self._in_style = True
        if lowered in {"iframe", "object", "embed"}:
            if self._ban_embedded_frames:
                self.violations.append(lowered)
            else:
                attr = "data" if lowered == "object" else "src"
                val = values.get(attr)
                if val is not None and not self._local_resource(val):
                    self.violations.append(f"{lowered}[{attr}]")
        if lowered == "meta" and values.get("http-equiv", "").lower() == "refresh":
            self.violations.append("meta-refresh")
        for attribute in self.RESOURCE_ATTRIBUTES.get(lowered, ()):
            value = values.get(attribute)
            if value is not None and not self._local_resource(value):
                self.violations.append(f"{lowered}[{attribute}]")
        inline_style = values.get("style")
        if inline_style and CSS_EXTERNAL_RESOURCE.search(inline_style):
            self.violations.append(f"{lowered}[style]")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style and CSS_EXTERNAL_RESOURCE.search(data):
            self.violations.append("style-resource")


def run_bounded_command(
    command: list[str],
    *,
    timeout: float,
    log_limit_bytes: int,
    log_limit_message: str = "command combined log limit exceeded",
) -> subprocess.CompletedProcess[bytes]:
    """Run a subprocess with bounded incremental stdout/stderr consumption and process-group kill."""
    if timeout <= 0 or log_limit_bytes < 0:
        raise ValueError("command timeout and log budget must be valid")
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert process.stdout is not None and process.stderr is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    streams = {"stdout": bytearray(), "stderr": bytearray()}
    observed = 0
    deadline = time.monotonic() + timeout
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            for key, _mask in selector.select(min(remaining, 0.1)):
                chunk = os.read(key.fd, 64 * 1024)
                if not chunk:
                    selector.unregister(key.fileobj)
                    getattr(key.fileobj, "close")()
                    continue
                observed += len(chunk)
                if observed > log_limit_bytes:
                    raise RuntimeError(log_limit_message)
                streams[key.data].extend(chunk)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(command, timeout)
        returncode = process.wait(timeout=remaining)
    except BaseException:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if process.poll() is None:
            process.wait()
        raise
    finally:
        selector.close()
        for pipe in (process.stdout, process.stderr):
            if not pipe.closed:
                pipe.close()
    return subprocess.CompletedProcess(
        command,
        returncode,
        bytes(streams["stdout"]),
        bytes(streams["stderr"]),
    )


def downsample_minmax_envelope(
    signal_values: Sequence[float] | Any,
    max_samples: int,
) -> tuple[list[float], list[int], int]:
    """Peak-preserving min/max envelope downsampling without a 2x stride cliff.

    Returns ``(samples, sample_positions, effective_stride)``. When ``len(signal_values) <= max_samples``,
    returns all points verbatim with positions ``0..N-1`` and ``effective_stride=1``.
    Otherwise partitions ``[0, N)`` into ``bins = max(1, max_samples // 2)`` contiguous bins
    and emits each bin's argmin and argmax in chronological sample order.
    """
    if max_samples < 1:
        raise ValueError("max_samples must be >= 1")
    full_count = int(len(signal_values))
    if full_count == 0:
        return [], [], 1
    if full_count <= max_samples:
        return [float(v) for v in signal_values], list(range(full_count)), 1
    if max_samples == 1:
        return [float(signal_values[0])], [0], full_count

    bins = max(1, max_samples // 2)
    effective_stride = max(1, math.ceil(full_count / bins))
    samples: list[float] = []
    positions: list[int] = []

    try:
        import numpy as np
        arr = np.asarray(signal_values, dtype=np.float64)
        edges = np.linspace(0, full_count, bins + 1, dtype=np.int64)
        for b in range(bins):
            lo = int(edges[b])
            hi = int(edges[b + 1])
            if hi <= lo:
                continue
            chunk = arr[lo:hi]
            min_rel = int(np.argmin(chunk))
            max_rel = int(np.argmax(chunk))
            min_idx = lo + min_rel
            max_idx = lo + max_rel
            if min_idx == max_idx:
                samples.append(float(chunk[min_rel]))
                positions.append(min_idx)
            elif min_idx < max_idx:
                samples.append(float(chunk[min_rel]))
                positions.append(min_idx)
                samples.append(float(chunk[max_rel]))
                positions.append(max_idx)
            else:
                samples.append(float(chunk[max_rel]))
                positions.append(max_idx)
                samples.append(float(chunk[min_rel]))
                positions.append(min_idx)
        return samples[:max_samples], positions[:max_samples], effective_stride
    except ImportError:
        pass

    for b in range(bins):
        lo = (b * full_count) // bins
        hi = ((b + 1) * full_count) // bins
        if hi <= lo:
            continue
        min_idx = max_idx = lo
        min_val = max_val = float(signal_values[lo])
        for idx in range(lo + 1, hi):
            val = float(signal_values[idx])
            if val < min_val:
                min_val = val
                min_idx = idx
            if val > max_val:
                max_val = val
                max_idx = idx
        if min_idx == max_idx:
            samples.append(min_val)
            positions.append(min_idx)
        elif min_idx < max_idx:
            samples.append(min_val)
            positions.append(min_idx)
            samples.append(max_val)
            positions.append(max_idx)
        else:
            samples.append(max_val)
            positions.append(max_idx)
            samples.append(min_val)
            positions.append(min_idx)
    return samples[:max_samples], positions[:max_samples], effective_stride
