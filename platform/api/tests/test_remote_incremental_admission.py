"""Incremental accounting contracts; fake byte sizes, never model execution.

Cache states are the output of Cache.probe, not filename-existence heuristics.
The existing managed-runtime suite owns real copy/ENOSPC/boot fault injection.
"""
import errno
from types import SimpleNamespace

import pytest
from tools import bms_managed_runtime as managed

GiB = 1024 ** 3


def row(name='weights/model.bin', size=10 * GiB, digest='a' * 64, kind=None):
    value = dict(name=name, sha256=digest, size_bytes=size, mode=0o444)
    if kind is not None:
        value['kind'] = kind
    return value


def observe(rows, states):
    return {'artifacts': [dict({key: r[key] for key in ('name', 'sha256', 'size_bytes')}, state=s)
        for r, s in zip(rows, states, strict=True)]}


class Storage:
    def __init__(self, state='cache_hit'):
        self.state = state
        self.calls = []

    def probe(self, item):
        self.calls.append(item)
        return {**item, 'state': self.state}


def account(rows, installed, cached):
    storage = Storage(cached)
    additional = managed.incremental_admission_rows({'artifacts': rows}, observe(rows, installed), storage)
    return sum(r['size_bytes'] for r in additional), additional, storage


@pytest.mark.parametrize('cache_state,installed,expected', [
    ('missing', 'missing', 20),
    ('cache_hit', 'missing', 0),
    ('corrupt', 'missing', 20),
])
def test_weight_budget_matches_actual_upload_and_install(cache_state, installed, expected):
    total, _, _ = account([row()], [installed], cache_state)
    assert total == expected * GiB


def test_image_never_receives_a_managed_copy():
    assert account([row('containers/model.sif', kind='runtime_image')], ['missing'], 'missing')[0] == 20 * GiB
    assert account([row('containers/model.sif', kind='runtime_image')], ['missing'], 'cache_hit')[0] == 0


def test_deduplicate_uploads_and_distinct_link_destinations():
    total, _, storage = account([row('weights/a'), row('weights/b')], ['missing'] * 2, 'missing')
    assert total == 20 * GiB  # one upload + one CAS, two directory-only destinations
    assert len(storage.calls) == 1


def test_links_are_generated_metadata_not_cache_uploads():
    link = row('weights/link', size=6, kind='runtime_link')
    link.update(target='model', mode=0o777)
    total, _, storage = account([link], ['missing'], 'missing')
    assert total == 0  # link inode/directory entries are covered by metadata allowance
    assert storage.calls == []


def test_conflicting_content_sizes_are_refused_before_any_probe():
    storage = Storage()
    rows = [row('weights/a'), row('weights/b', size=1)]
    with pytest.raises(ValueError, match='conflicting_cache_object_sizes'):
        managed.incremental_admission_rows({'artifacts': rows}, observe(rows, ['missing'] * 2), storage)
    assert not storage.calls


def test_no_credit_from_mismatched_observation():
    rows = [row()]
    observed = observe(rows, ['verified'])
    observed['artifacts'][0]['sha256'] = 'b' * 64
    with pytest.raises(ValueError, match='admission_observation_mismatch'):
        managed.incremental_admission_rows({'artifacts': rows}, observed, Storage())


def test_uncertain_cache_does_not_receive_credit():
    class BadStorage:
        def probe(self, item):
            raise OSError('unreadable fixture')
    rows = [row()]
    with pytest.raises(OSError):
        managed.incremental_admission_rows({'artifacts': rows}, observe(rows, ['missing']), BadStorage())


def test_corrupt_shared_image_is_not_an_authorized_repair():
    with pytest.raises(ValueError, match='corrupt_shared_image'):
        account([row('containers/a.sif', kind='runtime_image')], ['corrupt'], 'corrupt')


def test_warm_retry_fits_when_cold_admission_does_not(monkeypatch):
    monkeypatch.setattr(managed.os, 'fstatvfs', lambda _: SimpleNamespace(
        f_frsize=4096, f_bsize=4096, f_bavail=20 * GiB // 4096))
    rows = [row()]
    _, cold, _ = account(rows, ['missing'], 'missing')
    _, warm, _ = account(rows, ['missing'], 'cache_hit')
    with pytest.raises(OSError) as caught:
        managed.check_space(123, {'artifacts': rows}, cold)
    assert caught.value.errno == errno.ENOSPC
    assert managed.check_space(123, {'artifacts': rows}, warm)['additional_copy_bytes'] == 0


def test_headroom_is_preserved_even_for_fully_installed_release(monkeypatch):
    monkeypatch.setattr(managed.os, 'fstatvfs', lambda _: SimpleNamespace(
        f_frsize=4096, f_bsize=4096, f_bavail=(GiB - 4096) // 4096))
    with pytest.raises(OSError):
        managed.check_space(123, {'artifacts': [row()]}, [])
