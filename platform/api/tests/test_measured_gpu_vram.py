from types import SimpleNamespace

from services.conformational_mapping.submission import _target_reported_gpu_vram_mb
from services.remote_execution.contracts import effective_gpu_vram_mb, measured_gpu_vram_mb


COLAB_A100_HM = {
    "gpu_name": "A100",
    "gpu_vram_mb": 40960,  # Colab catalog default
    "machine_shape": "hm",
    "readiness": {"gpus": ["0, GPU-4cb1a9bb, NVIDIA A100-SXM4-80GB, 81920"]},
}


def test_probe_csv_rows_override_catalog_vram():
    assert measured_gpu_vram_mb(COLAB_A100_HM) == 81920
    assert effective_gpu_vram_mb(COLAB_A100_HM) == 81920
    assert _target_reported_gpu_vram_mb(SimpleNamespace(capabilities=COLAB_A100_HM)) == 81920


def test_dict_rows_and_multi_gpu_take_largest_card():
    caps = {"gpu_vram_mb": 1, "readiness": {"gpus": [
        {"memory_total_mb": 24576}, "1, GPU-1, NVIDIA L4, 23034"]}}
    assert effective_gpu_vram_mb(caps) == 24576


def test_unprobed_target_falls_back_to_catalog():
    caps = {"gpu_vram_mb": 40960}
    assert measured_gpu_vram_mb(caps) is None
    assert effective_gpu_vram_mb(caps) == 40960
    assert effective_gpu_vram_mb({"gpu_vram_mb": 40960, "readiness": {"gpus": ["garbage"]}}) == 40960
    assert effective_gpu_vram_mb(None) is None
