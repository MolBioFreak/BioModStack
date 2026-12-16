"""Read-only, stdlib-only worker snapshot; sent over the existing SSH transport."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def number(value):
    try:
        value = float(value)
        return value if 0 <= value < float('inf') else None
    except (ValueError, TypeError):
        return None


def process_identity(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return (int(fields[1]), int(fields[19])) if fields[0] not in {'Z', 'X'} else None
    except (OSError, ValueError, IndexError):
        return None


def gpu_processes(root):
    """Observe live descendants of an exact worker workflow; unknowns stay uncredited."""
    try:
        before = {int(path.name): process_identity(int(path.name))
                  for path in Path('/proc').iterdir() if path.name.isdigit()}
        boot = read('/proc/sys/kernel/random/boot_id')
        owners = []
        for attempt in (Path(root) / 'attempts').glob('*'):
            try:
                status = json.loads((attempt / 'status.json').read_bytes())
                envelope = json.loads((attempt / 'execution-envelope.json').read_bytes())
                pid = status.get('workflow_pid')
                identity = before.get(pid)
                if (boot and type(pid) is int and pid > 0
                        and status.get('boot_id') == boot and status.get('attempt_id') == attempt.name
                        and envelope.get('attempt_id') == attempt.name
                        and status.get('job_id') == envelope.get('job_id') and identity
                        and identity[1] == status.get('workflow_start_ticks')):
                    owners.append((attempt, status, envelope))
            except (OSError, ValueError, TypeError):
                continue
        if not owners:
            return []
        proc = subprocess.run(['nvidia-smi', '--query-compute-apps=gpu_uuid,pid,used_gpu_memory',
            '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=6, check=True)
        rows, seen = [], set()
        for line in proc.stdout.splitlines():
            cells = [cell.strip() for cell in line.split(',')]
            if len(cells) != 3 or not cells[1].isdigit() or number(cells[2]) is None:
                continue
            gpu, pid, used = cells[0], int(cells[1]), number(cells[2])
            if (gpu, pid) in seen:
                continue
            seen.add((gpu, pid))
            ancestors, current = set(), pid
            while current not in ancestors and before.get(current):
                if process_identity(current) != before[current]:
                    break
                ancestors.add(current)
                current = before[current][0]
            matches = [(attempt, status, envelope) for attempt, status, envelope in owners
                       if status['workflow_pid'] in ancestors]
            if len(matches) != 1:
                continue
            attempt, status, envelope = matches[0]
            if json.loads((attempt / 'status.json').read_bytes()) != status:
                continue
            rows.append(dict(gpu_uuid=gpu, pid=pid, memory_used_mb=used,
                job_id=status['job_id'], attempt_id=status['attempt_id'], boot_id=boot,
                execution_target_id=envelope['execution_target_id'], generation=status.get('generation', 0),
                continuation_lease_id=status.get('continuation_lease_id')))
        return rows
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return []


def resident_slot_activity(state):
    """In-flight client jobs on one resident slot, and seconds since its last job handoff."""
    import fcntl
    spool = Path(str(state.get('spool_dir') or ''))
    active = 0
    try:
        for entry in spool.iterdir():
            if entry.is_file() and entry.suffix == '.job' and entry.name != 'quit.job':
                active += 1
    except OSError:
        pass
    try:
        children = list((spool / 'jobs').iterdir())
    except OSError:
        children = []
    for child in children:
        lock = child / '.active.lock'
        if not lock.is_file():
            continue
        try:
            with lock.open('r+b') as handle:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    active += 1  # a client holds it: a fold is handed off or folding
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            continue
    last = number(state.get('last_activity_epoch')) or 0.0
    try:
        raw = (spool / '.last_activity').read_text().strip()
        last = max(last, float(raw) if raw else (spool / '.last_activity').stat().st_mtime)
    except (OSError, ValueError):
        pass
    return active, (round(max(0.0, time.time() - last), 1) if last > 0 else None)


def resident_gpu_processes(root):
    """Observe live GPU descendants of BMS resident `cf-* --serve` daemons."""
    try:
        pool_root = Path(root) / 'resident-serve'
        if not pool_root.is_dir():
            return []
        before = {int(path.name): process_identity(int(path.name))
                  for path in Path('/proc').iterdir() if path.name.isdigit()}
        owners = []
        for sdir in pool_root.iterdir():
            sp = sdir / 'state.json'
            if not sp.is_file():
                continue
            try:
                state = json.loads(sp.read_bytes())
                pid = state.get('pid')
                ticks = state.get('start_ticks')
                identity = before.get(pid) if type(pid) is int and pid > 0 else None
                if identity and (ticks is None or identity[1] == ticks):
                    owners.append((state, pid))
            except (OSError, ValueError, TypeError):
                continue
        if not owners:
            return []
        proc = subprocess.run(['nvidia-smi', '--query-compute-apps=gpu_uuid,pid,used_gpu_memory',
            '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=6, check=True)
        rows, seen = [], set()
        for line in proc.stdout.splitlines():
            cells = [cell.strip() for cell in line.split(',')]
            if len(cells) != 3 or not cells[1].isdigit() or number(cells[2]) is None:
                continue
            gpu, pid, used = cells[0], int(cells[1]), number(cells[2])
            if (gpu, pid) in seen:
                continue
            seen.add((gpu, pid))
            ancestors, current = set(), pid
            while current not in ancestors and before.get(current):
                if process_identity(current) != before[current]:
                    break
                ancestors.add(current)
                current = before[current][0]
            matches = [state for state, owner_pid in owners if owner_pid in ancestors]
            if len(matches) != 1:
                continue
            state = matches[0]
            spec = state.get('spec') if isinstance(state.get('spec'), dict) else {}
            active_jobs, idle_seconds = resident_slot_activity(state)
            rows.append(dict(
                gpu_uuid=gpu,
                pid=pid,
                memory_used_mb=used,
                pool_key=state.get('pool_key'),
                family=spec.get('family'),
                gpu_id=spec.get('gpu_id'),
                slot_index=spec.get('slot_index', 0),
                active_jobs=active_jobs,
                idle_seconds=idle_seconds,
            ))
        return rows
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return []


def snapshot(root):
    result = {'worker_time': time.monotonic(), 'gpus': [], 'cpu': {}, 'ram': {}, 'disk': {}, 'network': {}, 'pids': {}}
    query = 'index,uuid,name,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw,power.limit'
    try:
        proc = subprocess.run(['nvidia-smi', '--query-gpu=' + query, '--format=csv,noheader,nounits'],
                              capture_output=True, text=True, timeout=6, check=True)
        for line in proc.stdout.splitlines()[:64]:
            cells = [s.strip() for s in line.split(',')]
            if len(cells) == 9 and cells[0].isdigit():
                # power.limit is display scale only; "[N/A]" parses to None.
                result['gpus'].append(dict(index=int(cells[0]), uuid=cells[1][:100], name=cells[2][:160],
                    memory_total_mb=number(cells[3]), memory_used_mb=number(cells[4]),
                    utilization=number(cells[5]), temperature=number(cells[6]), power_draw_w=number(cells[7]),
                    power_limit_w=number(cells[8])))
    except (OSError, subprocess.SubprocessError):
        pass
    result['gpu_processes'] = gpu_processes(root)
    result['resident_gpu_processes'] = resident_gpu_processes(root)
    # Measure the worker envelope, NOT the transient SSH session cgroup:
    # jobs run under different sessions. A VM uses host counters; a private
    # container cgroup namespace exposes its workload envelope at the mount root.
    cg = Path('/sys/fs/cgroup')
    v2 = (cg / 'cgroup.controllers').exists() and (cg / 'memory.max').exists()
    allocation = len(os.sched_getaffinity(0))
    quota = read(cg / 'cpu.max') if v2 else None
    if quota:
        parts = quota.split()
        if len(parts) == 2 and number(parts[0]) is not None and number(parts[1]):
            allocation = min(allocation, float(parts[0]) / float(parts[1]))
    cpu = {'allocated_cores': allocation, 'scope': 'cgroup' if v2 else 'host', 'usage_seconds': None}
    stats = read(cg / 'cpu.stat') if v2 else None
    if stats:
        entries = {parts[0]: parts[1] for line in stats.splitlines() if len(parts := line.split()) == 2}
        usage = number(entries.get('usage_usec'))
        cpu['usage_seconds'] = usage / 1e6 if usage is not None else None
    else:
        stat = read('/proc/stat')
        if stat:
            ticks = [int(v) for v in stat.splitlines()[0].split()[1:9]]
            cpu['host_total_ticks'] = sum(ticks)
            cpu['host_idle_ticks'] = ticks[3] + ticks[4]
    result['cpu'] = cpu
    mem = read('/proc/meminfo') or ''
    mem = {line.split(':')[0]: int(line.split()[1]) * 1024 for line in mem.splitlines() if ':' in line and len(line.split()) >= 2}
    limit = number(read(cg / 'memory.max')) if v2 else None
    used = number(read(cg / 'memory.current')) if v2 else None
    ram_scope = 'cgroup' if v2 and used is not None else 'host'
    if v2 and used is not None:
        # Subtract reclaimable file page cache (active_file + inactive_file) so staging
        # or verifying SIFs/weights does not trigger false cgroup RAM exhaustion.
        mem_stat_raw = read(cg / 'memory.stat') or ''
        mem_stat = {parts[0]: number(parts[1]) for line in mem_stat_raw.splitlines() if len(parts := line.split()) == 2}
        reclaimable = (mem_stat.get('active_file') or 0.0) + (mem_stat.get('inactive_file') or 0.0)
        used = max(0.0, used - reclaimable)
    elif not v2:
        cg1_mem = cg / 'memory'
        cg1_limit = number(read(cg1_mem / 'memory.limit_in_bytes'))
        cg1_used = number(read(cg1_mem / 'memory.usage_in_bytes'))
        host_total = mem.get('MemTotal')
        if cg1_limit is not None and cg1_used is not None and (host_total is None or cg1_limit < host_total):
            cg1_stat_raw = read(cg1_mem / 'memory.stat') or ''
            cg1_stat = {parts[0]: number(parts[1]) for line in cg1_stat_raw.splitlines() if len(parts := line.split()) == 2}
            reclaimable = cg1_stat.get('total_inactive_file') or cg1_stat.get('inactive_file') or 0.0
            limit = cg1_limit
            used = max(0.0, cg1_used - reclaimable)
            ram_scope = 'cgroup'
    result['ram'] = {'scope': ram_scope,
                     'limit_bytes': min(limit, mem['MemTotal']) if limit is not None and 'MemTotal' in mem else (limit if limit is not None else mem.get('MemTotal')),
                     'used_bytes': used if used is not None else
                         mem.get('MemTotal', 0) - mem.get('MemAvailable', 0) if 'MemAvailable' in mem else None}
    def read_pids():
        def parse_int(raw):
            if raw is None or raw == 'max':
                return None
            val = number(raw)
            return int(val) if val is not None else None
        def parse_events_max(raw):
            if not raw:
                return None
            for line in raw.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0] == 'max':
                    return parse_int(parts[1])
            return None
        cur_raw = read(cg / 'pids.current')
        max_raw = read(cg / 'pids.max')
        if cur_raw is not None or max_raw is not None:
            return {
                'scope': 'cgroup',
                'current': parse_int(cur_raw),
                'limit': parse_int(max_raw),
                'events_max': parse_events_max(read(cg / 'pids.events')),
            }
        cg1_pids = cg / 'pids'
        cur_raw = read(cg1_pids / 'pids.current')
        max_raw = read(cg1_pids / 'pids.max')
        if cur_raw is not None or max_raw is not None:
            return {
                'scope': 'cgroup',
                'current': parse_int(cur_raw),
                'limit': parse_int(max_raw),
                'events_max': parse_events_max(read(cg1_pids / 'pids.events')),
            }
        return {'scope': 'unavailable', 'current': None, 'limit': None, 'events_max': None}
    result['pids'] = read_pids()
    try:
        disk = shutil.disk_usage(root)
        result['disk'] = {'path': root, 'total_bytes': disk.total, 'free_bytes': disk.free}
    except OSError:
        pass
    try:
        if os.path.isdir('/dev/shm'):
            shm = shutil.disk_usage('/dev/shm')
            result['shm'] = {'path': '/dev/shm', 'total_bytes': shm.total, 'free_bytes': shm.free}
    except OSError:
        pass
    if len(result.get('gpus') or []) > 1:
        try:
            topo = subprocess.run(['nvidia-smi', 'topo', '-p2p', 'r'], capture_output=True, text=True, timeout=3, check=False)
            if topo.returncode == 0 and topo.stdout.strip():
                result['gpu_p2p_read_matrix'] = topo.stdout.strip()[:2048]
        except Exception:
            pass
    net = read('/proc/net/dev') or ''
    for line in net.splitlines()[2:66]:
        name, counters = line.split(':', 1)
        name = name.strip()
        if name == 'lo':
            continue
        fields = counters.split()
        result['network'][name] = {'rx_bytes': int(fields[0]), 'tx_bytes': int(fields[8])}
    return result


if __name__ == '__main__':
    print(json.dumps(snapshot(sys.argv[1]), separators=(',', ':'), allow_nan=False))
