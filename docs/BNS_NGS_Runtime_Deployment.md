# BioModStack Sequencing / MolBio Runtime Deployment

## Single Codebase & Optional `bms-sequencing` Module (BNS Fork Retirement)

Sequencing, Oxford Nanopore (ONT), and MolBio workflows ship as the optional
`bms-sequencing` module (`features.ngs_ont` / `BMS_FEATURE_NGS_ONT` /
`./start_ui.sh tools select ont`) inside the single BioModStack repository
(`test` / `main`). The separate `bns-plasmid-development-toolkit-test` fork is
retired: a sequencing-only deployment is a standard `bms.install.v1` install
profile (`install_profile.json`) with non-sequencing add-ons disabled:

```json
{
  "features": {
    "ngs_ont": true,
    "bioxp": false,
    "molecular_dynamics": false,
    "protein_compute": false,
    "stats": false
  }
}
```

Conversely, hosts that do not use sequencing can disable the module completely
(`BMS_FEATURE_NGS_ONT=0` or `features.ngs_ont: false`). When disabled:

- The API starts without importing `molbio_ngs_database`, sequencing routers,
  or ONT background workers, and skips sequencing-only SQLite startup schema
  attestations.
- Core platform routes (`/api/health`, `/api/projects`, `/api/sequences`,
  `/api/molbio`, `/api/designs`, `/api/jobs`) remain fully operational while
  `/api/ont*`, `/api/ngs*`, `/api/sequence-qc*`, `/api/molbio-ngs*`, and
  `/api/molbio/.../ngs-*` routes are not mounted.
- The frontend lazy-loads sequencing views only when `features.ngs_ont` is
  enabled and suppresses `/ngs-workup` API queries in the MolBio workspace.

## Four Portable Container Tiers

All third-party scientific runtimes are built or pulled outside the core API
image using portable `bms.tool-recipe.v2` recipes under `tools/recipes/`.
Machine-local image digests and host-specific filesystem paths are never
committed to Git.

| Tier | Recipe(s) | Image(s) / Provisioner | Purpose & Runtime Support |
| --- | --- | --- | --- |
| **Tier 1: Basecalling & BAM/Methylation** | `dorado` | `dorado.sif` (`apptainer/dorado.def`: CUDA 13.5 / Ubuntu 24.04, Dorado 2.1.2, modkit 0.6.4, samtools 1.25) | DNA/RNA basecalling, move tables, modified bases, alignment QC, and samtools inspection. Activated in `${BMS_RUNTIME_IMAGE_STORE}` (`BMS_NGS_RUNTIME_SIF`) and verified by active store digest without refusing locally rebuilt images against stale lock hashes. |
| **Tier 2: Raw Signal & Squiggle Suite** | `ont-signal-tools` | `biomodstack/bms-ont-raw-signal:1.5.0` (`blue-crab 0.6.0`, `slow5tools 1.5.0`, `pyslow5 1.5.0`, `pod5 0.3.49`) and `biomodstack/bms-ont-squiggle:0.7.0` (`Squigualiser 0.7.0`, comparison renderer, `Squigulator 0.5.0`, `bms-slow5-index`, `slow5tools`/`pyslow5 1.5.0`) | POD5 <-> SLOW5/BLOW5 conversion, indexed waveform retrieval, Squigualiser plots, and ideal-signal simulation. Runs under Docker, rootless Podman, or Apptainer/Singularity (`BMS_ONT_CONTAINER_RUNTIME=docker|podman|apptainer|singularity`) with `--network none` and no hardcoded `sha256:` pins. |
| **Tier 3: Plasmid Annotation & Workflows** | `bms-plannotate`, `ont-clone-validation`, `epi2me-*` (9 workflows) | `biomodstack/bms-plannotate:2.0.0` (`docker/bms-plannotate.Dockerfile` + external `${BMS_WEIGHTS}/plannotate`); `scripts/provision_wf_clone_runtime.py` and `scripts/provision_epi2me_runtime.py` | Keeps micromamba and BLAST/DIAMOND/Rfam databases out of `docker/api.Dockerfile`. Nextflow 25.10.0 and EPI2ME/clone-validation SIFs share one deduplicated hardlinked cache at `${BMS_CONTAINER_DIR}/ngs/shared_cache` with reference-counted `refs.json` garbage collection. |
| **Tier 4: Opt-in ONT Instrument Stack** | `ont-minknow` | `biomodstack/bms-ont-minknow:local` (`docker/ont-minknow/Dockerfile`, `compose.ont-instrument.yml`, `60-minknow-core-standalone.rules`) | Optional Ubuntu 22.04 container running `minknow-core-standalone`, `ont-dorado-server`, `certs-gend`, and loopback `bms_host_agent.py` via NVIDIA CDI (`nvidia.com/gpu=all`) and `/dev/bus/usb` passthrough. Only needed on hosts with a physical USB MinION/Mk1B/Mk1D/Flongle instrument. |

## Transactional Tool Lifecycle (`bms.tool-recipe.v2`)

Every sequencing runtime is managed through the unified installer engine
(`biomodstack_tools.py` / `./start_ui.sh tools` / `/api/tools/*`), which tracks
owned artifacts, `.image-store` bindings, script directories, and weights in
`${XDG_CONFIG_HOME:-$HOME/.config}/biomodstack/tools-v2/<tool>/manifest.json`:

```sh
# 1. Enable the sequencing module and inspect plan
./start_ui.sh tools select ont
./start_ui.sh tools plan dorado

# 2. Build / provision and verify with real container smoke checks
./start_ui.sh tools build dorado --accept-license ONT-PL-1.0
./start_ui.sh tools build ont-signal-tools
./start_ui.sh tools build bms-plannotate
./start_ui.sh tools build ont-clone-validation

# 3. Verify existing local artifacts (optionally adopting into tools-v2 manifest)
./start_ui.sh tools verify ont-signal-tools --adopt-local

# 4. Atomic stage -> smoke -> swap -> prune update
./start_ui.sh tools update ont-signal-tools
./start_ui.sh tools update dorado --skip-weights

# 5. Clean uninstall (unbinds .image-store / GCs unreferenced blobs; preserves weights by default)
./start_ui.sh tools remove dorado
./start_ui.sh tools remove dorado --purge-weights
./start_ui.sh tools remove epi2me-16s --purge-cache
```

- **Atomic updates (`tools update`)** build into a staging path or staging OCI
  tag, execute the recipe smoke checks against the staged artifact, swap only
  after smoke passes, and prune superseded `.image-store` objects or Docker
  image IDs. If smoke fails, the live image remains untouched.
- **Clean uninstall (`tools remove`)** removes only installer-owned files,
  unbinds `.image-store` lane selectors and GCs unreferenced objects, runs
  script `uninstall_argv` with shared-cache refcount decrement, preserves
  weights unless `--purge-weights` is passed (reporting reclaimable bytes),
  and refuses to remove `ont-minknow` while an active MinKNOW protocol run is
  reported by the host agent.
- **Container runtime selection:** Set `BMS_ONT_CONTAINER_RUNTIME` (or
  `BMS_CONTAINER_RUNTIME`) to `docker`, `podman`, `apptainer`, or `singularity`.
  To override a Tier 2/3/4 OCI tag, set `<ENV>_TAG` (for example
  `BMS_ONT_SQUIGUALISER_IMAGE_TAG`); the installer and API resolve the same
  variable.

## Opt-in Instrument Stack & Native Ubuntu MinKNOW Compatibility

`compose.core-runtime.yml` contains zero MinKNOW host mounts, zero USB device
rules, and defaults `BMS_ONT_MINKNOW_ENABLED=0`. Hosts with a physical ONT
instrument choose one of two supported deployments:

1. **Containerized Tier 4 stack (any Linux host with Docker/Podman + NVIDIA CDI):**
   - Install the udev rule `docker/ont-minknow/60-minknow-core-standalone.rules`
     into `/etc/udev/rules.d/` and reload udev (`udevadm control --reload-rules`).
   - Build the image via `./start_ui.sh tools build ont-minknow --accept-license ONT-PL-1.0`.
   - Start core + instrument together:
     ```sh
     BMS_ONT_MINKNOW_ENABLED=1 docker compose \
       -f compose.core-runtime.yml \
       -f compose.ont-instrument.yml up -d
     ```
2. **Native Ubuntu MinKNOW host (existing system MinKNOW packages):**
   - Keep MinKNOW installed natively on Ubuntu and run only the loopback host
     agent profile (`native-host-agent`):
     ```sh
     BMS_ONT_MINKNOW_ENABLED=1 docker compose \
       -f compose.core-runtime.yml \
       -f compose.ont-instrument.yml --profile native-host-agent up -d
     ```

In both modes, the API communicates exclusively over loopback HTTP
(`BMS_HOST_AGENT_URL`, default `http://127.0.0.1:18798`), and start receipts
are retained under `$XDG_STATE_HOME/biomodstack/ont-start-receipts.sqlite3`
(default `$HOME/.local/state/biomodstack/`) so polling recovers active run
bindings without issuing duplicate physical starts.

## Portability & Clean-Clone Verification

Every repository change is verified for host independence:

- Run `scripts/check_portability_paths.sh` to verify zero host-specific home
  directories, site mount points, tailnet addresses, or private scratch paths
  exist in tracked files.
- Run clean-clone smoke checks (`git clone --no-hardlinks`) under `env -i`
  with isolated `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, and `BMS_DATA` to
  confirm `./start_ui.sh discover --json` and `./start_ui.sh plan --runtime dev --json`
  succeed without mutating the source tree.

## Operational & Scientific Boundaries

- Build outputs, container images, model weights, pLannotate databases, and
  sequencing data stay outside Git under `${BMS_DATA}`, `${BMS_CONTAINER_DIR}`,
  and `${BMS_WEIGHTS}`.
- Scientific containers execute offline (`--network none`) without pulling
  unverified images at job runtime.
- Hosts without an NVIDIA GPU can run MolBio operations, raw-signal/squiggle
  analysis, FASTQ/BAM inspection, and MinKNOW acquisition while GPU-dependent
  Dorado basecalling remains explicitly gated on CUDA availability.
- Instrument acquisition is never started automatically by installation or
  verification commands.
