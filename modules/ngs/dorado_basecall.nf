/** Dorado 2.1.2: verify inputs and models, basecall, then optionally demultiplex. */
def doradoShellQuote(value) {
    return "'" + value.toString().replace("'", "'\"'\"'") + "'"
}

process DoradoPreflight {
    cache false
    label 'local_cpu'
    publishDir "${params.out_dir}/basecall", mode: 'copy'
    tag 'dorado-preflight'

    input:
    path pod5_dir

    output:
    path "dorado_preflight.json", emit: manifest

    script:
    def python = doradoShellQuote(params.pod5_python ?: 'python3')
    def scriptPath = doradoShellQuote("${params.code_root}/scripts/dorado_p4_preflight.py")
    def fast5ConverterPath = doradoShellQuote("${params.code_root}/scripts/convert_fast5_to_pod5.py")
    def lockPath = doradoShellQuote(params.dorado_lock_manifest ?: "${params.code_root}/config/ngs/dorado_v2.1.2.lock.json")
    def expectedLockSha256 = (params.dorado_lock_sha256 ?: '').toString().trim().toLowerCase()
    if (expectedLockSha256 && !(expectedLockSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('dorado_lock_sha256 must be exactly 64 hexadecimal characters')
    }
    def modelRoot = doradoShellQuote(params.dorado_model_root ?: "${params.weights_root}/dorado/2.1.2")
    def runtimeSif = doradoShellQuote(params.dorado_runtime_sif ?: "${params.container_dir}/dorado.sif")
    def molecule = doradoShellQuote(params.ont_molecule_type ?: 'dna')
    def quality = doradoShellQuote(params.dorado_quality_mode ?: 'sup')
    def mode = doradoShellQuote(params.dorado_basecall_mode ?: 'simplex')
    def modified = doradoShellQuote(params.modified_bases ?: 'none')
    def device = doradoShellQuote(params.dorado_device ?: 'cuda:0')
    def minQscore = doradoShellQuote(params.min_qscore != null ? params.min_qscore : 10)
    def selectedBinding = doradoShellQuote(params.dorado_input_binding_json ?: '{}')
    def optional = []
    if (params.dorado_batch_size != null && params.dorado_batch_size.toString().trim()) optional += "--batch-size ${doradoShellQuote(params.dorado_batch_size)}"
    if (params.duplex_pairs) optional += "--pairs ${doradoShellQuote(params.duplex_pairs)}"
    if (params.barcode_kit) optional += "--barcode-kit ${doradoShellQuote(params.barcode_kit)}"
    if (params.barcode_kit && params.barcode_both_ends == true) optional += "--barcode-both-ends"
    if (params.sample_sheet) optional += "--sample-sheet ${doradoShellQuote(params.sample_sheet)}"
    if (params.allow_multiple_pod5_runs == true) optional += "--allow-multiple-runs"
    // Check only the tools this run uses: plain basecalling starts no modkit or IGV container.
    def probedTools = ['samtools']
    if (params.run_modkit != false) probedTools += 'modkit'
    if (params.run_fastq_qc != false) probedTools += ['samtools_consensus', 'igv_reports', 'igv_create_report']
    optional += "--scientific-tools ${probedTools.join(',')}"
    """
    set -euo pipefail
    lock_source=${lockPath}
    [[ -f "\${lock_source}" && ! -L "\${lock_source}" ]] || { echo 'Dorado lock must be a regular non-symlink file' >&2; exit 1; }
    cp --reflink=auto "\${lock_source}" dorado_lock.json
    lock_snapshot_sha256="\$(sha256sum dorado_lock.json | cut -d' ' -f1)"
    if [[ -n '${expectedLockSha256}' && "\${lock_snapshot_sha256}" != '${expectedLockSha256}' ]]; then
      echo 'accepted Dorado lock identity changed before preflight' >&2; exit 1
    fi
    preflight_pod5_root="\$(realpath ${doradoShellQuote(pod5_dir)})"
    fast5_extra_args=()
    if ! find "\${preflight_pod5_root}" -type f -iname '*.pod5' -print -quit | grep -q . \\
       && find "\${preflight_pod5_root}" -type f -iname '*.fast5' -print -quit | grep -q .; then
      ${python} ${fast5ConverterPath} \\
        --input "\${preflight_pod5_root}" \\
        --output-dir "\$PWD/converted_pod5" \\
        --provenance "\$PWD/fast5_conversion_manifest.json"
      preflight_pod5_root="\$PWD/converted_pod5"
      fast5_extra_args=(--fast5-conversion-manifest "\$PWD/fast5_conversion_manifest.json")
    fi
    ${python} ${scriptPath} \
      --lock "\$PWD/dorado_lock.json" \
      --pod5-root "\${preflight_pod5_root}" \\
      --molecule ${molecule} \
      --quality ${quality} \
      --mode ${mode} \
      --model-root ${modelRoot} \
      --selected-binding-json ${selectedBinding} \
      --runtime-sif ${runtimeSif} \
      --modified-bases ${modified} \
      --device ${device} \
      --min-qscore ${minQscore} \
      ${optional.join(' ')} \
      "\${fast5_extra_args[@]}" \\
      --output dorado_preflight.json
    [[ "\$(sha256sum dorado_lock.json | cut -d' ' -f1)" == "\${lock_snapshot_sha256}" ]] || { echo 'Dorado lock snapshot changed during preflight' >&2; exit 1; }
    test -s dorado_preflight.json
    """
}

process DoradoBasecall {
    label 'dorado_gpu'
    label 'gpu'
    publishDir "${params.out_dir}/basecall", mode: 'copy'
    tag 'dorado-basecall'

    input:
    path pod5_dir
    path preflight_json

    output:
    path "calls.bam", emit: bam
    path "basecall.log", emit: log
    path "dorado_preflight.json", emit: preflight
    path "dorado_runtime_provenance.json", emit: provenance
    path "sequencing_summary.tsv", emit: summary, optional: true
    path "poly_a_config.toml", emit: poly_a_config, optional: true
    path "read_report.json", emit: read_report, optional: true

    script:
    def codeRoot = params.code_root ?: projectDir
    def summaryRequested = params.emit_summary != false
    def movesRequested = params.emit_moves == true
    // Dorado's own poly(A) estimate. A tail inside a plasmid is found between two flanks.
    def polyARequested = params.estimate_poly_a == true
    def polyAPlasmid = polyARequested && (params.poly_a_context ?: '').toString().trim() == 'plasmid'
    def polyAFront = (params.poly_a_front_flank ?: '').toString().trim().toUpperCase()
    def polyARear = (params.poly_a_rear_flank ?: '').toString().trim().toUpperCase()
    if (polyAPlasmid && !(polyAFront ==~ /[ACGT]{6,200}/ && polyARear ==~ /[ACGT]{6,200}/)) {
        throw new IllegalArgumentException('a poly(A) tail inside a plasmid needs the sequence just before and just after it')
    }
    def trimAdapters = params.trim_adapters != false
    def expectedLockSha256 = (params.dorado_lock_sha256 ?: '').toString().trim().toLowerCase()
    if (expectedLockSha256 && !(expectedLockSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('dorado_lock_sha256 must be exactly 64 hexadecimal characters')
    }
    """
    set -euo pipefail
    test -s ${doradoShellQuote(preflight_json)}
    [[ "\$(jq -r '.schema' dorado_preflight.json)" == 'biomodstack.dorado_preflight.v1' ]]
    [[ "\$(jq -r '.runtime.assets.verified' dorado_preflight.json)" == 'true' ]]
    if [[ -n '${expectedLockSha256}' && "\$(jq -r '.lock.sha256' dorado_preflight.json)" != '${expectedLockSha256}' ]]; then
      echo 'preflight lock identity does not match the accepted job contract' >&2; exit 1
    fi

    model_id="\$(jq -r '.selection.model_id' dorado_preflight.json)"
    molecule="\$(jq -r '.selection.molecule' dorado_preflight.json)"
    mode="\$(jq -r '.selection.mode' dorado_preflight.json)"
    batch_size="\$(jq -r '.execution_policy.batch_size' dorado_preflight.json)"
    device="\$(jq -r '.execution_policy.device' dorado_preflight.json)"
    min_qscore="\$(jq -r '.execution_policy.min_qscore' dorado_preflight.json)"
    pair_relative="\$(jq -r '.pairs.relative_path // empty' dorado_preflight.json)"
    barcode_kit="\$(jq -r '.barcoding.kit // empty' dorado_preflight.json)"
    barcode_both_ends="\$(jq -r '.barcoding.both_ends // false' dorado_preflight.json)"
    sample_relative="\$(jq -r '.barcoding.sample_sheet.relative_path // empty' dorado_preflight.json)"
    mapfile -t mod_model_ids < <(jq -r '.selection.modified_bases_model_ids[]?' dorado_preflight.json)
    for mod_model_id in "\${mod_model_ids[@]}"; do [[ "\${mod_model_id}" =~ ^[A-Za-z0-9_.@-]+\$ ]]; done
    [[ "\${model_id}" =~ ^[A-Za-z0-9_.@-]+\$ ]]
    [[ "\${batch_size}" =~ ^[0-9]+\$ ]]
    [[ "\${min_qscore}" =~ ^[0-9]+\$ ]]
    [[ "\${device}" == cpu || "\${device}" =~ ^cuda:(all|[0-9]+(,[0-9]+)*)\$ ]]
    [[ "\${mode}" == simplex || "\${mode}" == duplex ]]
    [[ "\${molecule}" == dna || "\${molecule}" == rna ]]
    trim_adapters=${trimAdapters}
    if [[ "\${molecule}" == rna && "\${trim_adapters}" == false ]]; then
      echo 'Dorado RNA always trims adapters; trim_adapters=false is unsupported' >&2; exit 1
    fi
    if [[ "\${mode}" == duplex && "\${trim_adapters}" == false ]]; then
      echo 'locked Dorado duplex lacks an adapter-trim control; trim_adapters=false is unsupported' >&2; exit 1
    fi

    verify_model_tree() {
      local model_dir="\$1" expected_sha="\$2" expected_files="\$3" expected_bytes="\$4" json_key="\$5"
      local inventory observed_sha observed_files=0 observed_bytes=0 file rel size file_sha
      [[ -d "\${model_dir}" && ! -L "\${model_dir}" ]]
      while IFS= read -r -d '' file; do
        rel="\${file#\${model_dir}/}"
        declared_alias="\$(jq -r "\${json_key}.members" dorado_preflight.json | jq -r --arg rel "\${rel}" '.[\$rel].alias // empty')"
        [[ -n "\${declared_alias}" && "\$(readlink -- "\${file}")" == "\${declared_alias}" && -f "\${file}" ]] || { echo "undeclared model alias: \${file}" >&2; exit 1; }
      done < <(find "\${model_dir}" -type l -print0)
      # Preflight hashed these files and recorded each one's version (size, mtime, ctime).
      # Files still at those versions have the same bytes and are not hashed again.
      local expected_versions observed_versions
      expected_versions="\$(jq -r "\${json_key}.file_versions // {} | to_entries | sort_by(.key)[] | .key, .value" dorado_preflight.json)"
      if [[ -n "\${expected_versions}" ]]; then
        observed_versions="\$(while IFS= read -r -d '' file; do printf '%s\\n%s\\n' "\${file#\${model_dir}/}" "\$(stat -Lc '%s:%.9Y:%.9Z' "\${file}")"; done < <(find -L "\${model_dir}" -type f -print0 | LC_ALL=C sort -z))"
        if [[ "\${observed_versions}" == "\${expected_versions}" ]]; then return 0; fi
      fi
      inventory="\$(mktemp)"
      while IFS= read -r -d '' file; do
        rel="\${file#\${model_dir}/}"; size="\$(stat -Lc %s "\${file}")"; file_sha="\$(sha256sum "\${file}" | cut -d' ' -f1)"
        printf '%s\\0%s\\0%s\\n' "\${rel}" "\${size}" "\${file_sha}" >> "\${inventory}"
        observed_files=\$((observed_files + 1)); observed_bytes=\$((observed_bytes + size))
      done < <(find -L "\${model_dir}" -type f -print0 | sort -z)
      observed_sha="\$(sha256sum "\${inventory}" | cut -d' ' -f1)"; rm -f "\${inventory}"
      [[ "\${observed_sha}" == "\${expected_sha}" && "\${observed_files}" == "\${expected_files}" && "\${observed_bytes}" == "\${expected_bytes}" ]] || {
        echo "model identity changed after preflight: \${model_dir}; sha=\${observed_sha}/\${expected_sha} files=\${observed_files}/\${expected_files} bytes=\${observed_bytes}/\${expected_bytes}" >&2; exit 1;
      }
    }
    snapshot_model() {
      local model_name="\$1" json_key="\$2"
      local source="/weights/dorado/2.1.2/\${model_name}" target="sealed_models/\${model_name}"
      local expected_sha expected_files expected_bytes
      expected_sha="\$(jq -r "\${json_key}.aggregate_sha256" dorado_preflight.json)"
      expected_files="\$(jq -r "\${json_key}.files" dorado_preflight.json)"
      expected_bytes="\$(jq -r "\${json_key}.bytes" dorado_preflight.json)"
      verify_model_tree "\${source}" "\${expected_sha}" "\${expected_files}" "\${expected_bytes}" "\${json_key}"
      # The selected dependency/bind owner, not file mode or the client,
      # supplies retained authority for a concrete publisher-owned generation.
      if [[ "\$(jq -r "\${json_key}.retained // false" dorado_preflight.json)" == true ]]; then
        ln -s -- "\${source}" "\${target}"
      else
        mkdir -p "\${target}"; cp -a --reflink=auto "\${source}/." "\${target}/"
      fi
    }

    runtime_expected="\$(jq -r '.runtime.assets.runtime_sif.sha256' dorado_preflight.json)"
    # Preflight hashed this image and recorded its version; the same version is not hashed again.
    runtime_version="\$(jq -r '.runtime.assets.runtime_sif.file_version // empty' dorado_preflight.json)"
    if [[ -n "\${runtime_version}" && "\$(stat -Lc '%s:%.9Y:%.9Z' /runtime/dorado.sif)" == "\${runtime_version}" ]]; then
      runtime_observed="\${runtime_expected}"
    else
      runtime_observed="\$(sha256sum /runtime/dorado.sif | cut -d' ' -f1)"
    fi
    [[ "\${runtime_observed}" == "\${runtime_expected}" ]] || { echo 'Dorado runtime changed after preflight' >&2; exit 1; }

    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"
    pod5_source=${doradoShellQuote(pod5_dir)}
    retained_pod5="\$(jq -r '.inputs.retained // false' dorado_preflight.json)"
    source_format="\$(jq -r '.inputs.source_format // "pod5"' dorado_preflight.json)"
    mkdir -p sealed_pod5 sealed_models
    if [[ "\${source_format}" == "fast5" ]]; then
      while IFS=\$'\t' read -r relative expected_sha expected_bytes; do
        [[ "\${relative}" != /* && "\${relative}" != *'..'* ]]
        source_file="\${pod5_source}/\${relative}"
        [[ -f "\${source_file}" && ! -L "\${source_file}" ]]
        [[ "\$(sha256sum "\${source_file}" | cut -d' ' -f1)" == "\${expected_sha}" && "\$(stat -c %s "\${source_file}")" == "\${expected_bytes}" ]] || { echo "FAST5 input changed after preflight: \${relative}" >&2; exit 1; }
      done < <(jq -r '.inputs.fast5_conversion.fast5_files[] | [.relative_path,.sha256,.bytes] | @tsv' dorado_preflight.json)
      python3 "${codeRoot}/scripts/convert_fast5_to_pod5.py" \\
        --input "\${pod5_source}" \\
        --output-dir "\$PWD/sealed_pod5" \\
        --provenance "\$PWD/sealed_fast5_conversion.json"
      find sealed_pod5 -type f -iname '*.pod5' -print -quit | grep -q . || { echo 'FAST5 conversion produced no POD5 files' >&2; exit 1; }
    else
      while IFS=\$'\t' read -r relative expected_sha expected_bytes expected_version; do
        [[ "\${relative}" != /* && "\${relative}" != *'..'* ]]
        source_file="\${pod5_source}/\${relative}"; target_file="sealed_pod5/\${relative}"
        [[ -f "\${source_file}" && ! -L "\${source_file}" ]]
        # Preflight hashed this file and recorded its version; the same version is not hashed again.
        same_version=false
        if [[ -n "\${expected_version}" && "\$(stat -Lc '%s:%.9Y:%.9Z' "\${source_file}")" == "\${expected_version}" ]]; then same_version=true; fi
        [[ "\${same_version}" == true ]] || [[ "\$(sha256sum "\${source_file}" | cut -d' ' -f1)" == "\${expected_sha}" && "\$(stat -c %s "\${source_file}")" == "\${expected_bytes}" ]] || { echo "POD5 input changed after preflight: \${relative}" >&2; exit 1; }
        mkdir -p "\$(dirname "\${target_file}")"
        if [[ "\${retained_pod5}" == true ]]; then
          # Keep the owned source's ctime-bound receipt intact (no hardlink/chmod).
          ln -s -- "\$(readlink -f -- "\${source_file}")" "\${target_file}"
        else
          ngs_input_snapshot "\${source_file}" "\${target_file}" false
        fi
        # A retained file is used in place, so there is no copy to check; a copy is hashed once.
        [[ "\${retained_pod5}" == true && "\${same_version}" == true ]] || [[ "\$(sha256sum "\${target_file}" | cut -d' ' -f1)" == "\${expected_sha}" ]] || { echo "POD5 snapshot identity mismatch: \${relative}" >&2; exit 1; }
      done < <(jq -r '.inputs.files[] | [.relative_path,.sha256,.bytes,(.file_version // "")] | @tsv' dorado_preflight.json)
    fi

    if [[ -n "\${pair_relative}" ]]; then
      pair_sha="\$(jq -r '.pairs.sha256' dorado_preflight.json)"; pair_source="\${pod5_source}/\${pair_relative}"; pair_target="sealed_pod5/\${pair_relative}"
      [[ -f "\${pair_source}" && ! -L "\${pair_source}" && "\$(sha256sum "\${pair_source}" | cut -d' ' -f1)" == "\${pair_sha}" ]] || { echo 'duplex pair file changed after preflight' >&2; exit 1; }
      mkdir -p "\$(dirname "\${pair_target}")"; cp --reflink=auto "\${pair_source}" "\${pair_target}"
      [[ "\$(sha256sum "\${pair_target}" | cut -d' ' -f1)" == "\${pair_sha}" ]] || { echo 'duplex pair snapshot identity mismatch' >&2; exit 1; }
    fi
    if [[ -n "\${sample_relative}" ]]; then
      sample_sha="\$(jq -r '.barcoding.sample_sheet.sha256' dorado_preflight.json)"; sample_source="\${pod5_source}/\${sample_relative}"; sample_target="sealed_pod5/\${sample_relative}"
      [[ -f "\${sample_source}" && ! -L "\${sample_source}" && "\$(sha256sum "\${sample_source}" | cut -d' ' -f1)" == "\${sample_sha}" ]] || { echo 'sample sheet changed after preflight' >&2; exit 1; }
      mkdir -p "\$(dirname "\${sample_target}")"; cp --reflink=auto "\${sample_source}" "\${sample_target}"
      [[ "\$(sha256sum "\${sample_target}" | cut -d' ' -f1)" == "\${sample_sha}" ]] || { echo 'sample-sheet snapshot identity mismatch' >&2; exit 1; }
    fi
    snapshot_model "\${model_id}" '.runtime.assets.models.base'
    dq='"'
    for mod_model_id in "\${mod_model_ids[@]}"; do snapshot_model "\${mod_model_id}" ".runtime.assets.models.modified_bases[\${dq}\${mod_model_id}\${dq}]"; done
    if [[ "\${mode}" == duplex ]]; then stereo_model_id="\$(jq -r '.selection.stereo_model_id' dorado_preflight.json)"; snapshot_model "\${stereo_model_id}" '.runtime.assets.models.stereo'; fi

    visible_gpus="\${CUDA_VISIBLE_DEVICES:-0}"
    IFS=',' read -r -a gpu_ids <<<"\${visible_gpus}"
    device_indices="\${device#cuda:}"
    if [[ "\${device}" != cpu && "\${device_indices}" != all ]]; then
      declare -A selected_logical=()
      IFS=',' read -r -a logical_ids <<<"\${device_indices}"
      for logical_id in "\${logical_ids[@]}"; do
        if (( logical_id < 0 || logical_id >= \${#gpu_ids[@]} )) || [[ -n "\${selected_logical[\${logical_id}]:-}" ]]; then
          echo "Dorado device selection \${device} is invalid for \${#gpu_ids[@]} visible GPU(s)" >&2
          exit 1
        fi
        selected_logical["\${logical_id}"]=1
      done
    fi

    pod5_root="\$PWD/sealed_pod5"
    base_model="\$PWD/sealed_models/\${model_id}"
    [[ -d "\${base_model}" ]]
    command=(dorado)
    if [[ "\${mode}" == duplex ]]; then command+=(duplex); else command+=(basecaller); fi
    command+=("\${base_model}" "\${pod5_root}" --recursive --models-directory "\$PWD/sealed_models" --batchsize "\${batch_size}" --device "\${device}")
    if [[ "\${mode}" == simplex ]]; then command+=(--min-qscore "\${min_qscore}"); fi
    if [[ -n "\${pair_relative}" ]]; then command+=(--pairs "\${pod5_root}/\${pair_relative}"); fi
    if [[ -n "\${barcode_kit}" ]]; then command+=(--kit-name "\${barcode_kit}"); fi
    if [[ -n "\${barcode_kit}" && "\${barcode_both_ends}" == true ]]; then command+=(--barcode-both-ends); fi
    sample_sheet_file=""
    if [[ -n "\${sample_relative}" ]]; then sample_sheet_file="\${pod5_root}/\${sample_relative}"; fi
    if jq -e '.barcoding.sample_sheet.content' dorado_preflight.json >/dev/null; then
      # A sheet kept apart from the POD5 files, or completed from them, travels inside the preflight record.
      jq -j '.barcoding.sample_sheet.content' dorado_preflight.json > sample_sheet.csv
      [[ "\$(sha256sum sample_sheet.csv | cut -d' ' -f1)" == "\$(jq -r '.barcoding.sample_sheet.sha256' dorado_preflight.json)" ]] || { echo 'sample sheet differs from the preflight record' >&2; exit 1; }
      sample_sheet_file="\$PWD/sample_sheet.csv"
    fi
    if [[ -n "\${sample_sheet_file}" ]]; then command+=(--sample-sheet "\${sample_sheet_file}"); fi
    if (( \${#mod_model_ids[@]} )); then
      mod_model_paths=()
      for mod_model_id in "\${mod_model_ids[@]}"; do mod_model_paths+=("\$PWD/sealed_models/\${mod_model_id}"); done
      command+=(--modified-bases-models "\$(IFS=,; echo "\${mod_model_paths[*]}")")
    fi
    source ${doradoShellQuote(params.code_root + '/scripts/dorado_supports_option.sh')}
    if [[ "\${molecule}" == dna && "\${mode}" == simplex && "\${trim_adapters}" == false ]]; then
      dorado_supports_option dorado basecaller --no-trim || { echo 'locked Dorado runtime lacks --no-trim' >&2; exit 1; }
      command+=(--no-trim)
    fi
    if [[ '${summaryRequested}' == 'true' && "\${mode}" == simplex ]] && dorado_supports_option dorado basecaller --emit-summary; then command+=(--emit-summary); fi
    emit_moves='${movesRequested}'
    if [[ "\${emit_moves}" == true ]]; then
      [[ "\${mode}" == simplex ]] || { echo 'move-tag emission is not qualified for duplex' >&2; exit 1; }
      dorado_supports_option dorado basecaller --emit-moves || { echo 'locked Dorado runtime lacks --emit-moves' >&2; exit 1; }
      command+=(--emit-moves)
    fi
    if [[ '${polyARequested}' == 'true' ]]; then
      [[ "\${mode}" == simplex ]] || { echo 'poly(A) estimation is a simplex basecalling option' >&2; exit 1; }
      dorado_supports_option dorado basecaller --estimate-poly-a || { echo 'locked Dorado runtime lacks --estimate-poly-a' >&2; exit 1; }
      command+=(--estimate-poly-a)
      if [[ '${polyAPlasmid}' == 'true' ]]; then
        printf '[anchors]\\nplasmid_front_flank = "%s"\\nplasmid_rear_flank = "%s"\\n' '${polyAFront}' '${polyARear}' > poly_a_config.toml
        command+=(--poly-a-config "\$PWD/poly_a_config.toml")
      fi
    fi

    : > basecall.log
    "\${command[@]}" > calls.bam 2>> basecall.log
    samtools quickcheck -u -v calls.bam
    if [[ -f sequencing_summary.txt ]]; then mv sequencing_summary.txt sequencing_summary.tsv; fi
    calls_sha="\$(sha256sum calls.bam | cut -d' ' -f1)"
    preflight_sha="\$(sha256sum dorado_preflight.json | cut -d' ' -f1)"
    read_inventory_sha256="\$(samtools view calls.bam | awk '
      BEGIN { mv=0; ts=0; ns=0; dx1=0; dx0=0; dxn1=0 }
      {
        print \$1
        has_mv=0; has_ts=0; has_ns=0; has_dx1=0; has_dx0=0; has_dxn1=0
        for (i=12; i<=NF; i++) {
          if (\$i ~ /^mv:B:/) has_mv=1
          if (\$i ~ /^ts:i:/) has_ts=1
          if (\$i ~ /^ns:i:/) has_ns=1
          if (\$i == "dx:i:1") has_dx1=1
          if (\$i == "dx:i:0") has_dx0=1
          if (\$i == "dx:i:-1") has_dxn1=1
        }
        mv+=has_mv; ts+=has_ts; ns+=has_ns; dx1+=has_dx1; dx0+=has_dx0; dxn1+=has_dxn1
      }
      END { printf "%.0f %s %s %s %s %s %s\\n", NR, mv, ts, ns, dx1, dx0, dxn1 > "calls.accounting.tmp" }
    ' | LC_ALL=C sort | sha256sum | cut -d' ' -f1)"
    read -r read_count mv_tag_count ts_tag_count ns_tag_count duplex_dx1 simplex_dx0 simplex_parent_dx_neg1 < calls.accounting.tmp
    rm -f calls.accounting.tmp
    if [[ "\${emit_moves}" == true ]] && (( mv_tag_count != read_count || ts_tag_count != read_count || ns_tag_count != read_count )); then
      echo "Dorado move-tag contract incomplete: reads=\${read_count} mv=\${mv_tag_count} ts=\${ts_tag_count} ns=\${ns_tag_count}" >&2; exit 1
    fi
    if [[ "\${mode}" == duplex ]]; then
      (( read_count > 0 && duplex_dx1 > 0 )) || { echo "Dorado duplex output lacks authoritative dx:i:1 calls (reads=\${read_count} dx1=\${duplex_dx1} dx0=\${simplex_dx0} dx-1=\${simplex_parent_dx_neg1})" >&2; exit 1; }
    else
      duplex_dx1=0
      simplex_dx0=0
      simplex_parent_dx_neg1=0
    fi
    jq -n --arg schema 'biomodstack.dorado_runtime_provenance.v1' --arg mode "\${mode}" --arg model_id "\${model_id}" --arg calls_sha256 "\${calls_sha}" --arg preflight_sha256 "\${preflight_sha}" --arg runtime_sha256 "\${runtime_observed}" --arg read_inventory_sha256 "\${read_inventory_sha256}" --argjson emit_moves "\${emit_moves}" --argjson read_count "\${read_count}" --argjson mv_tag_count "\${mv_tag_count}" --argjson ts_tag_count "\${ts_tag_count}" --argjson ns_tag_count "\${ns_tag_count}" --argjson duplex_dx1 "\${duplex_dx1}" --argjson simplex_dx0 "\${simplex_dx0}" --argjson simplex_parent_dx_neg1 "\${simplex_parent_dx_neg1}" '{schema:\$schema,mode:\$mode,model_id:\$model_id,preflight_sha256:\$preflight_sha256,runtime_sha256:\$runtime_sha256,emit_moves:\$emit_moves,calls_bam:{sha256:\$calls_sha256,read_count:\$read_count,read_inventory_sha256:\$read_inventory_sha256,move_tags:{mv:\$mv_tag_count,ts:\$ts_tag_count,ns:\$ns_tag_count},duplex_dx1:\$duplex_dx1,simplex_dx0:\$simplex_dx0,simplex_parent_dx_neg1:\$simplex_parent_dx_neg1},network:"denied_by_namespace",model_download:"denied_by_namespace_and_sealed_models"}' > dorado_runtime_provenance.json
    if command -v python3 >/dev/null 2>&1 && [[ -f "${codeRoot}/scripts/build_ont_read_report.py" ]]; then
      if python3 "${codeRoot}/scripts/build_ont_read_report.py" \\
        --bam calls.bam \\
        --output read_report.json \\
        --bam-sha256 "\${calls_sha}" \\
        --artifact-kind basecall_bam \\
        --molecule-type "\${molecule}" >> basecall.log 2>&1; then
        chmod 0444 read_report.json
      else
        rm -f read_report.json
      fi
    fi
    """
}

include { ngsResultPublishMode } from './publication'

process DoradoDemux {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/demux", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name ==~ /.*\.bam$/ ? name : null }
    publishDir "${params.out_dir}/demux", mode: 'copy', saveAs: { name -> name == 'demux' || name ==~ /.*\.bam$/ ? null : name }
    tag 'dorado-demux'

    input:
    path bam
    path preflight_json

    output:
    env published_directory, emit: directory
    path "demux/**", type: 'file', hidden: true, emit: publication_files
    path "demux_manifest.json", emit: manifest
    path "per_barcode_units.json", emit: units
    path "demux.log", emit: log

    script:
    """
    set -euo pipefail
    export published_directory="\$PWD/demux"
    [[ "\$(jq -r '.schema' ${doradoShellQuote(preflight_json)})" == 'biomodstack.dorado_preflight.v1' ]]
    [[ "\$(jq -r '.selection.mode' ${doradoShellQuote(preflight_json)})" == 'simplex' ]]
    [[ -n "\$(jq -r '.barcoding.kit // empty' ${doradoShellQuote(preflight_json)})" ]]
    mkdir -p demux
    dorado demux --no-classify --threads ${task.cpus} --output-dir demux ${doradoShellQuote(bam)} > demux.log 2>&1
    shopt -s globstar nullglob
    declare -A alias_to_barcode=()
    declare -A barcode_to_alias=()
    while IFS=\$'\t' read -r alias canonical_barcode; do
      if [[ -n "\${alias}" && -n "\${canonical_barcode}" ]]; then
        alias_to_barcode["\${alias}"]="\${canonical_barcode}"
        barcode_to_alias["\${canonical_barcode}"]="\${alias}"
      fi
    done < <(jq -r '.barcoding.sample_sheet.assignments[]? | [.alias,.barcode] | @tsv' ${doradoShellQuote(preflight_json)})
    is_canonical_label() {
      local value="\$1"
      [[ "\${value}" == 'unclassified' || "\${value}" =~ ^barcode(0[1-9]|[1-8][0-9]|9[0-6])\$ ]]
    }
    canonical_label() {
      local candidate="\$1" filename stem parent category mapped
      filename="\${candidate##*/}"
      stem="\${filename%.bam}"
      parent="\${candidate%/*}"; category="\${parent%/*}"
      parent="\${parent##*/}"; category="\${category##*/}"
      # Dorado 2.x writes chunked BAMs below bam_pass/<barcode-or-alias>.
      # Match that native directory boundary, never a substring of a read/run ID.
      if [[ "\${category}" != bam_pass && "\${category}" != bam_fail ]]; then parent=''; fi
      for segment in "\${filename}" "\${stem}" "\${parent}"; do
        [[ -n "\${segment}" ]] || continue
        if is_canonical_label "\${segment}"; then printf '%s\n' "\${segment}"; return 0; fi
        mapped="\${alias_to_barcode[\${segment}]:-}"
        if is_canonical_label "\${mapped}"; then printf '%s\n' "\${mapped}"; return 0; fi
      done
      echo "CRITICAL_FAILURE: UNKNOWN_DEMUX_LABEL candidate=\${candidate}" >&2
      return 1
    }
    source_bams=(demux/**/*.bam)
    if (( \${#source_bams[@]} == 0 )); then echo 'Dorado demux emitted no BAM units' >&2; exit 1; fi
    labels=()
    for source_bam in "\${source_bams[@]}"; do
      [[ -L "\${source_bam}" ]] && { echo 'demux symlink forbidden' >&2; exit 1; }
      samtools quickcheck -u -v "\${source_bam}"
      chmod 0444 "\${source_bam}"
      if ! source_label="\$(canonical_label "\${source_bam}")"; then
        echo "CRITICAL_FAILURE: UNKNOWN_DEMUX_LABEL" >&2
        exit 86
      fi
      labels+=("\${source_label}")
    done
    mapfile -t labels < <(printf '%s\n' "\${labels[@]}" | sort -u)
    source_calls_sha="\$(sha256sum ${doradoShellQuote(bam)} | cut -d' ' -f1)"
    source_read_count="\$(samtools view -c ${doradoShellQuote(bam)})"
    preflight_sha="\$(sha256sum ${doradoShellQuote(preflight_json)} | cut -d' ' -f1)"
    mkdir -p demux/units demux/manifests
    units='[]'; total=0
    for label in "\${labels[@]}"; do
      label_bams=()
      for source_bam in "\${source_bams[@]}"; do
        if ! source_label="\$(canonical_label "\${source_bam}")"; then
          echo "CRITICAL_FAILURE: UNKNOWN_DEMUX_LABEL" >&2
          exit 86
        fi
        [[ "\${source_label}" == "\${label}" ]] && label_bams+=("\${source_bam}")
      done
      unit_bam="demux/units/\${label}.bam"
      if (( \${#label_bams[@]} == 1 )); then chmod 0444 "\${label_bams[0]}"; ln "\${label_bams[0]}" "\${unit_bam}"; else samtools merge -u -f "\${unit_bam}" "\${label_bams[@]}"; chmod 0444 "\${unit_bam}"; fi
      samtools quickcheck -u -v "\${unit_bam}"
      reads="\$(samtools view -c "\${unit_bam}")"; sha="\$(sha256sum "\${unit_bam}" | cut -d' ' -f1)"
      sample_alias="\${barcode_to_alias[\${label}]:-}"
      unit_manifest="demux/manifests/\${label}.json"
      jq -n --arg schema 'biomodstack.dorado_barcode_unit.v1' --arg unit_id "\${label}" --arg sample_alias "\${sample_alias}" --arg bam_path "\${unit_bam}" --arg bam_sha256 "\${sha}" --arg source_calls_sha256 "\${source_calls_sha}" --arg preflight_sha256 "\${preflight_sha}" --argjson read_count "\${reads}" '{schema:\$schema,unit_id:\$unit_id,sample_alias:(if \$sample_alias == "" then null else \$sample_alias end),bam_path:\$bam_path,bam_sha256:\$bam_sha256,read_count:\$read_count,source_calls_sha256:\$source_calls_sha256,preflight_sha256:\$preflight_sha256}' > "\${unit_manifest}"
      unit_manifest_sha="\$(sha256sum "\${unit_manifest}" | cut -d' ' -f1)"
      item="\$(jq -n --arg unit_id "\${label}" --arg sample_alias "\${sample_alias}" --arg bam_path "\${unit_bam}" --arg bam_sha256 "\${sha}" --arg unit_manifest_path "\${unit_manifest}" --arg unit_manifest_sha256 "\${unit_manifest_sha}" --arg source_calls_sha256 "\${source_calls_sha}" --arg preflight_sha256 "\${preflight_sha}" --argjson read_count "\${reads}" '{unit_id:\$unit_id,sample_alias:(if \$sample_alias == "" then null else \$sample_alias end),bam_path:\$bam_path,bam_sha256:\$bam_sha256,unit_manifest_path:\$unit_manifest_path,unit_manifest_sha256:\$unit_manifest_sha256,read_count:\$read_count,source_calls_sha256:\$source_calls_sha256,preflight_sha256:\$preflight_sha256,resubmission_params:{bam_path:\$bam_path,barcode_unit:\$unit_id,sample_alias:(if \$sample_alias == "" then null else \$sample_alias end)}}')"
      units="\$(jq --argjson item "\${item}" '. + [\$item]' <<<"\${units}")"; total=\$((total + reads))
    done
    (( total == source_read_count )) || { echo "demux read-count parity failed: source=\${source_read_count} units=\${total}" >&2; exit 1; }
    jq -n --arg schema 'biomodstack.dorado_demux.v1' --arg source 'dorado_basecaller_inline' --arg preflight_sha256 "\${preflight_sha}" --arg source_calls_sha256 "\${source_calls_sha}" --argjson source_read_count "\${source_read_count}" --argjson total_reads "\${total}" --argjson units "\${units}" '{schema:\$schema,barcode_classification_source:\$source,preflight_sha256:\$preflight_sha256,source_calls:{sha256:\$source_calls_sha256,read_count:\$source_read_count},total_reads:\$total_reads,units:\$units}' > demux_manifest.json
    jq -n --arg schema 'biomodstack.dorado_barcode_units.v1' --argjson units "\${units}" '{schema:\$schema,units:\$units}' > per_barcode_units.json
    """
}
