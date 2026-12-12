import asyncio
import subprocess
import sys
from types import SimpleNamespace

from routers import analytics
from services import gpu_stats


def test_collect_gpu_stats_shuts_down_nvml_on_exception(monkeypatch):
    shutdown_calls = []

    class FakeNVMLError(Exception):
        pass

    fake_pynvml = SimpleNamespace(
        NVMLError=FakeNVMLError,
        nvmlInit=lambda: None,
        nvmlDeviceGetCount=lambda: (_ for _ in ()).throw(RuntimeError('boom')),
        nvmlShutdown=lambda: shutdown_calls.append(True),
    )
    monkeypatch.setitem(sys.modules, 'pynvml', fake_pynvml)
    monkeypatch.setattr(gpu_stats, '_gpu_proxy_enabled', lambda: False)
    monkeypatch.setattr(
        subprocess,
        'run',
        lambda *a, **kw: (_ for _ in ()).throw(FileNotFoundError('nvidia-smi')),
    )

    gpus, err = gpu_stats._collect_gpu_stats()
    assert gpus == []
    assert err is not None
    assert shutdown_calls == [True]


def test_legacy_job_designs_omits_none_metrics_instead_of_coercing_to_zero(monkeypatch):
    design = SimpleNamespace(
        id='d-1',
        job_id='j-1',
        name='design-1',
        review_profile_id=None,
        plddt_overall=88.5,
        pae_overall=None,
        ptm=None,
        rmsd_binder=None,
        fampnn_psce=None,
        frustration_high_count=None,
        frustration_min_count=None,
        frustration_pct_high=None,
        maturation_interface_score=None,
        maturation_rmsd=None,
        maturation_delta_interface=None,
        maturation_selected_interface_score=None,
        maturation_selected_rmsd=None,
        maturation_nonselected_rmsd=None,
        ppiflow_objective_score=None,
        ppiflow_primary_loop_rmsd=None,
    )

    async def fake_load_designs(_session, _job_id, include_children=True):
        return [design]

    async def fake_owning_jobs(_session, _designs):
        return {}

    async def fake_bulk(_designs, _owners, _session):
        return {}

    monkeypatch.setattr(analytics, '_load_designs_for_job', fake_load_designs)
    monkeypatch.setattr(analytics, 'owning_jobs', fake_owning_jobs)
    monkeypatch.setattr(analytics, 'native_scalar_owner', lambda _owner: False)
    import services.scientific_analytics as sa
    monkeypatch.setattr(sa, 'bulk_scalar_projections', fake_bulk)

    points = asyncio.run(analytics.get_job_design_metrics('j-1', include_children=True, session=None))
    assert len(points) == 1
    assert points[0].metrics == {'plddt_overall': 88.5}
    assert 'pae_overall' not in points[0].metrics
    assert 'ptm' not in points[0].metrics
