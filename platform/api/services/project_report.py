"""Per-request Toolkit lineage for composite protein reports. No additional store."""
from __future__ import annotations

import asyncio
import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from weakref import WeakValueDictionary

from services.stats_toolkit_client import StatsToolkitNotFoundError


@dataclass
class ReportContext:
    children: dict = field(default_factory=dict)
    reusable: dict = field(default_factory=dict)
    label_support: dict[str, bool] = field(default_factory=dict)
    errors: list = field(default_factory=list)


current: ContextVar[ReportContext | None] = ContextVar("protein_report", default=None)
_locks = WeakValueDictionary()


def report_scope(fn):
    @wraps(fn)
    async def run(session, req, *args, **kwargs):
        key = (asyncio.get_running_loop(), fn.__name__, hashlib.sha256(req.model_dump_json().encode()).digest())
        lock = _locks.setdefault(key, asyncio.Lock())
        async with lock:
            token = current.set(ReportContext())
            try:
                return await fn(session, req, *args, **kwargs)
            finally:
                current.reset(token)
    return run


async def invoke_child(client, workspace, tool, inputs):
    context = current.get()
    if tool in {'inference.paired_t','inference.wilcoxon_signed_rank'} and 'before_label' in inputs:
        # Older Toolkits reject unknown input fields. Resolve once per report, never resubmit.
        support = context.label_support if context else {}
        probe = getattr(client,'supports_condition_labels',None)
        if tool not in support:
            support[tool] = bool(probe and await asyncio.to_thread(probe,tool))
        cleaned = {k: str(inputs.get(k, '')).strip() for k in ('before_label', 'after_label')}
        if support[tool] and all(0 < len(v) <= 255 for v in cleaned.values()):
            inputs = {**inputs, **cleaned}
        else:
            inputs = {k: v for k, v in inputs.items() if k not in ('before_label', 'after_label')}
    runner = getattr(client, "run_tool_with_parquet_overflow", None) or client.run_tool
    if context is None:
        return await asyncio.to_thread(runner, workspace, tool, inputs)
    signature = hashlib.sha256(json.dumps([workspace, tool, inputs], sort_keys=True, default=str).encode()).hexdigest()
    previous = context.reusable.get(signature)
    if previous and previous.get("run_id") and hasattr(client, "read_run_outputs"):
        try:
            result = await asyncio.to_thread(client.read_run_outputs, previous["run_id"])
        except StatsToolkitNotFoundError:
            pass
        else:
            context.children[signature] = previous
            return previous, result
    try:
        ref, result = await asyncio.to_thread(runner, workspace, tool, inputs)
    except Exception:
        context.errors.append(tool)
        raise
    context.children[signature] = {key:ref.get(key) for key in ("run_id", "tool_version", "workspace_id", "tool_id")}
    return ref, result
