nextflow.enable.dsl = 2

process PrepOpenDDEDesignRequest {
    label 'process_low'

    publishDir "${params.out_dir}/inputs/protein_cad", mode: 'copy', pattern: 'protein_cad_request.json'
    publishDir "${params.out_dir}/inputs/protein_cad", mode: 'copy', pattern: 'protein_cad_inputs/*', saveAs: { filename -> filename.replace('protein_cad_inputs/', '') }

    output:
    path 'protein_cad_request.json', emit: request
    path 'protein_cad_inputs', emit: input_dir

    script:
    def sq = { String s -> "'" + s.replace("'", "'\"'\"'") + "'" }
    def jsonArg = { value, fallback ->
        def text = value == null ? fallback : (value instanceof String ? value : groovy.json.JsonOutput.toJson(value))
        sq(text.toString())
    }
    def ckpt = (params.opendde_checkpoint ?: 'opendde_v2_co').toString().trim()
    if (ckpt != 'opendde_v2_co') {
        error("OpenDDE masked design requires checkpoint opendde_v2_co (v2-only); got ${ckpt}")
    }
    def tfgRigid = params.opendde_tfg_rigid
    def tfgRigidFlags = ''
    if (tfgRigid) {
        def items = (tfgRigid instanceof List) ? tfgRigid : tfgRigid.toString().split(',')
        tfgRigidFlags = items.collect { it.toString().trim() }.findAll { it }.collect { '--tfg-rigid ' + sq(it) }.join(' ')
    }
    def taskName = (params.opendde_design_task ?: params.pcad_task ?: 'unconditional').toString().trim()
    def targetLengths = (params.opendde_target_lengths ?: params.pcad_target_lengths ?: '100').toString().trim()
    def numDesigns = params.pcad_num_designs ?: params.opendde_n_sample ?: 5
    def motifModelVal = params.opendde_motif_model_number != null ? params.opendde_motif_model_number : params.motif_model_number
    def motifModelFlag = (motifModelVal != null && motifModelVal.toString().trim()) ? '--motif-model-number ' + motifModelVal.toString().trim() : ''
    def targetModelVal = params.opendde_target_model_number != null ? params.opendde_target_model_number : params.target_model_number
    def targetModelFlag = (targetModelVal != null && targetModelVal.toString().trim()) ? '--target-model-number ' + targetModelVal.toString().trim() : ''
    """
    mkdir -p protein_cad_inputs
    python3 ${params.code_root}/scripts/opendde_backbone_design.py \
        --prepare-only \
        --job-id "${params.job_id ?: 'unknown'}" \
        --job-name "${params.name ?: params.batch_name ?: 'opendde_co_design'}" \
        --task "${taskName}" \
        --num-designs ${numDesigns} \
        --target-lengths "${targetLengths}" \
        --masked-sequence "${params.opendde_masked_sequence ?: ''}" \
        --masked-chains-json ${jsonArg(params.opendde_masked_chains, 'null')} \
        --binder-polymer-type "${params.opendde_binder_polymer_type ?: 'protein'}" \
        --binder-count ${params.opendde_binder_count ?: 1} \
        --motif-structure-path "${params.opendde_motif_structure_path ?: ''}" \
        ${motifModelFlag} \
        --motif-contig "${params.opendde_motif_contig ?: ''}" \
        --motif-ranges-json ${jsonArg(params.opendde_motif_ranges, 'null')} \
        --target-structure-path "${params.opendde_target_structure_path ?: ''}" \
        ${targetModelFlag} \
        --target-chains "${params.opendde_target_chains ?: ''}" \
        --target-sequence "${params.opendde_target_sequence ?: ''}" \
        --target-dna-sequence "${params.opendde_target_dna_sequence ?: ''}" \
        --target-rna-sequence "${params.opendde_target_rna_sequence ?: ''}" \
        --target-ligand-smiles "${params.opendde_target_ligand_smiles ?: ''}" \
        --target-ligand-ccd "${params.opendde_target_ligand_ccd ?: ''}" \
        --target-ligand-sdf "${params.opendde_target_ligand_sdf ?: ''}" \
        --target-ion "${params.opendde_target_ion ?: ''}" \
        --complex-components-json ${jsonArg(params.complex_components, 'null')} \
        --covalent-bonds-json ${jsonArg(params.covalent_bonds, 'null')} \
        --distance-constraint-json ${jsonArg(params.distance_constraint, 'null')} \
        --tfg-constraint-json ${jsonArg(params.constraint, 'null')} \
        --opendde-settings-json ${jsonArg(params.pcad_opendde_co_settings_json, '{}')} \
        --checkpoint opendde_v2_co \
        --use-msa ${params.opendde_use_msa == true ? 'true' : 'false'} \
        --msa-backend "${params.opendde_msa_backend ?: 'none'}" \
        --use-template ${params.opendde_use_template == true ? 'true' : 'false'} \
        --use-rna-msa ${params.opendde_use_rna_msa == true ? 'true' : 'false'} \
        --layernorm-type "${params.opendde_layernorm_type ?: 'torch'}" \
        --seeds "${params.opendde_seeds ?: '101'}" \
        --n-sample ${params.opendde_n_sample ?: 5} \
        --n-step ${params.opendde_n_step ?: 200} \
        --n-cycle ${params.opendde_n_cycle ?: 10} \
        --dtype "${params.opendde_dtype ?: 'bf16'}" \
        --enable-cache ${params.opendde_enable_cache == false ? 'false' : 'true'} \
        --enable-fusion ${params.opendde_enable_fusion == false ? 'false' : 'true'} \
        --enable-tf32 ${params.opendde_enable_tf32 == false ? 'false' : 'true'} \
        --deterministic ${params.opendde_deterministic == true ? 'true' : 'false'} \
        --kernel-mode "${(params.opendde_kernel_mode != null && params.opendde_kernel_mode.toString().trim()) ? params.opendde_kernel_mode.toString().trim() : 'auto'}" \
        --low-memory ${params.opendde_low_memory == true ? 'true' : 'false'} \
        --numeric-mode "${params.opendde_numeric_mode ?: 'default'}" \
        --triatt-kernel "${params.opendde_triatt_kernel ?: 'auto'}" \
        --trimul-kernel "${params.opendde_trimul_kernel ?: 'auto'}" \
        --use-tfg-guidance ${params.opendde_use_tfg_guidance == true ? 'true' : 'false'} \
        ${tfgRigidFlags} \
        --need-atom-confidence ${params.opendde_need_atom_confidence == false ? 'false' : 'true'} \
        --cp-size ${params.opendde_cp_size ?: 1} \
        --emit-poly-gly-pdb ${params.opendde_emit_poly_gly_pdb == false ? 'false' : 'true'} \
        --output protein_cad_request.json \
        --input-dir protein_cad_inputs
    """
}

process OpenDDEDesignBackbone {
    label 'OpenDDE'
    label 'gpu'

    publishDir "${params.out_dir}/collected/protein_cad_native", mode: 'copy', pattern: '{raw,original,predictions,design_manifest.json,opendde_co_publication.json,opendde_run_manifest.json}'
    publishDir "${params.out_dir}/collected/protein_cad_raw", mode: 'copy', pattern: 'raw/pdbs/*.pdb', saveAs: { filename -> filename.replace('raw/pdbs/', '') }
    publishDir "${params.out_dir}/collected/protein_cad_raw", mode: 'copy', pattern: 'raw/cifs/*.cif', saveAs: { filename -> filename.replace('raw/cifs/', '') }
    publishDir "${params.out_dir}/collected/protein_cad_raw", mode: 'copy', pattern: 'raw/metadata/*.json', saveAs: { filename -> filename.replace('raw/metadata/', '') }
    publishDir "${params.out_dir}/metadata", mode: 'copy', pattern: 'design_manifest.json'
    publishDir "${params.out_dir}/run/protein_cad", mode: 'copy', pattern: '*.log'

    input:
    path request_json
    path input_dir
    path prepared_msa

    output:
    path 'raw/pdbs/*.pdb', optional: true, emit: pdbs
    path 'raw/cifs/*.cif', optional: true, emit: cifs
    path 'raw/metadata/*.json', optional: true, emit: jsons
    path 'design_manifest.json', emit: manifest
    path 'raw', emit: native_raw
    path 'original', emit: original_unk
    path 'opendde_co_publication.json', emit: publication
    path 'opendde_run_manifest.json', optional: true, emit: run_manifest
    path '*.log'

    script:
    def sq = { String s -> "'" + s.replace("'", "'\"'\"'") + "'" }
    def nativeDestination = sq("${params.out_dir}/collected/protein_cad_native")
    def preparedMsaFlag = prepared_msa ? '--prepared-msa ' + sq(prepared_msa.toString()) : (params.opendde_prepared_msa_dir ? '--prepared-msa ' + sq(params.opendde_prepared_msa_dir.toString()) : '')
    def preparedShaFlag = params.opendde_prepared_msa_sha256 ? '--prepared-msa-sha256 ' + sq(params.opendde_prepared_msa_sha256.toString()) : ''
    """
    #!/bin/bash
    set -euo pipefail
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    native_status=0
    python3 ${params.code_root}/scripts/opendde_backbone_design.py \
        --request ${request_json} \
        --input-dir ${input_dir} \
        --output-dir . \
        --weights-dir /opendde_weights \
        --work-cache "\$PWD/.opendde_cache" \
        ${preparedMsaFlag} \
        ${preparedShaFlag} || native_status=\$?
    if [ "\$native_status" -ne 0 ]; then
        mkdir -p ${nativeDestination} || true
        for member in raw original predictions design_manifest.json opendde_co_publication.json opendde_run_manifest.json; do
            [ ! -e "\$member" ] || cp -R "\$member" ${nativeDestination} || true
        done
    fi
    exit "\$native_status"
    """
}
