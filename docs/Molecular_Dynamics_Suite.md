# BioModStack Molecular Dynamics Suite

## Status and scope

BioModStack provides a reproducible, restartable, provenance-bearing molecular dynamics workflow backed by **GROMACS 2026.2 (CUDA)**, **AmberTools 26.0 + ParmEd 4.3.1** (for nucleic-acid / mixed topologies), **MDAnalysis**, and the BioModStack **Stats Toolkit**.

Supported guided chemistry profiles (`platform/api/config/md_chemistry_profiles/`):

| Profile ID | Scope | Force Field & Water | Preparation Owner |
|---|---|---|---|
| `amber_ff19sb_opc_protein_v1` | Standard proteins | Native GROMACS 2026.2 `amber19sb.ff` + `opc` (`tip4p.gro`) | GROMACS 2026.2 (`pdb2gmx` + `solvate` + `genion`) |
| `amber_ff19sb_ol15_opc_protein_dna_v1` | Protein–DNA complexes | AmberTools 26.0 `ff19SB` + `DNA.OL15` + `OPC` via ParmEd 4.3.1 | AmberTools (`md-preparation-v2.sif`) + single-point GROMACS energy parity gate |
| `gmx_amber99sb_ildn_tip3p_smoke_v1` | Fast smoke validation | Native GROMACS `amber99sb-ildn.ff` + `tip3p` | GROMACS 2026.2 |

Arbitrary small-molecule ligands, non-standard cofactors, and covalent adducts are supported through the **native prepared/compiled lane** (bringing pre-parameterized `.gro`/`.top`/`.itp` or `.tpr` inputs with full MDP control and umbrella-sampling windows).

## Engine architecture

- **Active production engine:** **GROMACS 2026.2** with CUDA (`gromacs-md-2026.2.sif`), compiled with CUDA 13.0, Colvars, PLUMED, and native `amber19sb.ff` + `opc` support.
- **Unified engine seam:** `scripts/bms_md/engine.py` defines the `MDEngine` protocol and the single `GromacsEngine` implementation (`run_md_replica`). Future engines (such as OpenMM) plug into this same `MDEngine` seam without duplicating contracts, orchestration, or analysis layers.

## Canonical contracts

All new MD launches (guided automatic preparation, native prepared inputs, and native compiled `.tpr` runs) compile into **one canonical job contract**:

- **Job contract:** `schemas/md_job_v3.schema.json` (`bms.md.job.v3`)
- **Guided launch intent:** `bms.md.launch-intent.v1` → compiled server-side via `compile_guided_md_job_v3`
- **Native launch intent:** `bms.md.launch-intent.v2` → compiled server-side via `compile_native_job_intent`
- **Preview & launch envelopes:** `bms.md.launch-preview-request.v1`, `bms.md.launch-request.v1`
- **Run manifest:** `schemas/md_run_v1.schema.json` (`bms.md.run.v1`)
- **CLI:** `python3 -m scripts.bms_md.cli validate|run|aggregate`
- **Unified runner:** `scripts/bms_md/engine.py`
- **API model:** `molecular_dynamics` / modes `simulate`, `replica`, `analyze`
- **Nextflow entrypoints:** `workflows/experimental/molecular_dynamics/{orchestrator,replica,analyze}.nf`

Legacy `bms.md.job.v1` and `bms.md.job.v2` launch paths are retired; read-only result inspection remains backwards-compatible with historical manifests already stored on disk.

## Chemistry preparation & ParmEd CMAP integrity

1. **Native GROMACS 2026.2 (`amber_ff19sb_opc_protein_v1` & smoke):**
   GROMACS 2026.2 ships native `amber19sb.ff` and `opc` water (`tip4p.gro` 4-point template), avoiding unnecessary Amber→GROMACS topology translation for pure protein systems.
2. **AmberTools 26.0 + ParmEd 4.3.1 (`amber_ff19sb_ol15_opc_protein_dna_v1`):**
   - `scripts/bms_md/chemistry/amber_prepare_worker.py` runs inside `md-preparation-v2.sif` (lean AmberTools + ParmEd + Biopython; zero OpenMM/GROMACS bloat).
   - Input PDBs are cleaned with `pdb4amber --dry --nohyd`, and `CONECT` records are stripped before `tleap` so disulfide `_sslink` bonds never collide.
   - **ParmEd Issue #1292 fix (`split_cmap_atom_types`):** ParmEd maps all ff19SB backbone `Cα` atoms to shared type `XC`, collapsing amino-acid-specific CMAP surfaces in GROMACS `[ cmaptypes ]`. `split_cmap_atom_types()` assigns unique `XC_1..XC_k` atom types per distinct `CmapType` before writing `system.top`, preserving all distinct `[ cmaptypes ]` blocks (e.g., 13/13 on `1AKI`).
   - **Mandatory single-point energy parity gate (`verify_gromacs_energy_parity`):** `amber_prepare_worker.py` evaluates single-point `sander` energies on full-precision coordinates (`system.g96`), and `prepare.py` runs `gmx mdrun -rerun` in `gromacs-md-2026.2.sif` and fails closed if `|Δangle|`, `|Δdihedral|`, or `|Δcmap|` exceeds `0.5 kJ/mol`.

## Molecular Dynamics launcher & controls

The launcher follows a source-first boundary:

- Supported guided sources: managed fixture, RCSB PDB accession, direct PDB/mmCIF upload (checked for binary archive magic bytes before UTF-8 parsing), completed prediction artifact, Design, prior MD Job input (`prior_md_input`), or policy-enumerated server file.
- Operators review inspection evidence and preview the server-compiled `bms.md.job.v3` spec and digest before materializing a launch.
- Guided profiles supply scientifically validated defaults and bounds (e.g., replica cap, timestep ≤ 2.0 fs unless HMR is active, `C-rescale` barostat, `nstcalcenergy` divisibility, CHARMM `force-switch` validation).
- Native GROMACS parameter documentation is lazy-loaded from `/api/molecular-dynamics/native-parameters` rather than bundled statically in the frontend.
- Durable parent/child orchestration supports idempotent `pause`, `resume`, `cancel`, `retry-analysis`, `reorchestrate`, and CAS-guarded `delete` of failed launches.

## Execution phases & checkpoint/restart

1. **Preflight & input verification:** Single verified snapshot check and CUDA runtime check (`gmx mdrun -version`). No silent CPU fallback when GPU offload is requested.
2. **Preparation:** Native GROMACS (`pdb2gmx` → `editconf` → `solvate` with `tip4p.gro` for 4-point water → `genion`) or AmberTools + ParmEd + energy parity verification.
3. **Minimization:** Steepest descent (`em`), writing a post-minimization `em.gro` structure used automatically as the `-r` restraint reference for downstream `-DPOSRES` stages.
4. **Equilibration (NVT → NPT) & Production:** Replica-specific `gen-seed` per replica, explicit `gen-vel` on the first dynamical stage, `C-rescale` pressure coupling, and CUDA offload (`auto`, `none`, `full`, or `full_forces`).
5. **Restart safety:** Each stage maintains an atomic ledger with artifact checksums. Interrupted stages resume directly via `gmx mdrun -cpi state.cpt` on the existing `.tpr` without re-running `grompp`; multi-part `-noappend` trajectories are concatenated cleanly via `gmx trjcat`.
6. **Post-processing & manifest:** PBC-imaged, solute-centered `representative_structure.pdb`, fast binary XTC header frame map (`read_xtc_frame_map`), `gmx check` validation, and atomic `manifest.json` emission.

## Analysis, convergence diagnostics & Mol* playback

- **MDAnalysis pipeline (`scripts/bms_md/analysis.py`, `analyzers.py`):**
  - Prefers `production.tpr` (full bond/mass/residue topology) over `.gro`/`.pdb`.
  - Applies guarded PBC imaging (`unwrap` → `NoJump` → `center_in_box(..., wrap=False)`) only when valid unit-cell dimensions exist.
  - Samples pair/interface distances **before** RMSD alignment, aligns with `align.alignto(..., select={"mobile": selection, "reference": "all"}, match_atoms=False)`, and excludes standard solvents, ions (`Na+`, `Cl-`, `OPC`, `TIP4P`, etc.), and virtual sites/extra points from ligand detection.
  - Streams large `.xtc` files directly with pre/post `stat` fingerprint verification instead of copying >64 MiB trajectories into `/tmp`.
  - Optional WHAM (`gmx wham`) runs for umbrella-sampling ensembles, and biased umbrella windows are excluded from pooled unbiased ensemble RMSD averages.
- **Stats Toolkit convergence diagnostics (`platform/api/services/md/results.py`):**
  - Drops the frame-0 (`RMSD = 0`) alignment reference transient before Chodera/MSER equilibration detection.
  - Reports integrated autocorrelation time `τ_int (frames)` alongside `ESS`.
  - Refuses false-positive convergence (`converged = False` with explicit `convergence_caveat`) whenever a series is constant (`std == 0`) or `ESS < 5.0`, and surfaces per-replica `StatsToolkitError` diagnostics clearly in the UI.
- **Mol* trajectory playback:**
  - Range scrubber (`<input type="range">`) with Prev/Next/jump controls supports arbitrarily long trajectories without DOM bloat.
  - Frame selection updates the active Mol* structure in place via `selectMDSourceFrame()` without reloading the scene or flashing a loading state, and `loadMolecularDynamics()` clears prior scene documents cleanly before switching replicas.

## Runtime builds

- **GROMACS 2026.2:** `containers/gromacs-md/gromacs-md-2026.2.def` → `$BMS_CONTAINER_DIR/gromacs-md-2026.2.sif` (`334 MiB`, SHA-256 `fd04d0a1de4c403ea174cb71015e7aa874b69b72632aab4dd9c129ef0d420b42`, CUDA `sm_75;80;86;89;90;100;120`, recipe `tools/recipes/gromacs-md.json`).
- **AmberTools 26.0 + ParmEd 4.3.1 prep:** `containers/md-preparation/Apptainer.def` + `containers/md-preparation/env-v2-explicit.txt` → `$BMS_CONTAINER_DIR/md-preparation-v2.sif` (`731.8 MB`, SHA-256 `5c0fdfcbb324a6df2f2c091d47f93606d2390075f12c902842fc73c16747bde1`, recipe `tools/recipes/md-preparation.json`).
- **MDAnalysis CPU runtime:** `$BMS_CONTAINER_DIR/md-analysis-1.0.0.sif` (recipe `tools/recipes/md-analysis.json`).
