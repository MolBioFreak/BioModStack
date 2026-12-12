# BioModStack Molecular Dynamics Suite

## Status and scope

BioModStack provides a reproducible, restartable, provenance-bearing molecular dynamics workflow backed by **GROMACS 2026.2 (CUDA)**, two dedicated **Constant-pH MD (CpHMD)** GROMACS CUDA runtimes (`gromacs-constantph-phbuilder` PME and `gromacs-fmm-constantph` FMM + PLUMED), **AmberTools 26.0 + ParmEd 4.3.1 + PROPKA 3.5.1 / PDB2PQR 3.8.0** (for static-pH protonation and nucleic-acid / mixed topologies), **MDAnalysis**, and the BioModStack **Stats Toolkit**.

Supported guided chemistry profiles (`platform/api/config/md_chemistry_profiles/`):

| Profile ID | Scope | Force Field & Water | Preparation Owner |
|---|---|---|---|
| `amber_ff19sb_opc_protein_v1` | Standard proteins (optional static PROPKA pH) | Native GROMACS 2026.2 `amber19sb.ff` + `opc` (`tip4p.gro`) | GROMACS 2026.2 (`pdb2gmx` + `solvate` + `genion`; `md-preparation-v2.sif` PROPKA/PDB2PQR when `ph` is set) |
| `amber_ff19sb_ol15_opc_protein_dna_v1` | Protein–DNA complexes (optional static PROPKA pH) | AmberTools 26.0 `ff19SB` + `DNA.OL15` + `OPC` via ParmEd 4.3.1 | AmberTools (`md-preparation-v2.sif`, optional PROPKA/PDB2PQR) + single-point GROMACS energy parity gate |
| `gmx_amber99sb_ildn_tip3p_smoke_v1` | Fast smoke validation (optional static PROPKA pH) | Native GROMACS `amber99sb-ildn.ff` + `tip3p` | GROMACS 2026.2 (`md-preparation-v2.sif` PROPKA/PDB2PQR when `ph` is set) |
| `cphmd_phbuilder_charmm36m_tip3p_v1` | Constant-pH proteins (PME λ-dynamics) | `charmm36m` (`charmm36-mar2019-cphmd.ff`) + `tip3p` | `cphmd_phbuilder` (`gromacs-constantph-phbuilder.sif` + `phbuilder`) |
| `cphmd_phbuilder_amber14sb_tip3p_v1` | Constant-pH proteins (PME λ-dynamics) | `amber14sb` (`amber14sb_mod.ff`) + `tip3p` | `cphmd_phbuilder` (`gromacs-constantph-phbuilder.sif` + `phbuilder`) |
| `cphmd_fmm_charmm36m_tip3p_v1` | Constant-pH proteins (FMM λ-dynamics + PLUMED) | `charmm36m-lambdadyn` (`charmm36m-lambdadyn.ff`) + `tip3p` | `cphmd_fmm` (`gromacs-fmm-constantph.sif`) |
| `cphmd_fmm_amber99sb_ildn_tip3p_v1` | Constant-pH proteins (FMM λ-dynamics + PLUMED) | `amber99sb-star-ildn-lambdadyn` (`amber99sb-star-ildn-lambdadyn.ff`) + `tip3p` | `cphmd_fmm` (`gromacs-fmm-constantph.sif`) |

Arbitrary small-molecule ligands, non-standard cofactors, and covalent adducts are supported through the **native prepared/compiled lane** (bringing pre-parameterized `.gro`/`.top`/`.itp` or `.tpr` inputs with full MDP control, inline/file PLUMED biases, and umbrella-sampling or pH titration windows).

## Engine architecture

- **Standard production engine:** **GROMACS 2026.2** with CUDA (`gromacs-md-2026.2.sif`), compiled with CUDA 13.0, Colvars, PLUMED, and native `amber19sb.ff` + `opc` support.
- **Constant-pH PME engine (`gromacs-constantph-phbuilder`):** `gromacs-constantph-phbuilder.sif` (`2021-cphmd-phbuilder-1.5`), built from pinned `gromacs-constantph` (Hess Lab PME λ-dynamics) + `phbuilder` with the CUDA 12.8 `atomicAdd` patch (`containers/gromacs-constantph/patches/hess-cuda128-atomicadd.patch`). Required probed assets: `charmm36-mar2019-cphmd.ff`, `amber14sb_mod.ff`, `phbuilder`.
- **Constant-pH FMM + PLUMED engine (`gromacs-fmm-constantph`):** `gromacs-fmm-constantph.sif` (`2024-fmm-cphmd-plumed-2.10`), built from pinned `grubmueller/fmm` (`constant_ph_stable`) + `gromacs-2024.3-fmmcph` + `plumed-2.10.0` with the GCC 13 allocator patch (`containers/gromacs-fmm-constantph/patches/fmm-gcc13-allocator.patch`). Required probed assets: `charmm36m-lambdadyn.ff`, `amber99sb-star-ildn-lambdadyn.ff`, `plumed`.
- **Multi-architecture CUDA 12.8 GPU portability:** Both CpHMD SIF images are compiled with CUDA 12.8 targeting `sm_75;80;86;89;90;100;120` plus PTX `compute_120`, enabling a single immutable container image to run portably across cloud/Colab GPUs (T4 `sm_75`, A100 `sm_80`, L4 `sm_89`, H100 `sm_90`) and local Blackwell GPUs (RTX 5060 Ti `sm_120`).
- **Unified engine seam:** `scripts/bms_md/engine.py` defines the `MDEngine` protocol and the single `GromacsEngine` implementation (`run_md_replica`), dispatching standard, PME CpHMD, and FMM+PLUMED CpHMD runs without duplicating contracts, orchestration, or analysis layers.

## Canonical contracts

All new MD launches (guided automatic preparation, constant-pH runs, native prepared inputs, and native compiled `.tpr` runs) compile into **one canonical job contract**:

- **Job contract:** `schemas/md_job_v3.schema.json` (`bms.md.job.v3`) — includes optional `preparation.ph` (`0..14`), `preparation.protonation_method` (`default` | `propka` | `cphmd`), `preparation.constant_ph` (`phbuilder` or `fmm` parameters), `stages[].plumed` / `stages[].plumed_file`, and `windows[].ph` (`0..14`).
- **Guided launch intent:** `bms.md.launch-intent.v1` → compiled server-side via `compile_guided_md_job_v3` (supports optional `ph`, `ph_values` titration ladder, and `titratable_groups`).
- **Native launch intent:** `bms.md.launch-intent.v2` → compiled server-side via `compile_native_job_intent`.
- **Preview & launch envelopes:** `bms.md.launch-preview-request.v1`, `bms.md.launch-request.v1`.
- **Run manifest:** `schemas/md_run_v1.schema.json` (`bms.md.run.v1`).
- **Analysis contracts:** `schemas/md_analysis_v1.schema.json` (`bms.md.analysis.v1`, with optional `constant_ph` using `bms.md.cphmd-analysis.v1`) and multi-window titration collection `cphmd_titration.json` (`bms.md.cphmd-titration.v1`).
- **CLI:** `python3 -m scripts.bms_md.cli validate|run|aggregate`
- **Unified runner:** `scripts/bms_md/engine.py`
- **API model:** `molecular_dynamics` / modes `simulate`, `replica`, `analyze`
- **Nextflow entrypoints:** `workflows/experimental/molecular_dynamics/{orchestrator,replica,analyze}.nf`

Legacy `bms.md.job.v1` and `bms.md.job.v2` launch paths are retired; read-only result inspection remains backwards-compatible with historical manifests already stored on disk.

## Chemistry preparation, static-pH PROPKA protonation & CpHMD setup

1. **Static-pH PROPKA/PDB2PQR protonation across guided AMBER profiles:**
   - Setting optional `ph` (`0..14`) on any guided AMBER profile assigns static titration states via `propka==3.5.1` and `pdb2pqr==3.8.0` inside `md-preparation-v2.sif` (`needs_preparation_container()` activates automatically whenever `preparation.ph` is non-null).
   - **GROMACS-owned AMBER profiles (`amber_ff19sb_opc_protein_v1` & `gmx_amber99sb_ildn_tip3p_smoke_v1`):** `build_static_protonation_bundle()` runs inside `md-preparation-v2.sif` and emits `protonated_input.pdb`, `protonation_receipt.json`, and `preparation_manifest.json` (`bms.md.static-protonation-bundle.v1`) prior to native GROMACS 2026.2 `pdb2gmx` + `solvate` + `genion`. When `ph` is omitted (`null`), pure-protein runs bypass `md-preparation-v2.sif` and use native GROMACS defaults directly.
   - **AmberTools-owned profiles (`amber_ff19sb_ol15_opc_protein_dna_v1`):** `build_preparation_bundle(..., ph=...)` passes `ph` to `amber_prepare_worker.py`, which assigns AMBER protonation residue names (`ASH`/`GLH`/`HID`/`HIE`/`HIP`/`LYN`/`CYM`/`CYX`) via PROPKA/PDB2PQR before `tleap` and records `protonation_receipt.json`.
2. **AmberTools 26.0 + ParmEd 4.3.1 CMAP integrity (`amber_ff19sb_ol15_opc_protein_dna_v1`):**
   - `scripts/bms_md/chemistry/amber_prepare_worker.py` runs inside `md-preparation-v2.sif` (lean AmberTools + ParmEd + Biopython + PROPKA/PDB2PQR; zero OpenMM/GROMACS bloat).
   - Input PDBs are cleaned with `pdb4amber --dry --nohyd`, and `CONECT` records are stripped before `tleap` so disulfide `_sslink` bonds never collide.
   - **ParmEd Issue #1292 fix (`split_cmap_atom_types`):** ParmEd maps all ff19SB backbone `Cα` atoms to shared type `XC`, collapsing amino-acid-specific CMAP surfaces in GROMACS `[ cmaptypes ]`. `split_cmap_atom_types()` assigns unique `XC_1..XC_k` atom types per distinct `CmapType` before writing `system.top`, preserving all distinct `[ cmaptypes ]` blocks (e.g., 13/13 on `1AKI`).
   - **Mandatory single-point energy parity gate (`verify_gromacs_energy_parity`):** `amber_prepare_worker.py` evaluates single-point `sander` energies on full-precision coordinates (`system.g96`), and `prepare.py` runs `gmx mdrun -rerun` in `gromacs-md-2026.2.sif` and fails closed if `|Δangle|`, `|Δdihedral|`, or `|Δcmap|` exceeds `0.5 kJ/mol`.
3. **Constant-pH MD preparation (`cphmd_phbuilder_*` & `cphmd_fmm_*`):**
   - `cphmd_phbuilder_*` profiles prepare titratable topologies, buffer particles, and `phrecord.dat` / lambda-dynamics MDP controls inside `gromacs-constantph-phbuilder.sif` using `phbuilder` and emit `cphmd_sites_manifest`, `cphmd_phrecord`, and `cphmd_coord_<N>` (`gmx cphmd`) artifacts.
   - `cphmd_fmm_*` profiles prepare FMM λ-dynamics topologies and `lambdaout` tracking inside `gromacs-fmm-constantph.sif` (with optional PLUMED `plumed_input` / `plumed_colvar` support) and emit `cphmd_lambda_dat` and `cphmd_sites_manifest`.

## Molecular Dynamics launcher & controls

The launcher follows a source-first boundary:

- Supported guided sources: managed fixture, RCSB PDB accession, direct PDB/mmCIF upload (checked for binary archive magic bytes before UTF-8 parsing), completed prediction artifact, Design, prior MD Job input (`prior_md_input`), or policy-enumerated server file.
- Operators review inspection evidence and preview the server-compiled `bms.md.job.v3` spec and digest before materializing a launch.
- Guided profiles supply scientifically validated defaults and bounds (e.g., replica cap, timestep ≤ 2.0 fs unless HMR is active, `C-rescale` barostat, `nstcalcenergy` divisibility, CHARMM `force-switch` validation).
- Preparation controls include an optional `pH` input (`0–14`, default unset for static AMBER profiles; defaults to `7.0` when a `cphmd_*` profile is selected) and, for `cphmd_*` profiles, an optional comma-separated **Titration pH ladder** (e.g. `4.0, 5.0, 6.0, 7.0`) that compiles into per-pH `windows[]` (`id="ph_<val>"`, `ph=<val>`).
- Native GROMACS parameter documentation is lazy-loaded from `/api/molecular-dynamics/native-parameters` rather than bundled statically in the frontend.
- Durable parent/child orchestration supports idempotent `pause`, `resume`, `cancel`, `retry-analysis`, `reorchestrate`, and CAS-guarded `delete` of failed launches.

## Execution phases & checkpoint/restart

1. **Preflight & input verification:** Single verified snapshot check and CUDA runtime check (`gmx mdrun -version`). No silent CPU fallback when GPU offload is requested.
2. **Preparation:** Native GROMACS (`pdb2gmx` → `editconf` → `solvate` with `tip4p.gro` for 4-point water → `genion`, optionally preceded by `md-preparation-v2.sif` PROPKA/PDB2PQR static protonation), AmberTools + ParmEd + energy parity verification, or CpHMD `phbuilder` / FMM setup.
3. **Minimization:** Steepest descent (`em`), writing a post-minimization `em.gro` structure used automatically as the `-r` restraint reference for downstream `-DPOSRES` stages.
4. **Equilibration & Production:** Replica-specific `gen-seed` per replica (and per pH window when running a titration ladder), explicit `gen-vel` on the first dynamical stage, `C-rescale` pressure coupling on PME/phbuilder profiles (`NVT → NPT → production`), NVT-only (`pcoupl = no`) `equil_lambda → equil_structure → production` with calibrated `-rminprotld 2.0 -rminld 3.0 -rtolld 0.3` buffer placement and dynamic barrier optimization on FMM CpHMD profiles (GROMACS FMM does not support pressure coupling), and CUDA offload (`auto`, `none`, `full`, or `full_forces`).
5. **Restart safety:** Each stage maintains an atomic ledger with artifact checksums. Interrupted stages resume directly via `gmx mdrun -cpi state.cpt` on the existing `.tpr` without re-running `grompp`; multi-part `-noappend` trajectories are concatenated cleanly via `gmx trjcat`.
6. **Post-processing & manifest:** PBC-imaged, solute-centered `representative_structure.pdb`, fast binary XTC header frame map (`read_xtc_frame_map`), `gmx check` validation, and atomic `manifest.json` emission.

## Analysis, constant-pH titration, convergence diagnostics & Mol* playback

- **MDAnalysis pipeline (`scripts/bms_md/analysis.py`, `analyzers.py`):**
  - Prefers `production.tpr` (full bond/mass/residue topology) over `.gro`/`.pdb`.
  - Applies guarded PBC imaging (`unwrap` → `NoJump` → `center_in_box(..., wrap=False)`) only when valid unit-cell dimensions exist.
  - Samples pair/interface distances **before** RMSD alignment, aligns with `align.alignto(..., select={"mobile": selection, "reference": "all"}, match_atoms=False)`, and excludes standard solvents, ions (`Na+`, `Cl-`, `OPC`, `TIP4P`, etc.), and virtual sites/extra points from ligand detection.
  - Streams large `.xtc` files directly with pre/post `stat` fingerprint verification instead of copying >64 MiB trajectories into `/tmp`.
  - Optional WHAM (`gmx wham`) runs for umbrella-sampling ensembles, and biased umbrella windows are excluded from pooled unbiased ensemble RMSD averages.
- **Constant-pH protonation & multi-pH Henderson-Hasselbalch titration analysis:**
  - **Per-replica analysis (`report.constant_ph`, `bms.md.cphmd-analysis.v1`):** Computes per-site protonated, deprotonated, and unphysical λ fractions (default cutoffs `0.2` / `0.8`, configurable equilibration discard fraction), protonation transition counts, mean λ, block-averaged SEM, downsampled λ(t) traces, and histidine tautomer fractions (`HSE` / `HSD`) from `phbuilder` (`cphmd_coord_<N>` + `cphmd_phrecord`) or `fmm` (`cphmd_lambda_dat`) outputs.
  - **Multi-window titration collection (`cphmd_titration.json`, `bms.md.cphmd-titration.v1`):** Aggregates protonated fractions across multi-pH `windows[]` and fits per-site Henderson-Hasselbalch titration curves (both free-Hill `pKa ± SE` / `Hill n ± SE` and fixed-Hill `n = 1` `pKa ± SE`, `R²`, and explicit `fit_status`: `fitted`, `monotonic_outside_range`, `insufficient_points`, or `failed`). Surfaced in `MDResultsPane` alongside per-replica site protonation metrics.
- **Stats Toolkit convergence diagnostics (`platform/api/services/md/results.py`):**
  - Drops the frame-0 (`RMSD = 0`) alignment reference transient before Chodera/MSER equilibration detection.
  - Reports integrated autocorrelation time `τ_int (frames)` alongside `ESS`.
  - Refuses false-positive convergence (`converged = False` with explicit `convergence_caveat`) whenever a series is constant (`std == 0`) or `ESS < 5.0`, and surfaces per-replica `StatsToolkitError` diagnostics clearly in the UI.
- **Mol* trajectory playback:**
  - Range scrubber (`<input type="range">`) with Prev/Next/jump controls supports arbitrarily long trajectories without DOM bloat.
  - Frame selection updates the active Mol* structure in place via `selectMDSourceFrame()` without reloading the scene or flashing a loading state, and `loadMolecularDynamics()` clears prior scene documents cleanly before switching replicas.

## Runtime builds

- **GROMACS 2026.2:** `containers/gromacs-md/gromacs-md-2026.2.def` → `$BMS_CONTAINER_DIR/gromacs-md-2026.2.sif` (`334 MiB`, SHA-256 `fd04d0a1de4c403ea174cb71015e7aa874b69b72632aab4dd9c129ef0d420b42`, CUDA `sm_75;80;86;89;90;100;120`, recipe `tools/recipes/gromacs-md.json`).
- **GROMACS Constant-pH PME (`phbuilder`):** `gromacs-constantph` (`28807b11`) + `phbuilder` (`4bc0fa20`) + `hess-cuda128-atomicadd.patch` → `$BMS_CONTAINER_DIR/gromacs-constantph-phbuilder.sif` (`2021-cphmd-phbuilder-1.5`, CUDA 12.8 `sm_75;80;86;89;90;100;120` + `compute_120`).
- **GROMACS Constant-pH FMM + PLUMED:** `grubmueller/fmm` (`dcadbf2f`, `constant_ph_stable`) + `gromacs-2024.3-fmmcph` + `plumed-2.10.0` + `fmm-gcc13-allocator.patch` → `$BMS_CONTAINER_DIR/gromacs-fmm-constantph.sif` (`2024-fmm-cphmd-plumed-2.10`, CUDA 12.8 `sm_75;80;86;89;90;100;120` + `compute_120`).
- **AmberTools 26.0 + ParmEd 4.3.1 + PROPKA/PDB2PQR prep:** `containers/md-preparation/Apptainer.def` + `containers/md-preparation/env-v2-explicit.txt` (includes `propka==3.5.1`, `pdb2pqr==3.8.0`) → `$BMS_CONTAINER_DIR/md-preparation-v2.sif` (recipe `tools/recipes/md-preparation.json`).
- **MDAnalysis CPU runtime:** `$BMS_CONTAINER_DIR/md-analysis-1.0.0.sif` (recipe `tools/recipes/md-analysis.json`).
