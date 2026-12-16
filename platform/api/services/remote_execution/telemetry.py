"""Lifespan-owned remote sampling. GETs and admission never initiate SSH."""
from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
import logging
import os
from pathlib import Path
import time
import uuid

from database import ExecutionTarget
from .transport import RemoteConnection, RemoteConnectionError, RemoteExecutionTimeout, run_remote

# SSH authentication/channel setup is independently bounded; measured managed
# handshake outliers exceed the probe budget. No reuse or freshness extension.
ESTABLISHMENT_SECONDS = 30.0
INTERVAL = 10.0
FRESH_SECONDS = 20.0
HISTORY_SECONDS = 3600
PROBE = Path(__file__).with_name('telemetry_probe.py').read_bytes()


def identity(target):
    return (target.id, target.host, target.port, target.username, target.remote_root,
            target.host_key_sha256, str(target.activated_at))


def derive(raw, previous):
    """Counter resets and first samples are unknown, never synthetic zero rates."""
    elapsed = raw['worker_time'] - previous['worker_time'] if previous else 0
    cpu = dict(raw.get('cpu', {}))
    cpu['utilization'] = None
    old_cpu = previous.get('cpu', {}) if previous else {}
    if elapsed > 0 and cpu.get('scope') == old_cpu.get('scope'):
        current, old = cpu.get('usage_seconds'), old_cpu.get('usage_seconds')
        cores = cpu.get('allocated_cores')
        if current is not None and old is not None and current >= old and cores:
            cpu['utilization'] = min(100, (current - old) / elapsed / cores * 100)
        elif cpu.get('host_total_ticks') is not None and old_cpu.get('host_total_ticks') is not None:
            total = cpu['host_total_ticks'] - old_cpu['host_total_ticks']
            idle = cpu['host_idle_ticks'] - old_cpu['host_idle_ticks']
            if total > 0 and 0 <= idle <= total:
                cpu['utilization'] = (total - idle) / total * 100
    network = []
    for name, counters in raw.get('network', {}).items():
        old = previous.get('network', {}).get(name, {}) if previous else {}
        rates = {}
        for direction in ('rx', 'tx'):
            key = direction + '_bytes'
            delta = counters[key] - old[key] if key in old else -1
            rates[direction + '_bytes_per_second'] = delta / elapsed if elapsed > 0 and delta >= 0 else None
        network.append({'interface': name, **rates})
    raw_pids = raw.get('pids') if isinstance(raw.get('pids'), dict) else None
    pids = None
    if raw_pids is not None:
        cur = raw_pids.get('current')
        lim = raw_pids.get('limit')
        ev_max = raw_pids.get('events_max')
        cur_i = int(cur) if isinstance(cur, (int, float)) and not isinstance(cur, bool) and cur >= 0 else None
        lim_i = int(lim) if isinstance(lim, (int, float)) and not isinstance(lim, bool) and lim > 0 else None
        ev_i = int(ev_max) if isinstance(ev_max, (int, float)) and not isinstance(ev_max, bool) and ev_max >= 0 else None
        pct = round(min(100.0, (cur_i / lim_i) * 100.0), 1) if (cur_i is not None and lim_i) else None
        pids = {
            'scope': raw_pids.get('scope') if isinstance(raw_pids.get('scope'), str) else None,
            'current': cur_i,
            'limit': lim_i,
            'events_max': ev_i,
            'percent': pct,
        }
    derived = {'cpu': cpu, 'ram': raw.get('ram', {}), 'disk': raw.get('disk', {}), 'network': network}
    if pids is not None:
        derived['pids'] = pids
    return derived


class RemoteTelemetry:
    def __init__(self, *, persist: bool = False):
        self.entries = {}
        self.epoch = uuid.uuid4().hex
        self.sequence = 0
        self._persist = persist
        self._snapshot_cache: tuple[str, int, int, int, dict] | None = None

    @staticmethod
    def _snapshot_path() -> Path:
        from paths import get_data_root
        return get_data_root() / "remote_telemetry_state.json"

    @staticmethod
    def _key_str(key: tuple) -> str:
        return json.dumps(list(key), separators=(",", ":"))

    def _write_snapshot(self) -> None:
        if not self._persist:
            return
        tmp: Path | None = None
        try:
            path = self._snapshot_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            now_mono = time.monotonic()
            now_wall = time.time()
            entries_payload = {}
            for key, entry in self.entries.items():
                history = entry.get("history")
                if not history:
                    continue
                serialized = []
                for item in history:
                    if len(item) == 4:
                        seq, _mono, wall_ts, sample = item
                    else:
                        seq, mono_ts, sample = item
                        wall_ts = now_wall - max(0.0, now_mono - float(mono_ts))
                    serialized.append([seq, wall_ts, sample])
                entries_payload[self._key_str(key)] = {
                    "epoch": entry.get("epoch", self.epoch),
                    "history": serialized,
                }
            payload = {
                "epoch": self.epoch,
                "sequence": self.sequence,
                "entries": entries_payload,
            }
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)
            self._snapshot_cache = None
        except (OSError, RuntimeError, ValueError, TypeError):
            logging.getLogger(__name__).warning("Failed to persist remote telemetry snapshot", exc_info=True)
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load_shared_entry(self, key: tuple) -> tuple[dict | None, int | None]:
        if not self._persist:
            return None, None
        try:
            path = self._snapshot_path()
            stat_result = path.stat()
            cache_sig = (str(path), stat_result.st_ino, stat_result.st_mtime_ns, stat_result.st_size)
            if self._snapshot_cache is not None and self._snapshot_cache[:4] == cache_sig:
                payload = self._snapshot_cache[4]
            else:
                payload = json.loads(path.read_text(encoding="utf-8"))
                self._snapshot_cache = (*cache_sig, payload)
            raw_entry = (payload.get("entries") or {}).get(self._key_str(key))
            if not isinstance(raw_entry, dict) or not raw_entry.get("history"):
                return None, None
            seq = int(payload.get("sequence", 0))
            history = deque(
                (int(item[0]), float(item[1]), item[2])
                for item in raw_entry["history"]
                if isinstance(item, list) and len(item) == 3
            )
            return {"epoch": raw_entry.get("epoch", payload.get("epoch", self.epoch)), "history": history}, seq
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None, None

    def read(self, target, since=None, *, include_history=True):
        from .targets import _target_response, telemetry_eligible
        base = {'source': 'active_remote', 'available': False, 'target': None, 'gpus': [],
                'history': [], 'cursor': f'{self.epoch}:{self.sequence}', 'reset': since is None,
                'sample_interval_seconds': INTERVAL, 'retention_seconds': HISTORY_SECONDS}
        if target is not None:
            provider = getattr(target, 'provider', None)
            if provider is not None:
                base['provider'] = str(provider)
        if target is None or not telemetry_eligible(target):
            return base
        base['target'] = _target_response(target).model_dump(mode='json')
        key = identity(target)
        entry = self.entries.get(key)
        shared_seq = None
        using_wall_clock = False
        if not entry or not entry['history']:
            entry, shared_seq = self._load_shared_entry(key)
            using_wall_clock = entry is not None
        if not entry or not entry['history']:
            return {**base, 'error': 'Waiting for background worker sample'}
        stream = entry.get('epoch', self.epoch)
        current_sequence = shared_seq if shared_seq is not None else self.sequence
        base['cursor'] = f'{stream}:{current_sequence}'
        now = time.time() if using_wall_clock else time.monotonic()
        self._prune(entry, now)
        if not entry['history']:
            return {**base, 'error': 'Remote telemetry has expired'}
        cursor = -1
        if since:
            try:
                epoch, value = since.split(':')
                if epoch == stream:
                    cursor = int(value)
            except (ValueError, TypeError):
                pass
        base['reset'] = cursor < 0 or cursor > current_sequence
        if base['reset']:
            cursor = -1
        latest = entry['history'][-1]
        latest_sample = latest[-1]
        latest_ts = latest[1]
        base.update(deepcopy(latest_sample))
        base['history'] = [deepcopy(item[-1]) for item in entry['history'] if item[0] > cursor] if include_history else []
        if latest_sample['available'] and now - latest_ts > FRESH_SECONDS:
            base.update(available=False, gpus=[], error='Remote telemetry is stale')
        return base

    @staticmethod
    def _prune(entry, now):
        while entry['history'] and now - entry['history'][0][1] > HISTORY_SECONDS:
            entry['history'].popleft()

    async def collect(self, target, entry):
        started = time.monotonic()
        sample = {'observed_at': datetime.now(timezone.utc).isoformat(), 'available': False, 'gpus': []}
        observed = started
        try:
            connection = RemoteConnection.from_target(target)
            # Initial collection plus three retries, only for command timeouts.
            # Publish once below; intermediate failures must not reset counters or
            # replace the last sample while other workers continue independently.
            retries = 0
            while True:
                attempt_started = time.monotonic()
                try:
                    response = await run_remote(
                        connection, ['python3', '-', connection.remote_root],
                        input_bytes=PROBE, timeout=15,
                        establishment_timeout=ESTABLISHMENT_SECONDS)
                    break
                except RemoteExecutionTimeout:
                    if retries == 3:
                        raise
                    retries += 1
            observed = getattr(response, "command_started", None)
            if observed is None:
                observed = attempt_started
            sample["observed_at"] = (datetime.fromisoformat(sample["observed_at"]) +
                                     timedelta(seconds=observed - started)).isoformat()
            if len(response.stdout.encode()) > 65536:
                raise ValueError('oversize telemetry')
            raw = json.loads(response.stdout)
            sample.update(derive(raw, entry.get('raw')))
            sample['gpus'] = [{**gpu, 'id': f'{target.id}:gpu:{gpu["index"]}',
                               'execution_target_id': target.id, 'controls': {'fan': False, 'power': False}}
                              for gpu in raw['gpus']]
            sample['gpu_processes'] = raw.get('gpu_processes', [])
            sample['resident_gpu_processes'] = raw.get('resident_gpu_processes', [])
            sample['available'] = bool(sample['gpus'])
            if not sample['available']:
                sample['error'] = 'Remote GPU readings unavailable'
            entry['raw'] = raw
            entry['failures'] = 0
            sample['payload_bytes'] = len(response.stdout.encode())
        except Exception as exc:
            observed = time.monotonic()
            entry['raw'] = None
            entry['failures'] += 1
            if isinstance(exc, RemoteConnectionError):
                sample['error'] = 'Remote SSH establishment failed or timed out'
            elif isinstance(exc, RemoteExecutionTimeout):
                sample['error'] = 'Remote telemetry execution timed out'
            else:
                sample['error'] = 'Remote collection failed or timed out'
                logging.getLogger(__name__).warning('Remote telemetry collection failed for target %s (%s)', target.id, type(exc).__name__)
        sample['collection_duration_ms'] = round((time.monotonic() - started) * 1000, 2)
        self.sequence += 1
        sample['sequence'] = self.sequence
        entry['history'].append((self.sequence, observed, sample))
        self._prune(entry, time.monotonic())
        self._write_snapshot()
        # Success: period is INTERVAL from collection START (collection time
        # is not added). Failures keep the backoff measured from completion.
        if entry['failures']:
            entry['due'] = time.monotonic() + min(60, INTERVAL * 2 ** min(entry['failures'], 3))
        else:
            entry['due'] = started + INTERVAL

    async def run(self, session_factory, stop):
        from .targets import telemetry_eligible, status_query, _status_row
        try:
            while not stop.is_set():
                try:
                    async with session_factory() as session:
                        targets = [_status_row(row) for row in (await session.execute(
                            status_query(include_observations=False).where(ExecutionTarget.active.is_(True)))).mappings()]
                        targets = [target for target in targets if telemetry_eligible(target)]
                        # Detached scalar snapshots; no full ORM JSON load or DB lock during SSH.
                    wanted = {identity(target) for target in targets}
                    wanted_ids = {str(target.id) for target in targets}
                    for key in list(self.entries):
                        if key not in wanted:
                            entry = self.entries.pop(key)
                            if entry.get('task'):
                                entry['task'].cancel()
                                await asyncio.gather(entry['task'], return_exceptions=True)
                            target_id_str = str(key[0])
                            if target_id_str.startswith('colab:') and target_id_str not in wanted_ids:
                                endpoint = target_id_str.removeprefix('colab:')
                                if endpoint:
                                    try:
                                        from .colab_proxy_bridge import colab_control_master
                                        await colab_control_master.close_master(endpoint)
                                    except Exception:
                                        logging.getLogger(__name__).warning(
                                            'Failed closing Colab ControlMaster for inactive target %s',
                                            target_id_str,
                                            exc_info=True,
                                        )
                    for target in targets:
                        key = identity(target)
                        entry = self.entries.setdefault(key, {'history': deque(maxlen=361), 'failures': 0, 'due': 0, 'epoch': uuid.uuid4().hex})
                        task = entry.get('task')
                        if (task is None or task.done()) and time.monotonic() >= entry['due']:
                            entry['task'] = asyncio.create_task(self.collect(target, entry))
                except Exception:
                    logging.getLogger(__name__).warning('Remote telemetry target refresh unavailable')
                try:
                    # Target status does not need a 1 s refresh: every pass reads
                    # all execution_targets rows. Five seconds keeps the console
                    # current without re-reading the table five times as often.
                    # Wake early for the next idle target's due time so the
                    # period is not rounded up to the next 5 s tick.
                    idle = [e['due'] - time.monotonic() for e in self.entries.values()
                            if e.get('task') is None or e['task'].done()]
                    wait = min(5.0, max(0.25, min(idle))) if idle else 5.0
                    await asyncio.wait_for(stop.wait(), timeout=wait)
                except asyncio.TimeoutError:
                    pass
        finally:
            tasks = [entry['task'] for entry in self.entries.values() if entry.get('task')]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.entries.clear()
            self._write_snapshot()


remote_telemetry = RemoteTelemetry(persist=True)
