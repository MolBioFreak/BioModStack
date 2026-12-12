# OpenDDE v2 Integration Reference

Concise technical reference for BioModStack's native OpenDDE v2 integration across local workstations, Vast.ai (Apptainer), and Google Colab (udocker).

## 1. Strictly v2-Only Policy & Pinned Coordinates

BioModStack supports **OpenDDE v2 exclusively**. Any reference to `opendde_v1`, `opendde_v1.pt`, or other non-v2 checkpoints is rejected fail-closed across configuration, chemistry compilation, conformational mapping, remote bundling, and runtime attestation.

- **Upstream OpenDDE code**: `aurekaresearch/OpenDDE` tag `v2.0.0`, commit `19bd569566c62e19879f1fd7cf77b55490336b69`
- **Upstream OpenDDE-Kernel**: `aurekaresearch/OpenDDE-Kernel` tag `v1.0.0`, commit `badbf50812aabb98b92ad6efd80d4df21275a0b3fce3a18cc5b24ff0c9c68b2f`
- **Hugging Face weights & common assets**: `aurekaresearch/OpenDDE` revision `e37b53cd1a703bb96a51daa48981126721768369`
  - `weights/opendde/checkpoint/opendde_v2.pt` (SHA-256 `7befb64c6007abc3c76bad105e9bb9ab44130eab937e82b85d4f65d4662fe492`): structure prediction (`predict`, `complex`), conformational mapping (`opendde_v2_ensemble`), constraints/TFG guidance, and structure validation (`BatchOpenDDEValidation`).
  - `weights/opendde/checkpoint/opendde_v2_co.pt` (SHA-256 `230f9e30e3075ab31d8ccc8fabc27042b78f82d4c58202d435ddd5681c82c27d`): masked de novo binder and region backbone design (`OpenDDEDesignBackbone`).
  - `weights/opendde/common/`: `components.cif`, `components.cif.rdkit_mol.pkl`, `obsolete_to_successor.json`, `release_date_cache.json` (kept strictly separate from `weights/protenix/common/`).

## 2. Licensing Boundary

| Component | License | Operational Notes |
| --- | --- | --- |
| OpenDDE code, tooling, `opendde-kernel`, BMS wrappers & docs | **Apache-2.0** | Standard permissive code license. |
| `opendde_v2.pt` and `opendde_v2_co.pt` weights | **OpenDDE-v2 Community License** (`LICENSE-OpenDDE-v2.md`) | Free for internal R&D, fine-tuning, and commercial drug discovery/commercialization with no license fees or drug royalties. |

- **External Model Services restriction**: Hosting public web servers/APIs or commissioned third-party modeling/design services requires a prior written agreement with Aureka. BioModStack therefore keeps `opendde` excluded from public guest surfaces and records `opendde_v2` / `OpenDDE-v2 Community License` provenance automatically on run and project records.

## 3. Container & Weight Layout

- **Container image**: `opendde.sif` built from `apptainer/opendde.def` (CUDA 13.0 / PyTorch 2.12 / Python 3.13 / `opendde-kernel==1.0.0`, with immutable `/opt/opendde/BUILD_PROVENANCE.json` baked at build time).
  - Managed image selector: `IMAGE_SELECTORS['opendde.sif'] = ('opendde_container_path', 'BMS_OPENDDE_CONTAINER_PATH')` (fallback `BMS_SELECTED_IMAGE_OPENDDE_SIF` or `${params.container_dir}/opendde.sif`).
- **Immutable shared weights root**: mounted read-only at `/opendde_weights` via `weightBind(params.opendde_weights, "/opendde_weights")`:
  ```text
  weights/opendde/
    checkpoint/opendde_v2.pt
    checkpoint/opendde_v2_co.pt
    common/components.cif
    common/components.cif.rdkit_mol.pkl
    common/obsolete_to_successor.json
    common/release_date_cache.json
  ```
- **Task-local writable cache**: `scripts/run_opendde_inference.py` redirects `TRITON_CACHE_DIR`, `OPEN_DDE_KERNEL_CACHE_DIR`, `TORCH_EXTENSIONS_DIR`, and `XDG_CACHE_HOME` into task-local `$PWD/.opendde_cache` so execution never writes into `/opendde_weights` or `$HOME`.
- **No local MSA database mounts**: `withLabel: OpenDDE` never mounts `params.msa_local_db`.

## 4. Dual Vast.ai (Apptainer) & Google Colab (udocker) Parity

| Capability | Vast.ai (Apptainer) | Google Colab (udocker) |
| --- | --- | --- |
| Container backend | `BMS_CONTAINER_BACKEND=apptainer` | `BMS_CONTAINER_BACKEND=udocker` (`singularity` CLI bridge via `bms-container`) |
| Shared weights contract | Read-only bind `/opendde_weights:ro` from worker CAS | `BMS_SHARED_WEIGHTS_MODE=cow` mandatory; per-task COW private view filtered by `.bms-task-weights` |
| Single-GPU (`opendde_cp_size=1`) | Supported | Supported (T4/L4/G4/A100/H100 1-GPU runtimes) |
| Multi-GPU CP (`opendde_cp_size=2..8`) | Supported when target `gpu_count >= cp_size` | Rejected cleanly by `selected_plan_target_resources` (`required_gpus > gpu_count`) |
| MSA handoff | Controller-prepared Neurosnap / ColabFold A3M only | Controller-prepared Neurosnap / ColabFold A3M only |
| Templates / RNA MSA / Local MSA DB | Forbidden (`use_template=false`, `use_rna_msa=false`, no `msa_local_db`) | Forbidden (`use_template=false`, `use_rna_msa=false`, no `msa_local_db`) |

### Generated `component-resources.config` Translation

`scripts/lib/component_adapter.py` renders per-attempt Nextflow configuration for both backends:
- **Apptainer (Vast)**: keeps `apptainer.enabled = true`, exports `apptainer.envWhitelist`, binds the attempt root, and writes `.bms-task-weights` with only the selected OpenDDE v2 weight members.
- **udocker (Colab)**: emits `apptainer.enabled = false`, `singularity.enabled = true`, `singularity.autoMounts = true`, `singularity.ociAutoPull = false`, `singularity.envWhitelist`, and `singularity.runOptions` binds while preserving `BMS_SHARED_WEIGHTS_MODE=cow`.
- **Multi-GPU CP**: when `effective_gpu_count > 1` for an OpenDDE component, emits `maxForks = 1` and `ext.gpu_ids = '<gpu0>,<gpu1>,...'` inside `withName: <ProcessName>`.

### Hugging Face Bulk Asset Delivery & Preloading

OpenDDE uses BMS's standard controller-only HF delivery broker (`services/remote_execution/hf_assets.py`, `cache.py`, `preloading.py`, `managed_inventory.py`):
- `opendde.sif` mirrors as `sha256/<sha256>/image.sif` into the shared runtime-image store (`role='image'`).
- `weights/opendde/checkpoint/opendde_v2.pt` and `weights/opendde/checkpoint/opendde_v2_co.pt` (>= 8 MiB) mirror as content-addressed `sha256/<sha256>/artifact` objects (`role='weights'`).
- Small companions under `weights/opendde/common/*` travel via batched SSH transfer or an operator-declared `BMS_HF_WEIGHT_ARCHIVE` packed archive (`index.json` schema `bms.named-assets.v1`).
- Both `ProvisionSelection(kind='model', model_id='opendde')` and workflow-level preloading resolve only v2 dependencies; v1 weight entries are rejected before bundling.

## 5. Multi-GPU Context Parallelism (`cp_size=2..8`)

1. **Validation**: `opendde_cp_size` must be an integer in `1..8`. Multi-GPU CP (`cp_size > 1`) requires `OPENDDE_KERNEL != 0` (`opendde_kernel_mode != '0'`).
2. **Capacity & Claims**: `selected_plan_target_resources()` (`platform/api/services/remote_execution/targets.py`) projects `required_gpus = max(declared_gpu_count, opendde_cp_size)` for OpenDDE components and rejects targets where `required_gpus > target.capabilities['gpu_count']` (e.g., 1-GPU Colab) or `len(assigned_gpu_ids) < required_gpus`.
3. **GPU Visibility Plumbing**:
   - `bundle.py` sets `CUDA_VISIBLE_DEVICES=<gpu_csv>`, `BMS_OPENDDE_GPU_IDS=<gpu_csv>`, and `--opendde_gpu_ids <gpu_csv>` when multiple GPUs are assigned.
   - `component_adapter.py` emits `maxForks = 1` and `ext.gpu_ids = '<gpu_csv>'`.
   - `nextflow.config` resolves `ext.gpu_ids` via `resolveOpenDDEGpuIds()` in both `withLabel: OpenDDE`, `withName: CanonicalOpenDDEEnsemble`, and the workstation `withLabel: gpu` closure so `gpuPrefix(gpuIds)` exposes all assigned GPUs via `--nv --env CUDA_DEVICE_ORDER=PCI_BUS_ID --env CUDA_VISIBLE_DEVICES=<gpu_csv>`.
4. **In-Container Launch**: `scripts/run_opendde_inference.py` invokes `torchrun --standalone --nproc-per-node=<cp_size> -m runner.batch_inference ...` when `cp_size > 1` (and single-process Python when `cp_size == 1`).

## 6. Controller-Prepared MSA Handoff

- Protein MSA preparation runs exclusively on the controller via `platform/api/services/model_msa_handoff.py` and `scripts/prepare_opendde_msa.py` using Neurosnap or ColabFold APIs and the shared MSA cache.
- `bundle.py` validates `opendde_prepared_msa_dir` (symlink-free absolute path under managed inputs, regular `msa-inputs.json`, optional SHA-256 digest match) and stages it alongside any declared complex/constraint JSONs (`complex_json_path`, `opendde_complex_components_file`, `opendde_distance_constraint_file`, `opendde_tfg_constraint_file`) and their nested references.
- Remote bundling rejects `opendde_msa_backend=local`, `msa_provider=local`, `opendde_use_template=true`, `opendde_use_rna_msa=true`, and missing `opendde_prepared_msa_dir` whenever protein MSA search is enabled (except Conformational Mapping, which stages MSAs through `cm_request_path`, and generated-MSA validator/design workflows that use the controller callback).

## 7. BMS Stats Toolkit Centralization

- All inferential statistics, correlations, hypothesis tests, bootstrap confidence intervals, and ensemble/cohort statistical summaries across OpenDDE workflows MUST route exclusively through `platform/api/services/stats_toolkit.py` (`stats_toolkit.sif`).
- Bespoke statistical helpers (`scipy.stats`, `statsmodels`, local fallback stats) are forbidden in OpenDDE API services, workflows, and frontend code.
- Remote worker inference/chemistry/preparation scripts (`scripts/run_opendde_inference.py`, `scripts/opendde_chemistry.py`, `scripts/prepare_opendde_msa.py`, `scripts/attest_opendde_runtime.py`) perform pure inference, chemistry formatting, and attestation only and MUST NEVER call `_stats_toolkit_rpc`.
