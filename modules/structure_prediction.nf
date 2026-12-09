// Structure Prediction from Sequence


// Closed outputs retain independent names. The existing Nextflow publisher
// also runs on cache hits; only cross-filesystem exports need new payload bytes.
def structurepredictionPublishMode(workDir, outputDir) {
    def destination = file(outputDir).toAbsolutePath()
    while (!java.nio.file.Files.exists(destination)) destination = destination.parent
    java.nio.file.Files.getFileStore(workDir) == java.nio.file.Files.getFileStore(destination) ? 'link' : 'copy'
}


// Modules for predicting 3D protein structure directly from amino acid sequence
// Supported predictors: Boltz-2, Protenix, OpenDDE v2, ESMFold2


import groovy.json.JsonOutput
import groovy.json.JsonSlurper


include { ProtenixPredict ; ProtenixPredictBatch ; ProtenixFromComplex ; ProtenixFromComplexBatch ; PrepProtenixComplex ; useColabfoldCudaForProtenix ; protenixComplexFinalizesGeometry } from './protenix.nf'
include { OpenDDEPredict ; OpenDDEPredictBatch ; OpenDDEFromComplex ; OpenDDEFromComplexBatch ; PrepOpenDDEComplex ; useColabfoldCudaForOpenDDE } from './opendde.nf'
include { ESMFold2Predict ; ESMFold2PredictBatch ; useColabfoldCudaForESMFold2 } from './esmfold2.nf'
include { ESMFold2MSAPredict ; ESMFold2MSAPredictBatch ; esmfold2ContractInputs ; esmfold2ComponentDocument } from './esmfold2.nf'


def resolveBooleanParam(value, defaultValue) {
    if (value == null) {
        return defaultValue
    }
    if (value instanceof Boolean) {
        return value
    }
    return value.toString().equalsIgnoreCase('true')
}


def useColabfoldCudaForBoltz2(config) {
    def raw = config.containsKey('use_colabfold_cuda_boltz2') && config.use_colabfold_cuda_boltz2 != null
        ? config.use_colabfold_cuda_boltz2
        : (config.containsKey('use_colabfold_cuda') ? config.use_colabfold_cuda : false)
    if (!resolveBooleanParam(raw, false)) return false
    if (resolveBooleanParam(config.boltz_use_potentials, false)) return false
    if (resolveBooleanParam(config.boltz_predict_affinity, false)) return false
    if (config.boltz_method != null && config.boltz_method.toString().trim()) return false
    if (config.boltz_extra_config != null && config.boltz_extra_config.toString().trim()) return false
    return true
}


def collectRegularFilesWithSuffix(rootDir, suffixes) {
    def matches = []
    def stream = java.nio.file.Files.walk(rootDir)
    try {
        stream.forEach { p ->
            if (java.nio.file.Files.isRegularFile(p, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
                def lower = p.fileName.toString().toLowerCase()
                if (suffixes.any { lower.endsWith(it) }) {
                    matches << p
                }
            }
        }
    } finally {
        stream.close()
    }
    return matches.sort { it.toString() }
}


def hasDistinctComplexTaskNames(rows) {
    def seen = [] as Set
    for (def row : rows) {
        def jsonFile = row[1]
        def parsed = new JsonSlurper().parse(jsonFile.toFile())
        def tasks = parsed instanceof List ? parsed : [parsed]
        if (tasks.isEmpty()) return false
        for (def task : tasks) {
            def tname = (task instanceof Map ? task.name : null)?.toString()?.trim()
            if (!tname || !seen.add(tname)) return false
        }
    }
    return true
}


// The task-produced manifest owns native keys; paths only prove exact membership.
// Keep this on the existing canonical channel, before any staging/flattening.
def protenixManifestProducerOutputs(outputs, sequenceInput, expectedMethod = 'protenix') {
    def producerLabel = expectedMethod == 'protenix' ? 'Protenix' : expectedMethod
    return outputs.flatMap { rawOutput ->
        def values = rawOutput instanceof Collection ? rawOutput as List : [rawOutput]
        if (values.size() != 3) {
            throw new IllegalArgumentException(producerLabel + ' producer requires task-coupled manifest identity')
        }
        def authority = values[0]
        def metadataFields = [
            'producer_artifact_id', 'producer_artifact_key', 'producer_sample',
            'producer_sequence', 'producer_fold', 'producer_rank',
            'producer_submission_id', 'producer_submission_name', 'original_submission_identity',
        ] as Set
        if (sequenceInput && (!(authority instanceof Map) ||
            (authority.keySet() as Set) != metadataFields ||
            authority.producer_artifact_id != authority.producer_artifact_key ||
            authority.producer_sample != authority.producer_artifact_id ||
            !(authority.producer_artifact_key instanceof String) ||
            !(authority.producer_artifact_key ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/))) {
            throw new IllegalArgumentException('typed sequence producer output metadata is invalid')
        }
        def manifestPath = values[1].toAbsolutePath().normalize()
        if (manifestPath.fileName.toString() != 'producer_candidates.json' ||
            !java.nio.file.Files.isRegularFile(manifestPath, java.nio.file.LinkOption.NOFOLLOW_LINKS) ||
            manifestPath.toRealPath() != manifestPath) {
            throw new IllegalArgumentException('Protenix producer manifest is not a task-owned regular file')
        }
        def manifest = new JsonSlurper().parse(manifestPath)
        def schemaName = sequenceInput ? 'sequence_structure_producer_candidates' : 'structure_producer_candidates'
        if (!(manifest instanceof Map) || manifest.schema_name != schemaName ||
            manifest.schema_version != 1 || !(manifest.candidates instanceof Collection)) {
            throw new IllegalArgumentException('Protenix producer candidate manifest is invalid')
        }
        def predictedFiles = values[2] instanceof Collection ? values[2] as List : [values[2]]
        if (!predictedFiles || manifest.candidates.size() != predictedFiles.size()) {
            throw new IllegalArgumentException('Protenix producer manifest/file set is incomplete')
        }
        def byKey = [:]
        manifest.candidates.each { record ->
            def key = record instanceof Map ? record.producer_output_key : null
            if (!(key instanceof String) || !key || key.startsWith('/') || key.contains('\\') ||
                key.split('/', -1).any { it in ['', '.', '..'] } || byKey.containsKey(key) ||
                record.producer_method != expectedMethod ||
                !(record.producer_artifact_sha256 instanceof String) ||
                !(record.producer_artifact_sha256 ==~ /[0-9a-f]{64}/)) {
                throw new IllegalArgumentException('Protenix producer manifest contains invalid or duplicate identity')
            }
            if (sequenceInput) {
                if (metadataFields.any { !record.containsKey(it) || record[it] != authority[it] }) {
                    throw new IllegalArgumentException('Protenix producer metadata disagrees with sequence input')
                }
            } else if (record.producer_sample != (authority == null ? null : authority.toString())) {
                throw new IllegalArgumentException('Protenix producer sample disagrees with scheduler input')
            }
            byKey[key] = record
        }
        def predictionsRoot = manifestPath.parent.resolve('predictions')
        def boundKeys = [] as Set
        predictedFiles.collect { predicted ->
            def source = predicted.toAbsolutePath().normalize()
            if (!source.startsWith(predictionsRoot) ||
                !java.nio.file.Files.isRegularFile(source, java.nio.file.LinkOption.NOFOLLOW_LINKS) ||
                source.toRealPath() != source) {
                throw new IllegalArgumentException('Protenix producer output escaped its task predictions root')
            }
            def relative = predictionsRoot.relativize(source).toString().replace('\\', '/')
            def key = sequenceInput ? "${authority.producer_artifact_key}/${relative}".toString() : relative
            def record = byKey[key]
            def name = relative.toLowerCase()
            def sourceFormat = name.endsWith('.pdb') || name.endsWith('.ent') ? 'pdb' :
                (name.endsWith('.cif') || name.endsWith('.mmcif') ? 'mmcif' : null)
            if (record == null || !boundKeys.add(key) || sourceFormat == null || record.source_format != sourceFormat) {
                throw new IllegalArgumentException('Protenix producer metadata does not bind one emitted file and format')
            }
            def digest = java.security.MessageDigest.getInstance('SHA-256')
            source.toFile().withInputStream { stream ->
                byte[] buffer = new byte[1024 * 1024]
                int count
                while ((count = stream.read(buffer)) != -1) digest.update(buffer, 0, count)
            }
            if (record.producer_artifact_sha256 != digest.digest().encodeHex().toString()) {
                throw new IllegalArgumentException('Protenix producer source SHA256 disagrees with manifest')
            }
            tuple(new LinkedHashMap(record as Map), predicted)
        }
    }
}


def canonicalProducerOutputs(outputs, producerMethod) {
    if (producerMethod in ['protenix', 'opendde']) {
        return protenixManifestProducerOutputs(outputs, true, producerMethod)
    }
    def outputRoots = [
        esmfold2: '/esmfold2_results/',
    ]
    if (!outputRoots.containsKey(producerMethod)) {
        throw new IllegalArgumentException('typed sequence producer method is unsupported')
    }
    return outputs.flatMap { rawOutput ->
        def values = rawOutput instanceof Collection ? rawOutput as List : [rawOutput]
        if (values.size() != 2 || !(values[0] instanceof Map)) {
            throw new IllegalArgumentException(
                "${producerMethod} sequence outputs require task-coupled typed identity"
            )
        }
        def producerMetadata = new LinkedHashMap(values[0] as Map)
        def requiredFields = [
            'producer_artifact_id', 'producer_artifact_key', 'producer_sample',
            'producer_sequence', 'producer_fold', 'producer_rank',
            'producer_submission_id', 'producer_submission_name',
            'original_submission_identity',
        ] as Set
        if (producerMetadata.containsKey('producer_components')) {
            requiredFields = (requiredFields - 'producer_sequence') + 'producer_components'
        }
        if ((producerMetadata.keySet() as Set) != requiredFields ||
            producerMetadata.producer_artifact_id != producerMetadata.producer_artifact_key ||
            producerMetadata.producer_sample != producerMetadata.producer_artifact_id) {
            throw new IllegalArgumentException('typed sequence producer output metadata is invalid')
        }
        def produced = values[1]
        def predictedFiles = produced instanceof Collection ? produced : [produced]
        if (predictedFiles.isEmpty()) {
            throw new IllegalArgumentException('typed sequence producer emitted no structures')
        }
        predictedFiles.collect { predicted ->
            def rawPath = predicted.toString().replace('\\', '/')
            def marker = outputRoots[producerMethod]
            def markerIndex = rawPath.lastIndexOf(marker)
            if (markerIndex < 0) {
                throw new IllegalArgumentException(
                    "${producerMethod} sequence output escaped its producer root"
                )
            }
            def relativeOutput = rawPath.substring(markerIndex + marker.length())
            if (!relativeOutput || relativeOutput.startsWith('/') ||
                relativeOutput.split('/').any { it in ['', '.', '..'] }) {
                throw new IllegalArgumentException('typed sequence producer output path is noncanonical')
            }
            def digest = java.security.MessageDigest.getInstance('SHA-256')
            predicted.toFile().withInputStream { stream ->
                byte[] buffer = new byte[1024 * 1024]
                int count
                while ((count = stream.read(buffer)) != -1) {
                    digest.update(buffer, 0, count)
                }
            }
            def artifactDigest = digest.digest().encodeHex().toString()
            def sourceName = relativeOutput.toLowerCase()
            def sourceFormat = sourceName.endsWith('.pdb') ? 'pdb' :
                (sourceName.endsWith('.cif') || sourceName.endsWith('.mmcif') ? 'mmcif' : null)
            if (sourceFormat == null) {
                throw new IllegalArgumentException('typed sequence producer output format is unsupported')
            }
            def record = new LinkedHashMap(producerMetadata)
            record.producer_method = producerMethod
            record.producer_output_key = "${producerMetadata.producer_artifact_key}/${relativeOutput}"
            record.producer_artifact_sha256 = artifactDigest
            record.source_format = sourceFormat
            tuple(record, predicted)
        }
    }
}


def sequenceProducerMetadata(sequence, sequenceName) {
    def sequenceValue = sequence?.toString()?.trim()
    if (!sequenceValue) {
        throw new IllegalArgumentException('sequence producer identity and sequence must be non-empty and safe')
    }
    return producerSubmissionMetadata(sequenceName) + [producer_sequence: sequenceValue]
}


// Complex input has a native component document, not a synthetic single sequence.
def producerSubmissionMetadata(sequenceName) {
    def authority = sequenceName?.toString()?.trim()
    if (!(authority ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/)) {
        throw new IllegalArgumentException('sequence producer identity and sequence must be non-empty and safe')
    }
    return [
        producer_artifact_id: authority,
        producer_artifact_key: authority,
        producer_sample: authority,
        producer_fold: null,
        producer_rank: null,
        producer_submission_id: authority,
        producer_submission_name: authority,
        original_submission_identity: [id: authority, name: authority],
    ]
}


def validateSequenceProducerMetadata(rawMetadata, sequence, sequenceName) {
    if (!(rawMetadata instanceof Map)) {
        throw new IllegalArgumentException('sequence producer metadata must be typed')
    }
    def metadata = new LinkedHashMap(rawMetadata as Map)
    def requiredFields = [
        'producer_artifact_id', 'producer_artifact_key', 'producer_sample',
        'producer_sequence', 'producer_fold', 'producer_rank',
        'producer_submission_id', 'producer_submission_name',
        'original_submission_identity',
    ] as Set
    if ((metadata.keySet() as Set) != requiredFields) {
        throw new IllegalArgumentException('sequence producer metadata fields are not exact')
    }
    ['producer_artifact_id', 'producer_artifact_key', 'producer_sample',
     'producer_sequence', 'producer_submission_id', 'producer_submission_name'].each { field ->
        if (!(metadata[field] instanceof CharSequence) || !metadata[field].toString().trim()) {
            throw new IllegalArgumentException("sequence producer ${field} is empty")
        }
        metadata[field] = metadata[field].toString().trim()
    }
    ['producer_artifact_id', 'producer_artifact_key', 'producer_sample',
     'producer_submission_id'].each { field ->
        if (!(metadata[field] ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/)) {
            throw new IllegalArgumentException("sequence producer ${field} is not a safe stable ID")
        }
    }
    if (metadata.producer_artifact_id != metadata.producer_artifact_key ||
        metadata.producer_sample != metadata.producer_artifact_id) {
        throw new IllegalArgumentException('sequence producer artifact identity fields disagree')
    }
    if (metadata.producer_sequence != sequence?.toString()?.trim()) {
        throw new IllegalArgumentException('sequence producer metadata disagrees with task sequence')
    }
    if (metadata.producer_rank != null &&
        (!(metadata.producer_rank instanceof Integer) || (metadata.producer_rank as int) < 0)) {
        throw new IllegalArgumentException('sequence producer rank is invalid')
    }
    if (metadata.producer_fold != null &&
        !(metadata.producer_fold instanceof CharSequence) && !(metadata.producer_fold instanceof Integer)) {
        throw new IllegalArgumentException('sequence producer fold is invalid')
    }
    def original = metadata.original_submission_identity
    if (!(original instanceof Map) || (original.keySet() as Set) != (['id', 'name'] as Set) ||
        original.id != metadata.producer_submission_id ||
        original.name != metadata.producer_submission_name) {
        throw new IllegalArgumentException('sequence producer original submission identity is invalid')
    }
    def taskName = sequenceName?.toString()?.trim()
    if (!(taskName ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/)) {
        throw new IllegalArgumentException('sequence producer task name is unsafe')
    }
    return metadata
}


def normalizeSequenceProducerInputs(inputChannel, complexDocument = null) {
    return inputChannel.collect(flat: false).flatMap { rawRecords ->
        def records = rawRecords ?: []
        def normalized = records.collect { rawRecord ->
            def values = rawRecord instanceof Collection ? rawRecord as List : [rawRecord]
            def metadata
            def sequence
            def sequenceName
            if (values.size() in [3, 4] && values[0] instanceof Map) {
                metadata = values[0]
                sequence = values[1]
                sequenceName = values[2]
            }
            else if (values.size() == 2) {
                sequence = values[0]
                sequenceName = values[1]
                if (complexDocument) {
                    return tuple(producerSubmissionMetadata(sequenceName) +
                        [producer_components: complexDocument], sequence.toString(), sequenceName.toString())
                }
                metadata = sequenceProducerMetadata(sequence, sequenceName)
            }
            else {
                throw new IllegalArgumentException('sequence predictor input must be a typed triple or legacy pair')
            }
            metadata = validateSequenceProducerMetadata(metadata, sequence, sequenceName)
            if (values.size() == 4) {
                metadata.remove('producer_sequence')
                metadata.producer_components = values[3]
                sequence = ''
            }
            tuple(metadata, sequence.toString(), sequenceName.toString())
        }
        def artifactIds = normalized.collect { it[0].producer_artifact_id }
        def artifactKeys = normalized.collect { it[0].producer_artifact_key }
        if (artifactIds.toSet().size() != artifactIds.size() || artifactKeys.toSet().size() != artifactKeys.size()) {
            throw new IllegalArgumentException('sequence producer identities must be unique within one input set')
        }
        normalized
    }
}


def boltzRosterCanonical(value) {
    if (value instanceof Map) {
        def sorted = new TreeMap()
        value.each { key, item -> sorted[key.toString()] = boltzRosterCanonical(item) }
        return sorted
    }
    if (value instanceof Collection) return value.collect { boltzRosterCanonical(it) }
    return value
}


def boltzInputDigest(byte[] bytes) {
    java.security.MessageDigest.getInstance('SHA-256').digest(bytes).encodeHex().toString()
}


// Placement resolves access only; sealed roster/request/result identity stays native.
def portableBoltzInputPath(value) {
    if (!System.getenv('BMS_PORTABLE_INPUT_BINDINGS')) return value.toString()
    def process = new ProcessBuilder('python3', "${params.code_root}/scripts/lib/portable_inputs.py",
        'resolve', value.toString()).start()
    def output = process.inputStream.text.trim()
    def error = process.errorStream.text
    if (process.waitFor() != 0 || !output) {
        throw new IllegalArgumentException("Boltz portable input binding failed: ${error}")
    }
    return output
}


def readBoltzLaunchAuthority() {
    if (!params.boltz_launch_authority_path || !params.boltz_launch_authority_sha256) {
        throw new IllegalArgumentException('Boltz task inventory missing launch authority')
    }
    def source = file(portableBoltzInputPath(params.boltz_launch_authority_path)).toAbsolutePath().normalize()
    def expected = file("${params.out_dir}/.boltz-launch-authority.json").toAbsolutePath().normalize()
    if ((!System.getenv('BMS_PORTABLE_INPUT_BINDINGS') && source != expected) || java.nio.file.Files.isSymbolicLink(source) ||
        java.nio.file.Files.size(source) > 2 * 1024 * 1024) {
        throw new IllegalArgumentException('Boltz task inventory foreign or oversized launch authority path')
    }
    byte[] bytes
    java.nio.file.Files.newInputStream(source, java.nio.file.LinkOption.NOFOLLOW_LINKS).withCloseable { stream ->
        bytes = stream.readNBytes(2 * 1024 * 1024 + 1)
    }
    if (bytes.length > 2 * 1024 * 1024 || boltzInputDigest(bytes) != params.boltz_launch_authority_sha256) {
        throw new IllegalArgumentException('Boltz task inventory launch hash mismatch')
    }
    // Parsing consumes the exact captured bytes whose digest was checked.
    return new JsonSlurper().parse(bytes, 'UTF-8')
}


def boltzTaskBindingBase64(namespace, owner) {
    if (params.protein_science_contract_revision != 1) return ''
    def authority = readBoltzLaunchAuthority()
    def expected = authority.tasks.findAll { it.namespace == namespace.toString() && it.owner == owner }
    if (expected.size() != 1) throw new IllegalArgumentException('Boltz task binding identity missing')
    def binding = [schema_name: 'boltz_task_binding', schema_version: 1,
        job_id: authority.job_id, attempt: authority.attempt, result_root: authority.result_root,
        launch_sha256: params.boltz_launch_authority_sha256.toString(), task: expected[0]]
    JsonOutput.toJson(boltzRosterCanonical(binding)).getBytes('UTF-8').encodeBase64().toString()
}


def checkedBoltzInputs(inputChannel, owner) {
    if (params.protein_science_contract_revision != 1) return inputChannel
    // Collect the complete EXISTING input-owner channel, never successful outputs.
    return inputChannel.collect(flat: false).flatMap { records ->
        def authority = readBoltzLaunchAuthority()
        if ((authority.keySet() as Set) != (['schema_name', 'schema_version', 'job_id', 'attempt',
                'result_root', 'request_sha256', 'tasks', 'input_files', 'model_id', 'mode'] as Set) ||
            authority.schema_name != 'boltz_launch_authority' || authority.schema_version != 1 ||
            !(authority.attempt instanceof Integer) || authority.attempt < 0 ||
            authority.job_id != params.job_id?.toString() || portableBoltzInputPath(authority.result_root) != params.out_dir?.toString()) {
            throw new IllegalArgumentException('Boltz task inventory launch binding invalid')
        }
        def captured = [:]
        authority.input_files.each { path, descriptor ->
            byte[] expected = descriptor.content_base64.toString().decodeBase64()
            byte[] actual = file(portableBoltzInputPath(path)).bytes
            if (boltzInputDigest(expected) != descriptor.sha256 || !Arrays.equals(expected, actual)) {
                throw new IllegalArgumentException('Boltz task inventory input snapshot changed')
            }
            captured[file(path).toString()] = actual
            captured[file(portableBoltzInputPath(path)).toString()] = actual
        }
        def normalized = records ?: []
        def tasks = normalized.collect { record ->
            if (owner == 'BoltzFromComplex') {
                def name = record[0].toString()
                if (!(name ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/)) {
                    throw new IllegalArgumentException('Boltz task inventory unsafe complex name')
                }
                byte[] inputBytes = captured[record[1].toString()]
                if (inputBytes == null) throw new IllegalArgumentException('Boltz task inventory foreign complex source')
                def parsed = new JsonSlurper().parse(inputBytes, 'UTF-8')
                if (!(parsed instanceof Map) || !(parsed.components instanceof Collection) || parsed.components.isEmpty()) {
                    throw new IllegalArgumentException('Boltz task inventory invalid complex input')
                }
                return [namespace: name, owner: owner, metadata: null, input_sha256: boltzInputDigest(inputBytes)]
            }
            def meta = validateSequenceProducerMetadata(record[0], record[1], record[2])
            return [namespace: meta.producer_artifact_id, owner: owner, metadata: meta,
                input_sha256: boltzInputDigest(meta.producer_sequence.toString().getBytes('UTF-8'))]
        }.sort { it.namespace }
        if (!tasks || tasks.size() > 10000 || tasks.collect { it.namespace }.toSet().size() != tasks.size() ||
            JsonOutput.toJson(boltzRosterCanonical(tasks)) != JsonOutput.toJson(boltzRosterCanonical(authority.tasks))) {
            throw new IllegalArgumentException('Boltz task inventory differs from launch authority')
        }
        // Dispatch captured bytes, not mutable source symlinks. Preserve suffixes
        // needed by the existing preparation/MSA owners.
        def frozen = [:]
        captured.each { path, content ->
            def suffix = path.toString().tokenize('.').last()
            if (!(suffix ==~ /[A-Za-z0-9]+/)) suffix = 'input'
            def target = file("${params.out_dir}/.boltz-inputs/${boltzInputDigest(content)}.${suffix}")
            java.nio.file.Files.createDirectories(target.parent)
            def temporaryInput = java.nio.file.Files.createTempFile(target.parent, '.snapshot-', '.tmp')
            java.nio.file.Files.write(temporaryInput, content)
            java.nio.file.Files.move(temporaryInput, target, java.nio.file.StandardCopyOption.REPLACE_EXISTING,
                java.nio.file.StandardCopyOption.ATOMIC_MOVE)
            frozen[path] = target
        }
        if (owner == 'BoltzFromComplex') {
            normalized.each { record ->
                def originalPath = record[1].toString()
                def definition = new JsonSlurper().parse(captured[originalPath], 'UTF-8')
                def changed = false
                definition.components.each { component ->
                    if (component.msa_path) {
                        def selector = file(component.msa_path.toString()).toString()
                        if (!frozen.containsKey(selector)) throw new IllegalArgumentException('Boltz task inventory missing component MSA snapshot')
                        component.msa_path = frozen[selector].toString()
                        changed = true
                    }
                }
                if (changed) {
                    byte[] resolvedBytes = JsonOutput.toJson(definition).getBytes('UTF-8')
                    def target = file("${params.out_dir}/.boltz-inputs/${boltzInputDigest(resolvedBytes)}.json")
                    def temporaryInput = java.nio.file.Files.createTempFile(target.parent, '.resolved-', '.tmp')
                    java.nio.file.Files.write(temporaryInput, resolvedBytes)
                    java.nio.file.Files.move(temporaryInput, target, java.nio.file.StandardCopyOption.REPLACE_EXISTING,
                        java.nio.file.StandardCopyOption.ATOMIC_MOVE)
                    frozen[originalPath] = target
                }
            }
        }
        normalized = normalized.collect { record ->
            def values = new ArrayList(record as List)
            def indices = owner == 'BoltzFromComplex' ? [1, 2] : (values.size() == 4 ? [3] : [])
            indices.each { index ->
                if (frozen.containsKey(values[index].toString())) values[index] = frozen[values[index].toString()]
            }
            tuple(*values)
        }
        def inventory = [schema_name: 'boltz_workflow_inventory', schema_version: 1,
            job_id: authority.job_id, attempt: authority.attempt, result_root: authority.result_root,
            launch_sha256: params.boltz_launch_authority_sha256.toString(), tasks: tasks]
        def destination = file("${params.out_dir}/scientific/boltz_workflow_inventory.json")
        java.nio.file.Files.createDirectories(destination.parent)
        def temporary = java.nio.file.Files.createTempFile(destination.parent, '.boltz-inventory-', '.json')
        java.nio.file.Files.write(temporary, JsonOutput.toJson(boltzRosterCanonical(inventory)).getBytes('UTF-8'))
        java.nio.file.Files.move(temporary, destination, java.nio.file.StandardCopyOption.REPLACE_EXISTING,
            java.nio.file.StandardCopyOption.ATOMIC_MOVE)
        normalized
    }
}


def sequenceCanonicalProducerOutputs(outputs, producerMethod) {
    return outputs.flatMap { producerMetadata, producerManifest, produced ->
        def manifest = new JsonSlurper().parse(producerManifest)
        if (manifest.schema_name != 'sequence_structure_producer_candidates' ||
            manifest.schema_version != 1 || !(manifest.candidates instanceof Collection)) {
            throw new IllegalArgumentException('sequence producer candidate manifest is invalid')
        }
        def predictedFiles = produced instanceof Collection ? produced : [produced]
        if (manifest.candidates.size() != predictedFiles.size()) {
            throw new IllegalArgumentException('sequence producer manifest/file set is incomplete')
        }
        def boundKeys = [] as Set
        predictedFiles.collect { predicted ->
            def rawPath = predicted.toString().replace('\\', '/')
            def marker = '/predictions/'
            def markerIndex = rawPath.lastIndexOf(marker)
            if (markerIndex < 0) {
                throw new IllegalArgumentException('sequence producer output escaped predictions root')
            }
            def relativeOutput = rawPath.substring(markerIndex + marker.length())
            def expectedOutputKey = "${producerMetadata.producer_artifact_key}/${relativeOutput}"
            def digest = java.security.MessageDigest.getInstance('SHA-256')
            predicted.toFile().withInputStream { stream ->
                byte[] buffer = new byte[1024 * 1024]
                int count
                while ((count = stream.read(buffer)) != -1) digest.update(buffer, 0, count)
            }
            def artifactDigest = digest.digest().encodeHex().toString()
            def matches = manifest.candidates.findAll { record ->
                record.producer_method == producerMethod &&
                    record.producer_artifact_id == producerMetadata.producer_artifact_id &&
                    record.producer_artifact_key == producerMetadata.producer_artifact_key &&
                    record.producer_output_key == expectedOutputKey &&
                    record.producer_artifact_sha256 == artifactDigest
            }
            if (matches.size() != 1 || !boundKeys.add(expectedOutputKey)) {
                throw new IllegalArgumentException('sequence producer metadata does not bind one emitted file')
            }
            tuple(new LinkedHashMap(matches[0] as Map), predicted)
        }
    }
}


def complexCanonicalProducerOutputs(outputs, producerMethod = 'boltz') {
    if (producerMethod in ['protenix', 'opendde']) {
        return protenixManifestProducerOutputs(outputs, false, producerMethod)
    }
    outputs.flatMap { producerSample, producerManifest, produced ->
        def manifest = new groovy.json.JsonSlurper().parse(producerManifest)
        if (manifest.schema_name != 'structure_producer_candidates' ||
            manifest.schema_version != 1 || !(manifest.candidates instanceof Collection)) {
            throw new IllegalArgumentException('complex producer candidate manifest is invalid')
        }
        def predictedFiles = produced instanceof Collection ? produced as List : [produced]
        if (manifest.candidates.size() != predictedFiles.size()) {
            throw new IllegalArgumentException('complex producer manifest/file set is incomplete')
        }
        def manifestKeys = manifest.candidates.collect { it.producer_output_key } as Set
        if (manifestKeys.size() != manifest.candidates.size()) {
            throw new IllegalArgumentException('complex producer manifest contains duplicate output keys')
        }
        def predictionsRoot = producerManifest.getParent().resolve('predictions').toAbsolutePath().normalize()
        def boundKeys = [] as Set
        def bound = predictedFiles.collect { predicted ->
            def sourcePath = predicted.toAbsolutePath().normalize()
            if (!sourcePath.startsWith(predictionsRoot)) {
                throw new IllegalArgumentException('complex producer output escaped its declared predictions root')
            }
            def outputKey = predictionsRoot.relativize(sourcePath).toString().replace('\\', '/')
            def digest = java.security.MessageDigest.getInstance('SHA-256')
            predicted.toFile().withInputStream { stream ->
                byte[] buffer = new byte[1024 * 1024]
                int count
                while ((count = stream.read(buffer)) != -1) digest.update(buffer, 0, count)
            }
            def artifactDigest = digest.digest().encodeHex().toString()
            def matches = manifest.candidates.findAll { record ->
                record.producer_output_key == outputKey &&
                    record.producer_artifact_sha256 == artifactDigest
            }
            if (matches.size() != 1) {
                throw new IllegalArgumentException('complex producer metadata does not bind one emitted file')
            }
            def record = matches[0] as Map
            if (!boundKeys.add(record.producer_output_key)) {
                throw new IllegalArgumentException('complex producer metadata binds one output more than once')
            }
            if (record.producer_sample != (producerSample == null ? null : producerSample.toString())) {
                throw new IllegalArgumentException('complex producer sample disagrees with scheduler input')
            }
            tuple(record, predicted)
        }
        if (boundKeys != manifestKeys) {
            throw new IllegalArgumentException('complex producer manifest/file set is incomplete')
        }
        bound
    }
}


// Generate MSA using local MMseqs2 database - GPU ACCELERATED!
// Uses ColabFold database via params.msa_local_db
// Hybrid scheduling: GPU when available, falls back to CPU
process GenerateLocalMSA {
    label 'CPU'
    // Runs MMseqs2 locally against UniRef30 + ColabFoldDB
    // No internet required, no API rate limits
    // GPU-accelerated when available (~5-10 sec vs ~2-3 min CPU)
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "*.a3m"
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "*_msa_quality.json"


    input:
    tuple val(sequence), val(sequence_name)


    output:
    tuple val(sequence), val(sequence_name), path("${sequence_name}.a3m"), emit: msa
    path "*_msa_quality.json", emit: quality_report, optional: true
    path "*.log"


    script:
    def dbPath = params.msa_local_db
    def cacheDir = params.msa_cache_dir
    def threads = params.msa_threads ?: 48
    def useGpu = params.msa_use_gpu != false ? "" : "--cpu-only"
    def gpuMode = params.msa_gpu_mode ?: "auto"
    def gpuThreshold = params.msa_gpu_threshold ?: 80
    def preferredGpus = params.msa_preferred_gpus ? "--preferred-gpus \"${params.msa_preferred_gpus}\"" : ""
    def excludedGpus = params.msa_excluded_gpus ? "--excluded-gpus \"${params.msa_excluded_gpus}\"" : ""
    def gpuServerMode = params.msa_gpu_server_mode ?: "persistent"
    def gpuServerWaitTimeout = params.msa_gpu_server_wait_timeout ?: 120
    def gpuServerDbLoadMode = params.msa_gpu_server_db_load_mode ?: 2
    def gpuServerStartupWait = params.msa_gpu_server_startup_wait ?: 5.0
    def msaProvider = params.msa_provider ?: "colabfold_api"
    def colabfoldApiHost = params.colabfold_api_host ?: "https://api.colabfold.com"
    def colabfoldApiMinInterval = params.colabfold_api_min_interval ?: 6.0
    def colabfoldApiPollInterval = params.colabfold_api_poll_interval ?: 6.0
    def refSeq = params.msa_reference_sequence ? "--reference-sequence \"${params.msa_reference_sequence}\"" : ""
    def forceRefresh = params.msa_force_refresh ? "--force_refresh" : ""
    def cacheOnly = params.msa_cache_only ? "--cache-only" : ""
    // MSA Quality Preset (Maximum/Balanced/Fast) - default: fast (quick search)
    def msaPreset = params.msa_preset ?: "fast"
    // MSA Quality Parameters (can override preset)
    def evalue = params.msa_evalue ? "--evalue ${params.msa_evalue}" : ""
    def sensitivity = params.msa_sensitivity ? "--sensitivity ${params.msa_sensitivity}" : ""
    def maxSeqs = params.msa_max_seqs ? "--max-seqs ${params.msa_max_seqs}" : ""
    def minSeqId = params.msa_min_seq_id ? "--min-seq-id ${params.msa_min_seq_id}" : ""
    def minCoverage = params.msa_min_coverage ? "--min-coverage ${params.msa_min_coverage}" : ""
    def taxonList = params.msa_taxon_list ? "--taxon-list \"${params.msa_taxon_list}\"" : ""
    def minDepthWarning = params.msa_min_depth_warning ?: 100
    def minDepthFail = params.msa_min_depth_fail ?: 0  // 0 = warn but don't fail
    // NEW: expansion, envdb, and iteration overrides
    def useExpand = params.msa_use_expand != null ? "--use-expand ${params.msa_use_expand ? 1 : 0}" : ""
    def useEnv = params.msa_use_env != null ? "--use-env ${params.msa_use_env ? 1 : 0}" : ""
    def numIterations = params.msa_num_iterations ? "--num-iterations ${params.msa_num_iterations}" : ""
    """
    python3 ${params.code_root}/scripts/run_local_msa.py \\
        --sequence "${sequence}" \\
        --name "${sequence_name}" \\
        --out_dir . \\
        --db_path ${dbPath} \\
        --cache_dir ${cacheDir} \\
        --threads ${threads} \\
        --gpu-mode ${gpuMode} \\
        --gpu-threshold ${gpuThreshold} \\
        --gpu-server-mode ${gpuServerMode} \\
        --gpu-server-wait-timeout ${gpuServerWaitTimeout} \\
        --gpu-server-db-load-mode ${gpuServerDbLoadMode} \\
        --gpu-server-startup-wait ${gpuServerStartupWait} \\
        --msa-provider ${msaProvider} \\
        --colabfold-api-host "${colabfoldApiHost}" \\
        --colabfold-api-min-interval ${colabfoldApiMinInterval} \\
        --colabfold-api-poll-interval ${colabfoldApiPollInterval} \\
        --preset ${msaPreset} \\
        --min-depth-warning ${minDepthWarning} \\
        --min-depth-fail ${minDepthFail} \\
        ${useGpu} \\
        ${preferredGpus} \\
        ${excludedGpus} \\
        ${refSeq} \\
        ${forceRefresh} \\
        ${cacheOnly} \\
        ${evalue} \\
        ${sensitivity} \\
        ${maxSeqs} \\
        ${minSeqId} \\
        ${minCoverage} \\
        ${taxonList} \\
        ${useExpand} \\
        ${useEnv} \\
        ${numIterations} \\
        2>&1 | tee msa_${sequence_name}.log
    """
}




process BoltzFromSequenceTask {
    label 'Boltz'
    publishDir { "${params.out_dir}/scientific/boltz/${producer_meta.producer_artifact_id}" }, mode: 'copy', pattern: 'boltz_task_binding.json', enabled: params.protein_science_contract_revision == 1
    label 'gpu'
    publishDir "${params.out_dir}/run/boltz_seq", mode: 'copy', pattern: "*.log"
    // Marked evidence stays task-scoped; legacy flattened publication is unchanged.
    publishDir { "${params.out_dir}/scientific/boltz/${producer_meta.producer_artifact_id}" }, mode: 'copy', pattern: "producer_candidates.json", enabled: params.protein_science_contract_revision == 1
    publishDir { "${params.out_dir}/scientific/boltz/${producer_meta.producer_artifact_id}" }, mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*", enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.pdb", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.cif", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.json", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.npz", enabled: params.protein_science_contract_revision == 1, saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa/*.a3m"


    input:
    tuple val(producer_meta), val(sequence), val(sequence_name)


    output:
    path 'boltz_task_binding.json'
    tuple val(producer_meta), path("producer_candidates.json"), path("predictions/*.{pdb,cif}"), emit: canonical_structures
    path "predictions/*.json", emit: jsons, optional: true
    path "predictions/*.npz", emit: native_identity_artifacts, optional: true
    path "msa/*.a3m", emit: msa, optional: true
    path "*.log"


    script:
    def recycling = (params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3)
    def sampling = (params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50)
    def numSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def producerMetadataBase64 = JsonOutput.toJson(producer_meta).bytes.encodeBase64().toString()
    def useColabfoldCuda = useColabfoldCudaForBoltz2(params)
    def boltzGpuCount = (params.boltz_gpu_count ?: 1) as Integer
    def msaDbPath = params.msa_local_db
    def msaCacheDir = params.msa_cache_dir
    def msaThreads = Math.min((params.msa_threads ?: 48) as int, Math.max(1, (task.cpus ?: 48) as int))
    def splitMemoryLimit = "${Math.max(4, Math.min(32, (task.memory?.toGiga() ?: 32) as int))}G"
    def useMsa = params.boltz_use_msa == null || params.boltz_use_msa.toString() == 'true'
    def msaForceRefresh = params.msa_force_refresh ? "true" : "false"
    """
    printf '%s' '${boltzTaskBindingBase64(producer_meta.producer_artifact_id, "BoltzFromSequenceTask")}' | base64 --decode > boltz_task_binding.json
    set -o pipefail  # Propagate exit codes through pipes


    # Setup temp directories for containerized execution
    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba yamls predictions msa
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/tmp" --keys TRITON_CACHE_DIR,NUMBA_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    export NUMBA_CACHE_DIR="\${NUMBA_CACHE_DIR:-\$PWD/tmp/numba}"
    export TRITON_CACHE_DIR="\${TRITON_CACHE_DIR:-\$PWD/tmp/triton}"


    # Write sequence to FASTA for MSA generation
    echo ">${sequence_name}" > msa/${sequence_name}.fasta
    echo "${sequence}" >> msa/${sequence_name}.fasta


    # Generate MSA locally if enabled (NO API CALLS!)
    MSA_PATH=""
    if [ "${useMsa}" = "true" ]; then
        MMSEQS="${msaDbPath}/mmseqs/bin/mmseqs"
        UNIREF_DB="${msaDbPath}/uniref30_2302_db"


        echo "Generating MSA locally using mmseqs at ${msaDbPath}..."


        # Create query database
        \${MMSEQS} createdb msa/${sequence_name}.fasta msa/query_db


        # Search against UniRef30 (split memory to avoid OOM with parallel jobs)
        mkdir -p msa/tmp
        \${MMSEQS} search msa/query_db \${UNIREF_DB} msa/result_db msa/tmp \\
            --threads ${msaThreads} -s 8.0 --max-seqs 10000 -e 0.001 --split-memory-limit ${splitMemoryLimit}


        # Convert to A3M format (use mode 2 = aligned FASTA)
        \${MMSEQS} result2msa msa/query_db \${UNIREF_DB} msa/result_db msa/${sequence_name}.a3m


        if [ -f "msa/${sequence_name}.a3m" ]; then
            # Strip null bytes - mmseqs adds trailing 0x00 that break Boltz parser
            tr -d '\\0' < msa/${sequence_name}.a3m > msa/${sequence_name}_clean.a3m
            mv msa/${sequence_name}_clean.a3m msa/${sequence_name}.a3m


            MSA_PATH=\$(readlink -f msa/${sequence_name}.a3m)
            echo "Generated local MSA: \${MSA_PATH}"
        else
            echo "WARNING: MSA generation failed, running without MSA"
        fi
    fi


    # Generate proper multi-chain YAML using Python
    # Handles colon-separated sequences (e.g., "VH_SEQ:VL_SEQ" -> chains A, B)
    python3 << 'PYEOF'
import yaml
from pathlib import Path
import os


sequence_input = "${sequence}"
sequence_name = "${sequence_name}"


# Check if MSA was generated
msa_path = None
msa_check = f"msa/{sequence_name}.a3m"
if Path(msa_check).exists():
    msa_path = str(Path(msa_check).resolve())
    print(f"Using MSA: {msa_path}")
else:
    # msa_path stays None - will use "empty" for single-sequence mode
    print("No MSA available - using single-sequence mode (msa: empty)")


# Split by colon for multi-chain input
chains = sequence_input.split(':')
chain_ids = [chr(ord('A') + i) for i in range(len(chains))]


# Build Boltz YAML structure
boltz_yaml = {"version": 1, "sequences": []}


for chain_id, chain_seq in zip(chain_ids, chains):
    entry = {
        "protein": {
            "id": [chain_id],
            "sequence": chain_seq.strip()
        }
    }
    # Use proper Boltz-2 API: msa path if available, otherwise "empty" for single-sequence mode
    if msa_path:
        entry["protein"]["msa"] = msa_path
    else:
        entry["protein"]["msa"] = "empty"  # Boltz-2 API for single-sequence mode
    boltz_yaml["sequences"].append(entry)


# Prepared task roster supplies alignments, never a worker search.
prepared_source = "${params.boltz_prepared_msa_dir ?: ''}"
if prepared_source:
    import sys
    sys.path.insert(0, "${params.code_root}")
    sys.path.insert(0, "${params.code_root}/scripts")
    from lib.portable_inputs import resolve_input_path
    from biomodstack_boltz_msa import hydrate_prepared_boltz_task
    # The sequence builder's empty/shared-MSA values are placeholders; the
    # sealed per-task chain roster, not that legacy broadcast, is authoritative.
    for entry in boltz_yaml['sequences']:
        if 'protein' in entry:
            entry['protein'].pop('msa', None)
    boltz_yaml = hydrate_prepared_boltz_task(boltz_yaml, resolve_input_path(prepared_source),
        "${params.boltz_prepared_msa_sha256 ?: ''}", task_name=sequence_name)


# Write YAML
yaml_path = f"yamls/{sequence_name}.yaml"
with open(yaml_path, "w") as f:
    yaml.dump(boltz_yaml, f, default_flow_style=False)


print(f"Generated Boltz YAML with {len(chains)} chain(s): {chain_ids}")
print(yaml.dump(boltz_yaml, default_flow_style=False))
PYEOF


    if [ "${useColabfoldCuda}" = "true" ]; then
        python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
            --input-dir ./yamls \\
            --output-dir boltz_results_yamls/predictions \\
            --flat-output-dir predictions \\
            --output-format pdb \\
            --diffusion-samples ${numSamples} \\
            --recycling-steps ${recycling} \\
            --sampling-steps ${sampling} \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            ${params.boltz_step_scale != null ? "--step-scale " + params.boltz_step_scale : ""} \\
            --gpu-count ${boltzGpuCount} \\
            --bundle /cf_weights/af3am-boltz2 \\
            --manifest-mode sequence \\
            --metadata-base64 '${producerMetadataBase64}' \\
            ${params.protein_science_contract_revision == 1 ? '--protein-science-contract-revision 1' : ''} \\
            --manifest-output producer_candidates.json \\
            2>&1 | tee boltz_seq_${sequence_name}.log
    else
        # Run Boltz-2 prediction (NO --use_msa_server - MSA is pre-computed!)
        python3 ${params.code_root}/scripts/run_boltz_wrapper.py predict \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            ./yamls/ \\
            --output_format pdb \\
            ${params.protein_science_contract_revision == 1 ? '--write_full_pae' : ''} \\
            --diffusion_samples ${numSamples} \\
            ${params.boltz_max_parallel_samples != null ? '--max_parallel_samples ' + params.boltz_max_parallel_samples : ''} \\
            --recycling_steps ${recycling} \\
            --sampling_steps ${sampling} \\
            ${params.boltz_method ? "--method '" + params.boltz_method.toString().replace("'", "'\"'\"'") + "'" : ''} \\
            ${params.boltz_use_potentials ? '--use_potentials' : ''} \\
            ${params.boltz_step_scale != null ? '--step_scale ' + params.boltz_step_scale : ''} \\
            ${params.boltz_predict_affinity ? '--sampling_steps_affinity ' + ((params.boltz_sampling_steps_affinity != null ? params.boltz_sampling_steps_affinity : 200)) + ' --diffusion_samples_affinity ' + ((params.boltz_diffusion_samples_affinity != null ? params.boltz_diffusion_samples_affinity : 5)) : ''} \\
            ${params.boltz_affinity_mw_correction ? '--affinity_mw_correction' : ''} \\
            --cache /boltzcache \\
            ${params.boltz_extra_config ?: ''} \\
            2>&1 | tee boltz_seq_${sequence_name}.log


        # Move outputs to predictions directory
        for dir in boltz_results_yamls/predictions/*/; do
            # Copy all model files
            for model_file in \${dir}/*.pdb \${dir}/*.cif; do
                if [ -f "\$model_file" ]; then cp -L -l --remove-destination "\$model_file" predictions/; fi
            done
            # Copy confidence JSON
            for json_file in \${dir}/*.json; do
                if [ -f "\$json_file" ]; then cp -L -l --remove-destination "\$json_file" predictions/; fi
            done
            # Copy affinity JSONs (generated when --sampling_steps_affinity is set)
            cp -L -l --remove-destination "\${dir}"/affinity_*.json predictions/ 2>/dev/null || :
        done


        # Output validation: fail if no structure files produced
        if [ -z "\$(ls predictions/*.pdb predictions/*.cif 2>/dev/null)" ]; then
            echo "ERROR: Boltz produced no output files"
            exit 1
        fi


        python3 ${params.code_root ?: '/app'}/scripts/write_sequence_producer_manifest.py \
            --metadata-base64 '${producerMetadataBase64}' \
            --predictions-dir predictions \
            --producer-method boltz \
            ${params.protein_science_contract_revision == 1 ? '--protein-science-contract-revision 1 --boltz-native-root boltz_results_yamls' : ''} \
            --output producer_candidates.json
    fi
    """
}


workflow BoltzFromSequence {
    take:
    input_ch


    main:
    normalized_inputs = checkedBoltzInputs(normalizeSequenceProducerInputs(input_ch), 'BoltzFromSequenceTask')
    def boltzGpuCount = (params.boltz_gpu_count ?: 1) as Integer
    def useMsa = params.boltz_use_msa == null || params.boltz_use_msa.toString() == 'true'
    def canBatch = useColabfoldCudaForBoltz2(params) && boltzGpuCount <= 1 && (!useMsa || params.boltz_prepared_msa_dir)
    def partitioned = normalized_inputs.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && rows.collect { it[2].toString() }.toSet().size() == rows.size()
        single: true
    }
    BoltzFromSequenceTask(partitioned.single.flatMap { it })
    BoltzFromSequenceBatchTask(partitioned.batched.map { rows ->
        rows.collect { producer_meta, sequence, sequence_name ->
            [
                producer_meta: producer_meta,
                sequence: sequence.toString(),
                sequence_name: sequence_name.toString(),
                binding_b64: boltzTaskBindingBase64(producer_meta.producer_artifact_id, 'BoltzFromSequenceTask'),
            ]
        }
    })
    def batch_canonical_inputs = BoltzFromSequenceBatchTask.out.batch_entries_out.flatMap { batch_entries, sci_root ->
        batch_entries.collect { entry ->
            def artId = entry.producer_meta.producer_artifact_id.toString()
            def entryRoot = sci_root.resolve(artId)
            def manifestPath = entryRoot.resolve('producer_candidates.json')
            def predFiles = collectRegularFilesWithSuffix(entryRoot.resolve('predictions'), ['.pdb', '.cif'])
            tuple(entry.producer_meta, manifestPath, predFiles)
        }
    }
    def all_canonical_inputs = BoltzFromSequenceTask.out.canonical_structures.mix(batch_canonical_inputs)
    canonical_structures = sequenceCanonicalProducerOutputs(all_canonical_inputs, 'boltz')
    canonical_pdbs = canonical_structures.filter { producer_meta, predicted ->
        predicted.toString().toLowerCase().endsWith('.pdb')
    }
    canonical_cifs = canonical_structures.filter { producer_meta, predicted ->
        def name = predicted.toString().toLowerCase()
        name.endsWith('.cif') || name.endsWith('.mmcif')
    }
    pdbs = all_canonical_inputs
        .map { producer_meta, producer_manifest, produced ->
            def files = produced instanceof Collection ? produced : [produced]
            files.findAll { it.toString().toLowerCase().endsWith('.pdb') }
        }
        .filter { !it.isEmpty() }
    cifs = all_canonical_inputs
        .map { producer_meta, producer_manifest, produced ->
            def files = produced instanceof Collection ? produced : [produced]
            files.findAll {
                def name = it.toString().toLowerCase()
                name.endsWith('.cif') || name.endsWith('.mmcif')
            }
        }
        .filter { !it.isEmpty() }


    emit:
    pdbs = pdbs
    cifs = cifs
    jsons = BoltzFromSequenceTask.out.jsons.mix(BoltzFromSequenceBatchTask.out.jsons)
    msa = BoltzFromSequenceTask.out.msa.mix(BoltzFromSequenceBatchTask.out.msa)
    canonical_structures = canonical_structures
    canonical_pdbs = canonical_pdbs
    canonical_cifs = canonical_cifs
}


// Boltz with pre-computed MSA (no rate limiting!)
process BoltzFromSequenceWithMSATask {
    label 'Boltz'
    publishDir { "${params.out_dir}/scientific/boltz/${producer_meta.producer_artifact_id}" }, mode: 'copy', pattern: 'boltz_task_binding.json', enabled: params.protein_science_contract_revision == 1
    label 'gpu'
    publishDir "${params.out_dir}/run/boltz_seq", mode: 'copy', pattern: "*.log"
    // Marked evidence stays task-scoped; legacy flattened publication is unchanged.
    publishDir { "${params.out_dir}/scientific/boltz/${producer_meta.producer_artifact_id}" }, mode: 'copy', pattern: "producer_candidates.json", enabled: params.protein_science_contract_revision == 1
    publishDir { "${params.out_dir}/scientific/boltz/${producer_meta.producer_artifact_id}" }, mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*", enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.pdb", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.cif", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.json", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.npz", enabled: params.protein_science_contract_revision == 1, saveAs: { filename -> filename.split('/')[-1] }


    input:
    tuple val(producer_meta), val(sequence), val(sequence_name), path(msa_file)


    output:
    path 'boltz_task_binding.json'
    tuple val(producer_meta), path("producer_candidates.json"), path("predictions/*.{pdb,cif}"), emit: canonical_structures
    path "predictions/*.json", emit: jsons, optional: true
    path "predictions/*.npz", emit: native_identity_artifacts, optional: true
    path "*.log"


    script:
    def recycling = (params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3)
    def sampling = (params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50)
    def numSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def producerMetadataBase64 = JsonOutput.toJson(producer_meta).bytes.encodeBase64().toString()
    def useColabfoldCuda = useColabfoldCudaForBoltz2(params)
    def boltzGpuCount = (params.boltz_gpu_count ?: 1) as Integer
    """
    printf '%s' '${boltzTaskBindingBase64(producer_meta.producer_artifact_id, "BoltzFromSequenceWithMSATask")}' | base64 --decode > boltz_task_binding.json
    set -o pipefail  # Propagate exit codes through pipes


    # Setup temp directories for containerized execution
    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba yamls predictions msa
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/tmp" --keys TRITON_CACHE_DIR,NUMBA_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    export NUMBA_CACHE_DIR="\${NUMBA_CACHE_DIR:-\$PWD/tmp/numba}"
    export TRITON_CACHE_DIR="\${TRITON_CACHE_DIR:-\$PWD/tmp/triton}"


    # CRITICAL: Copy MSA file to local directory to resolve symlinks
    # Inside containers, symlinks pointing to host paths don't work
    MSA_LOCAL="msa/\$(basename ${msa_file})"
    cp -L "${msa_file}" "\$MSA_LOCAL" 2>/dev/null || cp "${msa_file}" "\$MSA_LOCAL" 2>/dev/null || true
    MSA_PATH="\$(readlink -f \$MSA_LOCAL 2>/dev/null || realpath \$MSA_LOCAL 2>/dev/null || echo '')"
    echo "MSA file: ${msa_file} -> \$MSA_PATH"


    # Generate proper multi-chain YAML using Python
    # Handles colon-separated sequences (e.g., "VH_SEQ:VL_SEQ" -> chains A, B)
    python3 << PYEOF
import yaml
from pathlib import Path
import os


sequence_input = "${sequence}"
sequence_name = "${sequence_name}"
msa_local = os.environ.get('MSA_PATH', '') or "\$MSA_PATH"


# Check local MSA from shell variable
msa_path = None
if msa_local and msa_local.strip():
    msa_check = Path(msa_local.strip())
    if msa_check.exists():
        msa_path = str(msa_check.resolve())
        print(f"Using MSA: {msa_path}")
else:
    # Fallback: check for any .a3m in msa/ directory
    msa_files = list(Path("msa").glob("*.a3m"))
    if msa_files:
        msa_path = str(msa_files[0].resolve())
        print(f"Found MSA in msa/: {msa_path}")
    else:
        print("WARNING: No MSA file found, proceeding without MSA")


# Split by colon for multi-chain input
chains = sequence_input.split(':')
chain_ids = [chr(ord('A') + i) for i in range(len(chains))]


# Build Boltz YAML structure
boltz_yaml = {"version": 1, "sequences": []}


for chain_id, chain_seq in zip(chain_ids, chains):
    entry = {
        "protein": {
            "id": [chain_id],
            "sequence": chain_seq.strip()
        }
    }
    # Apply MSA to all chains to avoid "Cannot mix custom and auto-generated MSAs" error
    # Boltz2/ColabFold style MSAs typically cover the full complex or related chains
    if msa_path:
        entry["protein"]["msa"] = msa_path
    boltz_yaml["sequences"].append(entry)


# Prepared task roster supplies alignments, never a worker search.
prepared_source = "${params.boltz_prepared_msa_dir ?: ''}"
if prepared_source:
    import sys
    sys.path.insert(0, "${params.code_root}")
    sys.path.insert(0, "${params.code_root}/scripts")
    from lib.portable_inputs import resolve_input_path
    from biomodstack_boltz_msa import hydrate_prepared_boltz_task
    # The sequence builder's empty/shared-MSA values are placeholders; the
    # sealed per-task chain roster, not that legacy broadcast, is authoritative.
    for entry in boltz_yaml['sequences']:
        if 'protein' in entry:
            entry['protein'].pop('msa', None)
    boltz_yaml = hydrate_prepared_boltz_task(boltz_yaml, resolve_input_path(prepared_source),
        "${params.boltz_prepared_msa_sha256 ?: ''}", task_name=sequence_name)


# Write YAML
yaml_path = f"yamls/{sequence_name}.yaml"
with open(yaml_path, "w") as f:
    yaml.dump(boltz_yaml, f, default_flow_style=False)


print(f"Generated Boltz YAML with {len(chains)} chain(s): {chain_ids}")
print(yaml.dump(boltz_yaml, default_flow_style=False))
PYEOF


    if [ "${useColabfoldCuda}" = "true" ]; then
        python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
            --input-dir ./yamls \\
            --output-dir boltz_results_yamls/predictions \\
            --flat-output-dir predictions \\
            --output-format pdb \\
            --diffusion-samples ${numSamples} \\
            --recycling-steps ${recycling} \\
            --sampling-steps ${sampling} \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            ${params.boltz_step_scale != null ? "--step-scale " + params.boltz_step_scale : ""} \\
            --gpu-count ${boltzGpuCount} \\
            --bundle /cf_weights/af3am-boltz2 \\
            --manifest-mode sequence \\
            --metadata-base64 '${producerMetadataBase64}' \\
            ${params.protein_science_contract_revision == 1 ? '--protein-science-contract-revision 1' : ''} \\
            --manifest-output producer_candidates.json \\
            2>&1 | tee boltz_seq_${sequence_name}.log
    else
        # Run Boltz-2 prediction with cached MSA (NO --use_msa_server!)
        python3 ${params.code_root}/scripts/run_boltz_wrapper.py predict \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            ./yamls/ \\
            --output_format pdb \\
            ${params.protein_science_contract_revision == 1 ? '--write_full_pae' : ''} \\
            --diffusion_samples ${numSamples} \\
            ${params.boltz_max_parallel_samples != null ? '--max_parallel_samples ' + params.boltz_max_parallel_samples : ''} \\
            --recycling_steps ${recycling} \\
            --sampling_steps ${sampling} \\
            ${params.boltz_method ? "--method '" + params.boltz_method.toString().replace("'", "'\"'\"'") + "'" : ''} \\
            ${params.boltz_use_potentials ? '--use_potentials' : ''} \\
            ${params.boltz_step_scale != null ? '--step_scale ' + params.boltz_step_scale : ''} \\
            ${params.boltz_predict_affinity ? '--sampling_steps_affinity ' + ((params.boltz_sampling_steps_affinity != null ? params.boltz_sampling_steps_affinity : 200)) + ' --diffusion_samples_affinity ' + ((params.boltz_diffusion_samples_affinity != null ? params.boltz_diffusion_samples_affinity : 5)) : ''} \\
            ${params.boltz_affinity_mw_correction ? '--affinity_mw_correction' : ''} \\
            --cache /boltzcache \\
            ${params.boltz_extra_config ?: ''} \\
            2>&1 | tee boltz_seq_${sequence_name}.log


        # Move outputs to predictions directory
        for dir in boltz_results_yamls/predictions/*/; do
            for model_file in \${dir}/*.pdb \${dir}/*.cif; do
                if [ -f "\$model_file" ]; then cp -L -l --remove-destination "\$model_file" predictions/; fi
            done
            for json_file in \${dir}/*.json; do
                if [ -f "\$json_file" ]; then cp -L -l --remove-destination "\$json_file" predictions/; fi
            done
            # Copy affinity JSONs (generated when --sampling_steps_affinity is set)
            cp -L -l --remove-destination "\${dir}"/affinity_*.json predictions/ 2>/dev/null || :
        done


        # Output validation: fail if no structure files produced
        if [ -z "\$(ls predictions/*.pdb predictions/*.cif 2>/dev/null)" ]; then
            echo "ERROR: Boltz produced no output files"
            exit 1
        fi


        python3 ${params.code_root ?: '/app'}/scripts/write_sequence_producer_manifest.py \
            --metadata-base64 '${producerMetadataBase64}' \
            --predictions-dir predictions \
            --producer-method boltz \
            ${params.protein_science_contract_revision == 1 ? '--protein-science-contract-revision 1 --boltz-native-root boltz_results_yamls' : ''} \
            --output producer_candidates.json
    fi
    """
}


workflow BoltzFromSequenceWithMSA {
    take:
    input_ch


    main:
    typed_inputs = input_ch.map { producer_meta, sequence, sequence_name, msa_file ->
        tuple(validateSequenceProducerMetadata(producer_meta, sequence, sequence_name), sequence, sequence_name, msa_file)
    }
    def checked_inputs = checkedBoltzInputs(typed_inputs, 'BoltzFromSequenceWithMSATask')
    def boltzGpuCount = (params.boltz_gpu_count ?: 1) as Integer
    def canBatch = useColabfoldCudaForBoltz2(params) && boltzGpuCount <= 1
    def partitioned = checked_inputs.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && rows.collect { it[2].toString() }.toSet().size() == rows.size()
        single: true
    }
    BoltzFromSequenceWithMSATask(partitioned.single.flatMap { it })
    BoltzFromSequenceWithMSABatchTask(partitioned.batched.map { rows ->
        def uniqueMsaPaths = []
        def msaIndexByPath = [:]
        def batchEntries = rows.collect { producer_meta, sequence, sequence_name, msa_file ->
            def key = msa_file.toString()
            if (!msaIndexByPath.containsKey(key)) {
                msaIndexByPath[key] = uniqueMsaPaths.size()
                uniqueMsaPaths << msa_file
            }
            [
                producer_meta: producer_meta,
                sequence: sequence.toString(),
                sequence_name: sequence_name.toString(),
                msa_index: msaIndexByPath[key],
                binding_b64: boltzTaskBindingBase64(producer_meta.producer_artifact_id, 'BoltzFromSequenceWithMSATask'),
            ]
        }
        tuple(batchEntries, uniqueMsaPaths)
    })
    def batch_canonical_inputs = BoltzFromSequenceWithMSABatchTask.out.batch_entries_out.flatMap { batch_entries, sci_root ->
        batch_entries.collect { entry ->
            def artId = entry.producer_meta.producer_artifact_id.toString()
            def entryRoot = sci_root.resolve(artId)
            def manifestPath = entryRoot.resolve('producer_candidates.json')
            def predFiles = collectRegularFilesWithSuffix(entryRoot.resolve('predictions'), ['.pdb', '.cif'])
            tuple(entry.producer_meta, manifestPath, predFiles)
        }
    }
    def all_canonical_inputs = BoltzFromSequenceWithMSATask.out.canonical_structures.mix(batch_canonical_inputs)
    canonical_structures = sequenceCanonicalProducerOutputs(all_canonical_inputs, 'boltz')
    pdbs = all_canonical_inputs
        .map { producer_meta, producer_manifest, produced ->
            def files = produced instanceof Collection ? produced : [produced]
            files.findAll { it.toString().toLowerCase().endsWith('.pdb') }
        }
        .filter { !it.isEmpty() }
    cifs = all_canonical_inputs
        .map { producer_meta, producer_manifest, produced ->
            def files = produced instanceof Collection ? produced : [produced]
            files.findAll {
                def name = it.toString().toLowerCase()
                name.endsWith('.cif') || name.endsWith('.mmcif')
            }
        }
        .filter { !it.isEmpty() }


    emit:
    pdbs = pdbs
    cifs = cifs
    jsons = BoltzFromSequenceWithMSATask.out.jsons.mix(BoltzFromSequenceWithMSABatchTask.out.jsons)
    canonical_structures = canonical_structures
}


// Complex prep stage: generate chain-level MSAs and Boltz YAML on host/runtime CPU label.
// This decouples MSA scheduling from Boltz folding GPU assignment.
process PrepareComplexWithMSA {
    label 'CPU'
    publishDir "${params.out_dir}/run/boltz_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa/*.a3m"
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa/*_msa_quality.json"
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa/complex_msa_manifest.json"


    input:
    tuple val(complex_name), path(complex_json), path(msa_files)


    output:
    tuple val(complex_name), path("yamls/${complex_name}.yaml"), path("msa"), emit: prepared
    path "msa/*.a3m", emit: msa, optional: true
    path "msa/*_msa_quality.json", emit: quality_report, optional: true
    path "msa/complex_msa_manifest.json", emit: msa_manifest, optional: true
    path "*.log"


    script:
    def msaDbPath = params.msa_local_db
    def msaCacheDir = params.msa_cache_dir
    def msaThreads = params.msa_threads ?: 32
    def msaTargetShardMode = params.msa_target_shard_mode ?: "auto"
    def msaTargetShards = params.msa_target_shards ?: 4
    def msaTargetShardMinSizeGb = params.msa_target_shard_min_size_gb ?: 1.0
    def msaUseGpuEnabled = params.msa_use_gpu != false ? "true" : "false"
    def msaForceRefresh = params.msa_force_refresh ? "true" : "false"
    def msaCacheOnly = params.msa_cache_only ? "true" : "false"
    def useMsa = params.boltz_use_msa == null || params.boltz_use_msa.toString() == 'true'
    // MSA Quality Parameters - default: fast (quick search)
    def msaPreset = params.msa_preset ?: "fast"
    def msaTaxonList = params.msa_taxon_list ?: ""
    // Keep empty by default so run_local_msa.py preset controls e-value.
    def msaEvalue = params.msa_evalue ?: ""
    def msaMaxSeqs = params.msa_max_seqs ?: ""
    def msaMinSeqId = params.msa_min_seq_id ?: ""
    def msaMinCoverage = params.msa_min_coverage ?: ""
    def msaMinDepthWarning = params.msa_min_depth_warning ?: 100
    def msaMinDepthFail = params.msa_min_depth_fail ?: 0  // 0 = warn but don't fail
    // NEW: expansion, envdb, and iteration overrides
    def msaUseExpand = params.msa_use_expand != null ? params.msa_use_expand : ""
    def msaUseEnv = params.msa_use_env != null ? params.msa_use_env : ""
    def msaNumIterations = params.msa_num_iterations ?: ""
    // GPU policy for MSA so folding workloads can retain priority
    def msaGpuMode = params.msa_gpu_mode ?: "auto"
    def msaGpuThreshold = params.msa_gpu_threshold ?: 80
    def msaPreferredGpus = params.msa_preferred_gpus ?: ""
    def msaExcludedGpus = params.msa_excluded_gpus ?: ""
    def msaGpuServerMode = params.msa_gpu_server_mode ?: "persistent"
    def msaGpuServerWaitTimeout = params.msa_gpu_server_wait_timeout ?: 120
    def msaGpuServerDbLoadMode = params.msa_gpu_server_db_load_mode ?: 2
    def msaGpuServerStartupWait = params.msa_gpu_server_startup_wait ?: 5.0
    def msaProvider = params.msa_provider ?: "colabfold_api"
    def colabfoldApiHost = params.colabfold_api_host ?: "https://api.colabfold.com"
    def colabfoldApiMinInterval = params.colabfold_api_min_interval ?: 6.0
    def colabfoldApiPollInterval = params.colabfold_api_poll_interval ?: 6.0
    def msaAllowEmptyFallback = params.msa_allow_empty_fallback != null ? params.msa_allow_empty_fallback.toString() : "false"
    def anchorTarget = params.boltz_anchor_target != null ? params.boltz_anchor_target.toString() : "false"
    def fixedTargetSourcePath = params.fixed_target_source_path ?: ""
    def fixedTargetSourceChains = params.fixed_target_source_chains ?: ""
    def fixedTargetModelNumber = params.fixed_target_model_number ?: ""
    def targetChains = params.target_chains ?: ""
    // Per-chain MSA timeout in seconds for complex prep; set <=0 to disable timeout.
    def msaChainTimeoutSeconds = params.msa_chain_timeout_seconds ?: 3600
    """
    set -o pipefail


    mkdir -p yamls msa


    # Convert JSON complex definition to Boltz-2 YAML format
    # AND generate local MSA for each protein chain
    python3 << 'PYEOF' 2>&1 | tee prep_complex_${complex_name}.log
import json
import yaml
import subprocess
import os
from pathlib import Path


with open("${complex_json}") as f:
    complex_def = json.load(f)
prepared_source = "${params.boltz_prepared_msa_dir ?: ''}"
if prepared_source:
    import sys
    sys.path.insert(0, "${params.code_root}")
    sys.path.insert(0, "${params.code_root}/scripts")
    from lib.portable_inputs import resolve_input_path
    from biomodstack_boltz_msa import hydrate_prepared_boltz_components, hydrate_prepared_boltz_task
    prepared_source = resolve_input_path(prepared_source)
    complex_def = hydrate_prepared_boltz_components(complex_def, prepared_source,
        "${params.boltz_prepared_msa_sha256 ?: ''}", task_name="${complex_name}")


import sys
sys.path.insert(0, "${params.code_root}/scripts")
from lib.boltz_fidelity import component_copies, molecular_entry, task_fields
boltz_yaml = {"version": 1, "sequences": [], **task_fields(complex_def)}


msa_db_path = "${msaDbPath}"
cache_dir = "${msaCacheDir}"
msa_threads = int("${msaThreads}")
msa_target_shard_mode = "${msaTargetShardMode}"
msa_target_shards = int("${msaTargetShards}")
msa_target_shard_min_size_gb = float("${msaTargetShardMinSizeGb}")
msa_use_gpu_enabled = "${msaUseGpuEnabled}" == "true"
use_msa = "${useMsa}" == "true"
force_refresh = "${msaForceRefresh}" == "true"
cache_only = "${msaCacheOnly}" == "true"
complex_name = "${complex_name}"
# MSA Quality params
msa_preset = "${msaPreset}"
msa_taxon_list = "${msaTaxonList}"
msa_evalue = "${msaEvalue}"
msa_max_seqs = "${msaMaxSeqs}"
msa_min_seq_id = "${msaMinSeqId}"
msa_min_coverage = "${msaMinCoverage}"
msa_min_depth_warning = "${msaMinDepthWarning}"
msa_min_depth_fail = "${msaMinDepthFail}"
# NEW: expansion, envdb, iteration overrides
msa_use_expand = "${msaUseExpand}"
msa_use_env = "${msaUseEnv}"
msa_num_iterations = "${msaNumIterations}"
msa_gpu_mode = "${msaGpuMode}"
msa_gpu_threshold = int("${msaGpuThreshold}")
msa_preferred_gpus = "${msaPreferredGpus}"
msa_excluded_gpus = "${msaExcludedGpus}"
msa_gpu_server_mode = "${msaGpuServerMode}"
msa_gpu_server_wait_timeout = "${msaGpuServerWaitTimeout}"
msa_gpu_server_db_load_mode = "${msaGpuServerDbLoadMode}"
msa_gpu_server_startup_wait = "${msaGpuServerStartupWait}"
msa_provider = "${msaProvider}"
colabfold_api_host = "${colabfoldApiHost}"
colabfold_api_min_interval = "${colabfoldApiMinInterval}"
colabfold_api_poll_interval = "${colabfoldApiPollInterval}"
msa_allow_empty_fallback = "${msaAllowEmptyFallback}".strip().lower() == "true"
anchor_target = "${anchorTarget}".strip().lower() == "true"
fixed_target_source_path = "${fixedTargetSourcePath}".strip()
fixed_target_source_chains = [token.strip() for token in "${fixedTargetSourceChains}".split(",") if token.strip()]
fixed_target_model_number = "${fixedTargetModelNumber}".strip()
target_chain_ids = [token.strip() for token in "${targetChains}".split(",") if token.strip()]
target_template_chain_map = dict(zip(target_chain_ids, fixed_target_source_chains))
target_template_threshold = float("${params.target_template_threshold_angstrom ?: 2.0}")
msa_chain_timeout_seconds = int("${msaChainTimeoutSeconds}")
code_root = Path("${params.code_root}")
msa_fallback_path = "${msa_files}"
fallback_msa = None
try:
    msa_path_obj = Path(msa_fallback_path)
    if msa_path_obj.exists() and msa_path_obj.name != "NO_MSA":
        fallback_msa = str(msa_path_obj.resolve())
except Exception:
    fallback_msa = None


msa_chain_timeout = None if msa_chain_timeout_seconds <= 0 else msa_chain_timeout_seconds


# Track sequence -> MSA path mappings for homodimer support
# Boltz-2 requires identical sequences to share the same MSA
seq_to_msa = {}
msa_failures = []
msa_records = []
template_cif_path = None


if fixed_target_source_path and not Path(fixed_target_source_path).exists():
    candidate = code_root / fixed_target_source_path
    if candidate.exists():
        fixed_target_source_path = str(candidate.resolve())


if anchor_target:
    if not fixed_target_source_path:
        raise RuntimeError("boltz_anchor_target requires fixed_target_source_path")
    if not fixed_target_source_chains:
        raise RuntimeError("boltz_anchor_target requires fixed_target_source_chains")
    if not target_chain_ids:
        raise RuntimeError("boltz_anchor_target requires target_chains")
    extract_cmd = [
        "python3",
        "${params.code_root}/scripts/extract_target_templates.py",
        "--pdb_files",
        fixed_target_source_path,
        "--target_chains",
        ",".join(fixed_target_source_chains),
        "--out_dir",
        "target_templates/mmcif",
        "--manifest",
        "target_templates/manifest.json",
    ]
    if fixed_target_model_number:
        extract_cmd.extend(["--model_number", fixed_target_model_number])
    subprocess.run(extract_cmd, check=True)
    manifest = json.loads(Path("target_templates/manifest.json").read_text())
    if not manifest:
        raise RuntimeError("Fixed-target template extraction produced an empty manifest")
    template_info = next(iter(manifest.values()))
    template_cif_path = str(Path(template_info["cif"]).resolve())
    print(f"Prepared fixed-target template: {template_cif_path}")


for comp in component_copies(complex_def.get("components", [])):
    comp_type = comp.get("type", "protein")
    comp_id = comp.get("id", "A")


    if comp_type == "protein":
        sequence = comp.get("sequence", "")
        entry = {"protein": {"id": [comp_id] if isinstance(comp_id, str) else comp_id, "sequence": sequence}}
        record = {
            "component_id": comp_id,
            "component_type": comp_type,
            "sequence_length": len(sequence),
            "msa_mode": None,
            "msa_path": None,
        }


        # Check for pre-existing MSA path
        msa_path = comp.get("msa", comp.get("msa_path"))
        if "msa" in comp:
            entry["protein"]["msa"] = str(Path(msa_path).resolve()) if isinstance(msa_path, str) and msa_path not in ("", "empty") else msa_path
            record["msa_mode"] = "native_explicit"
            record["msa_path"] = msa_path
        elif msa_path and Path(msa_path).exists():
            resolved = str(Path(msa_path).resolve())
            entry["protein"]["msa"] = resolved
            record["msa_mode"] = "provided"
            record["msa_path"] = resolved
        elif fallback_msa:
            entry["protein"]["msa"] = fallback_msa
            record["msa_mode"] = "fallback"
            record["msa_path"] = fallback_msa
        elif use_msa and sequence:
            # Check if we've already generated MSA for this exact sequence (homodimer support)
            if sequence in seq_to_msa:
                print(f"Reusing MSA for chain {comp_id} - identical sequence already has MSA")
                entry["protein"]["msa"] = seq_to_msa[sequence]
                record["msa_mode"] = "reused"
                record["msa_path"] = seq_to_msa[sequence]
            else:
                # Generate MSA using run_local_msa.py with file-based locking to prevent parallel OOM
                chain_id = comp_id[0] if isinstance(comp_id, list) else comp_id
                msa_dir = "msa"
                msa_file = f"msa/{complex_name}_{chain_id}.a3m"
                # Optional shared reference sequence for cache key reuse (mutagenesis support)
                ref_seq = comp.get("reference_sequence") or os.environ.get("MSA_REFERENCE_SEQUENCE", "")


                print(f"Generating local MSA for chain {chain_id} using run_local_msa.py...")
                try:
                    cmd = [
                        "python3", "${params.code_root}/scripts/run_local_msa.py",
                        "--sequence", sequence,
                        "--name", f"{complex_name}_{chain_id}",
                        "--out_dir", msa_dir,
                        "--db_path", msa_db_path,
                        "--cache_dir", cache_dir,
                        "--threads", str(msa_threads),
                        "--target-shard-mode", msa_target_shard_mode,
                        "--target-shards", str(msa_target_shards),
                        "--target-shard-min-size-gb", str(msa_target_shard_min_size_gb),
                        "--preset", msa_preset,
                        "--gpu-mode", msa_gpu_mode,
                        "--gpu-threshold", str(msa_gpu_threshold),
                        "--gpu-server-mode", msa_gpu_server_mode,
                        "--gpu-server-wait-timeout", msa_gpu_server_wait_timeout,
                        "--gpu-server-db-load-mode", msa_gpu_server_db_load_mode,
                        "--gpu-server-startup-wait", msa_gpu_server_startup_wait,
                        "--msa-provider", msa_provider,
                        "--colabfold-api-host", colabfold_api_host,
                        "--colabfold-api-min-interval", colabfold_api_min_interval,
                        "--colabfold-api-poll-interval", colabfold_api_poll_interval,
                    ]
                    if msa_preferred_gpus:
                        cmd.extend(["--preferred-gpus", msa_preferred_gpus])
                    if msa_excluded_gpus:
                        cmd.extend(["--excluded-gpus", msa_excluded_gpus])
                    if not msa_use_gpu_enabled:
                        cmd.append("--cpu-only")
                    if ref_seq:
                        cmd.extend(["--reference-sequence", ref_seq])
                    if force_refresh:
                        cmd.append("--force_refresh")
                    if cache_only:
                        cmd.append("--cache-only")
                    # Add MSA quality params (can override preset)
                    if msa_taxon_list:
                        cmd.extend(["--taxon-list", msa_taxon_list])
                    if msa_evalue:
                        cmd.extend(["--evalue", msa_evalue])
                    if msa_max_seqs:
                        cmd.extend(["--max-seqs", msa_max_seqs])
                    if msa_min_seq_id:
                        cmd.extend(["--min-seq-id", msa_min_seq_id])
                    if msa_min_coverage:
                        cmd.extend(["--min-coverage", msa_min_coverage])
                    cmd.extend(["--min-depth-warning", msa_min_depth_warning])
                    cmd.extend(["--min-depth-fail", msa_min_depth_fail])
                    # NEW: expansion, envdb, iteration overrides
                    if msa_use_expand:
                        cmd.extend(["--use-expand", "1" if msa_use_expand == "true" else "0"])
                    if msa_use_env:
                        cmd.extend(["--use-env", "1" if msa_use_env == "true" else "0"])
                    if msa_num_iterations:
                        cmd.extend(["--num-iterations", msa_num_iterations])


                    result = subprocess.run(cmd, text=True, timeout=msa_chain_timeout)
                    if result.returncode != 0:
                        raise RuntimeError(f"MSA script failed with code {result.returncode}")


                    if Path(msa_file).exists():
                        msa_resolved = str(Path(msa_file).resolve())
                        entry["protein"]["msa"] = msa_resolved
                        # Cache this sequence->MSA mapping for homodimer reuse
                        seq_to_msa[sequence] = msa_resolved
                        record["msa_mode"] = "generated"
                        record["msa_path"] = msa_resolved
                        print(f"Generated MSA: {msa_file}")
                except Exception as e:
                    print(f"MSA generation failed for chain {chain_id}: {e}")
                    msa_failures.append(f"protein chain {chain_id}: {e}")


        # Fallback policy: by default fail hard for missing protein-chain MSA when use_msa=true.
        if "msa" not in entry["protein"]:
            if use_msa and not msa_allow_empty_fallback:
                chain_id = comp_id[0] if isinstance(comp_id, list) else comp_id
                reason = (
                    f"No MSA available for protein chain {chain_id} while use_msa=true "
                    "(set msa_allow_empty_fallback=true to allow msa: empty)"
                )
                print(f"ERROR: {reason}")
                msa_failures.append(reason)
            else:
                entry["protein"]["msa"] = "empty"
                record["msa_mode"] = "empty"
                print(f"No MSA available for chain {comp_id} - using single-sequence mode")


        if anchor_target and template_cif_path:
            entry_chain_ids = entry["protein"]["id"] if isinstance(entry["protein"]["id"], list) else [entry["protein"]["id"]]
            for chain_id in entry_chain_ids:
                if chain_id in target_chain_ids:
                    boltz_yaml.setdefault("templates", []).append({
                        "cif": template_cif_path,
                        "chain_id": chain_id,
                        "template_id": target_template_chain_map.get(chain_id, chain_id),
                        "force": True,
                        "threshold": target_template_threshold,
                    })
                    record["anchored_template_cif"] = template_cif_path
        msa_records.append(record)


    elif comp_type == "ligand":
        entry = {"ligand": {"id": [comp_id] if isinstance(comp_id, str) else comp_id}}


        entry = molecular_entry(comp)
    elif comp_type == "ion":
        entry = molecular_entry(comp)
    elif comp_type == "dna":
        dna_seq = comp.get("sequence", "")
        entry = {"dna": {"id": [comp_id] if isinstance(comp_id, str) else comp_id, "sequence": dna_seq}}
    elif comp_type == "rna":
        rna_seq = comp.get("sequence", "")
        entry = {"rna": {"id": [comp_id] if isinstance(comp_id, str) else comp_id, "sequence": rna_seq}}
    elif comp_type == "peptide":
        peptide_seq = comp.get("sequence", "").upper()
        entry = {"protein": {"id": [comp_id] if isinstance(comp_id, str) else comp_id, "sequence": peptide_seq}}
        record = {
            "component_id": comp_id,
            "component_type": comp_type,
            "sequence_length": len(peptide_seq),
            "msa_mode": None,
            "msa_path": None,
        }


        # Peptides < 30 residues: use msa: empty (too short for meaningful MSA hits)
        # Peptides >= 30 residues: try MSA generation like regular proteins
        PEPTIDE_MSA_THRESHOLD = 30


        if "msa" in comp or comp.get("msa_path"):
            msa_value = comp.get("msa", comp.get("msa_path"))
            entry["protein"]["msa"] = str(Path(msa_value).resolve()) if isinstance(msa_value, str) and msa_value not in ("", "empty") else msa_value
            record["msa_mode"] = "native_explicit"
            record["msa_path"] = entry["protein"]["msa"]
        elif len(peptide_seq) < PEPTIDE_MSA_THRESHOLD:
            # Short peptides use single-sequence mode to avoid MSA consistency errors
            entry["protein"]["msa"] = "empty"
            record["msa_mode"] = "empty_short_peptide"
        elif use_msa and peptide_seq:
            # Longer peptides: try MSA generation using same logic as proteins
            if peptide_seq in seq_to_msa:
                print(f"Reusing MSA for peptide chain {comp_id}")
                entry["protein"]["msa"] = seq_to_msa[peptide_seq]
                record["msa_mode"] = "reused"
                record["msa_path"] = seq_to_msa[peptide_seq]
            else:
                chain_id = comp_id[0] if isinstance(comp_id, list) else comp_id
                msa_file = f"msa/{complex_name}_{chain_id}.a3m"
                print(f"Generating MSA for peptide chain {chain_id} ({len(peptide_seq)} aa)...")
                try:
                    cmd = [
                        "python3", "${params.code_root}/scripts/run_local_msa.py",
                        "--sequence", peptide_seq,
                        "--name", f"{complex_name}_{chain_id}",
                        "--out_dir", "msa",
                        "--db_path", msa_db_path,
                        "--cache_dir", cache_dir,
                        "--threads", str(msa_threads),
                        "--target-shard-mode", msa_target_shard_mode,
                        "--target-shards", str(msa_target_shards),
                        "--target-shard-min-size-gb", str(msa_target_shard_min_size_gb),
                        "--preset", msa_preset,
                        "--gpu-mode", msa_gpu_mode,
                        "--gpu-threshold", str(msa_gpu_threshold),
                        "--gpu-server-mode", msa_gpu_server_mode,
                        "--gpu-server-wait-timeout", msa_gpu_server_wait_timeout,
                        "--gpu-server-db-load-mode", msa_gpu_server_db_load_mode,
                        "--gpu-server-startup-wait", msa_gpu_server_startup_wait,
                        "--msa-provider", msa_provider,
                        "--colabfold-api-host", colabfold_api_host,
                        "--colabfold-api-min-interval", colabfold_api_min_interval,
                        "--colabfold-api-poll-interval", colabfold_api_poll_interval,
                    ]
                    if msa_preferred_gpus:
                        cmd.extend(["--preferred-gpus", msa_preferred_gpus])
                    if msa_excluded_gpus:
                        cmd.extend(["--excluded-gpus", msa_excluded_gpus])
                    if not msa_use_gpu_enabled:
                        cmd.append("--cpu-only")
                    if cache_only:
                        cmd.append("--cache-only")
                    # Add quality overrides if set
                    if msa_max_seqs:
                        cmd.extend(["--max-seqs", msa_max_seqs])
                    if msa_use_expand:
                        cmd.extend(["--use-expand", "1" if msa_use_expand == "true" else "0"])
                    if msa_use_env:
                        cmd.extend(["--use-env", "1" if msa_use_env == "true" else "0"])
                    if msa_num_iterations:
                        cmd.extend(["--num-iterations", msa_num_iterations])
                    result = subprocess.run(cmd, text=True, timeout=msa_chain_timeout)
                    if result.returncode == 0 and Path(msa_file).exists():
                        msa_resolved = str(Path(msa_file).resolve())
                        entry["protein"]["msa"] = msa_resolved
                        seq_to_msa[peptide_seq] = msa_resolved
                        record["msa_mode"] = "generated"
                        record["msa_path"] = msa_resolved
                        print(f"Generated peptide MSA: {msa_file}")
                    else:
                        # MSA failed - fall back to empty
                        print("Peptide MSA generation returned no results, using single-sequence mode")
                        entry["protein"]["msa"] = "empty"
                        record["msa_mode"] = "empty"
                except Exception as e:
                    print(f"Peptide MSA generation failed: {e}, using single-sequence mode")
                    entry["protein"]["msa"] = "empty"
                    record["msa_mode"] = "empty"
        else:
            # MSA disabled globally - use empty
            entry["protein"]["msa"] = "empty"
            record["msa_mode"] = "empty"
        msa_records.append(record)
    else:
        continue
    native_entry = molecular_entry(comp)
    native_kind = next(iter(native_entry))
    # The MSA owner above supplies only alignment intent; molecular fields have
    # one serializer, including modification chemistry and cyclic topology.
    native_entry[native_kind].update({k: v for k, v in entry[native_kind].items() if k == "msa"})
    boltz_yaml["sequences"].append(native_entry)


if msa_failures:
    print("ERROR: Aborting complex preparation because required protein-chain MSA generation failed.")
    for msg in msa_failures:
        print(f"  - {msg}")
    raise SystemExit(2)


manifest_payload = {
    "complex_name": complex_name,
    "use_msa": use_msa,
    "msa_provider": msa_provider,
    "anchor_target": anchor_target,
    "target_chain_ids": sorted(target_chain_ids),
    "fixed_target_source_path": fixed_target_source_path or None,
    "fixed_target_source_chains": fixed_target_source_chains,
    "protein_components": msa_records,
}
Path("msa/complex_msa_manifest.json").write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")


yaml_path = f"yamls/{complex_name}.yaml"
with open(yaml_path, "w") as f:
    yaml.dump(boltz_yaml, f, default_flow_style=False)
print(yaml.dump(boltz_yaml, default_flow_style=False))
print(f"Prepared complex YAML: {yaml_path}")
PYEOF


    if [ ! -f "yamls/${complex_name}.yaml" ]; then
        echo "ERROR: Failed to prepare complex YAML for ${complex_name}"
        exit 1
    fi
    """
}


// Boltz folding stage: consumes prepared YAML + precomputed MSAs.
process BoltzFromComplex {
    label 'Boltz'
    publishDir { "${params.out_dir}/scientific/boltz/${complex_name}" }, mode: 'copy', pattern: 'boltz_task_binding.json', enabled: params.protein_science_contract_revision == 1
    label 'gpu'
    publishDir { "${params.out_dir}/scientific/boltz/${complex_name}" }, mode: 'copy', pattern: "producer_candidates.json", enabled: params.protein_science_contract_revision == 1
    publishDir { "${params.out_dir}/scientific/boltz/${complex_name}" }, mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*", enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/run/boltz_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.pdb", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.cif", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.json", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "predictions/*.npz", saveAs: { filename -> filename.split('/')[-1] }


    input:
    tuple val(complex_name), path(complex_yaml), path(msa_dir)


    output:
    path 'boltz_task_binding.json'
    tuple val(complex_name), path("producer_candidates.json"), path("predictions/*.pdb"), emit: canonical_pdbs, optional: true
    path "predictions/*.cif", emit: cifs, optional: true
    path "predictions/*.json", emit: jsons, optional: true
    path "predictions/*.npz", emit: npz, optional: true
    path "*.log"


    script:
    def recycling = (params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3)
    def sampling = (params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50)
    def numSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def geometryMode = params.boltz_target_geometry_mode ?: (params.boltz_anchor_target ? 'conditioned' : 'flexible')
    def producerSampleBase64 = complex_name.toString().getBytes('UTF-8').encodeBase64().toString()
    def useColabfoldCuda = useColabfoldCudaForBoltz2(params)
    def boltzGpuCount = (params.boltz_gpu_count ?: 1) as Integer
    """
    printf '%s' '${boltzTaskBindingBase64(complex_name, "BoltzFromComplex")}' | base64 --decode > boltz_task_binding.json
    set -o pipefail


    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba yamls predictions msa
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/tmp" --keys TRITON_CACHE_DIR,NUMBA_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    export NUMBA_CACHE_DIR="\${NUMBA_CACHE_DIR:-\$PWD/tmp/numba}"
    export TRITON_CACHE_DIR="\${TRITON_CACHE_DIR:-\$PWD/tmp/triton}"


    cp -L "${complex_yaml}" "yamls/${complex_name}.yaml"
    if [ -d "${msa_dir}" ]; then
        cp -L "${msa_dir}"/*.a3m msa/ 2>/dev/null || true
    fi


    if [ "${useColabfoldCuda}" = "true" ]; then
        python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
            --input-dir ./yamls \\
            --output-dir boltz_results_yamls/predictions \\
            --flat-output-dir predictions \\
            --output-format pdb \\
            --diffusion-samples ${numSamples} \\
            --recycling-steps ${recycling} \\
            --sampling-steps ${sampling} \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            ${params.boltz_step_scale != null ? "--step-scale " + params.boltz_step_scale : ""} \\
            --gpu-count ${boltzGpuCount} \\
            --bundle /cf_weights/af3am-boltz2 \\
            2>&1 | tee boltz_complex_${complex_name}.log
    else
        python3 ${params.code_root}/scripts/run_boltz_wrapper.py predict \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            ./yamls/ \\
            --output_format pdb \\
            ${params.protein_science_contract_revision == 1 ? '--write_full_pae' : ''} \\
            --diffusion_samples ${numSamples} \\
            ${params.boltz_max_parallel_samples != null ? '--max_parallel_samples ' + params.boltz_max_parallel_samples : ''} \\
            --recycling_steps ${recycling} \\
            --sampling_steps ${sampling} \\
            ${params.boltz_method ? "--method '" + params.boltz_method.toString().replace("'", "'\"'\"'") + "'" : ''} \\
            ${params.boltz_use_potentials ? '--use_potentials' : ''} \\
            ${params.boltz_step_scale != null ? '--step_scale ' + params.boltz_step_scale : ''} \\
            ${params.boltz_predict_affinity ? '--sampling_steps_affinity ' + ((params.boltz_sampling_steps_affinity != null ? params.boltz_sampling_steps_affinity : 200)) + ' --diffusion_samples_affinity ' + ((params.boltz_diffusion_samples_affinity != null ? params.boltz_diffusion_samples_affinity : 5)) : ''} \\
            ${params.boltz_affinity_mw_correction ? '--affinity_mw_correction' : ''} \\
            --cache /boltzcache \\
            ${params.boltz_extra_config ?: ''} \\
            2>&1 | tee boltz_complex_${complex_name}.log


        for dir in boltz_results_yamls/predictions/*/; do
            for model_file in \${dir}/*.pdb \${dir}/*.cif; do
                if [ -f "\${model_file}" ]; then cp -L -l --remove-destination "\${model_file}" predictions/; fi
            done
            for json_file in \${dir}/*.json; do
                if [ -f "\${json_file}" ]; then cp -L -l --remove-destination "\${json_file}" predictions/; fi
            done
            cp -L -l --remove-destination "\${dir}"/pae_*.npz predictions/ 2>/dev/null || :
            cp -L -l --remove-destination "\${dir}"/affinity_*.json predictions/ 2>/dev/null || :
        done
    fi


    if [ -z "\$(ls predictions/*.pdb predictions/*.cif 2>/dev/null)" ]; then
        echo "ERROR: Boltz produced no output files. Check log for errors."
        echo "Common causes: CCD component not found, malformed YAML, GPU OOM"
        exit 1
    fi


    if [ "${geometryMode}" != "flexible" ] && [ -n "${params.fixed_target_source_path ?: ''}" ] && [ -n "${params.fixed_target_source_chains ?: ''}" ] && [ -n "${params.target_chains ?: ''}" ]; then
        python3 ${params.code_root}/scripts/finalize_target_geometry.py \\
            --prediction_dir predictions \\
            --backend boltz \\
            --geometry_mode "${geometryMode}" \\
            --target_pdb "${params.fixed_target_source_path}" \\
            --reference_target_chains "${params.fixed_target_source_chains}" \\
            --predicted_target_chains "${params.target_chains}" \\
            ${params.fixed_target_model_number ? '--target_model_number ' + params.fixed_target_model_number : ''} \\
            2>&1 | tee -a boltz_complex_${complex_name}.log
    fi


    if [ "${useColabfoldCuda}" = "true" ]; then
        python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
            --write-manifest-only \\
            --flat-output-dir predictions \\
            --manifest-mode complex \\
            --producer-sample-base64 '${producerSampleBase64}' \\
            ${params.protein_science_contract_revision == 1 ? '--protein-science-contract-revision 1' : ''} \\
            --manifest-output producer_candidates.json
    else
        python3 '${params.code_root}/scripts/write_structure_producer_manifest.py' \
          --predictions-root predictions \
          --producer-method boltz \
          ${params.protein_science_contract_revision == 1 ? '--protein-science-contract-revision 1 --boltz-native-root boltz_results_yamls' : ''} \
          --producer-sample-base64 '${producerSampleBase64}' \
          --format pdb \
          --output producer_candidates.json
    fi
    """
}


// Single-container cf-af3 --serve batching for multi-entry Boltz-2 sequence folding.
process BoltzFromSequenceBatchTask {
    label 'Boltz'
    label 'gpu'
    publishDir "${params.out_dir}/run/boltz_seq", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/scientific/boltz", mode: 'copy', pattern: 'scientific_out/*/boltz_task_binding.json', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/scientific/boltz", mode: 'copy', pattern: 'scientific_out/*/producer_candidates.json', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/scientific/boltz", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: 'scientific_out/*/predictions/*', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.pdb", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.cif", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.json", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.npz", enabled: params.protein_science_contract_revision == 1, saveAs: { filename -> filename.split('/')[-1] }

    input:
    val(batch_entries)

    output:
    tuple val(batch_entries), path('scientific_out'), emit: batch_entries_out
    path "flat_predictions/*.json", emit: jsons, optional: true
    path "flat_predictions/*.npz", emit: native_identity_artifacts, optional: true
    path "msa/*.a3m", emit: msa, optional: true
    path "*.log"

    script:
    def recycling = (params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3)
    def sampling = (params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50)
    def numSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def batchEntriesBase64 = JsonOutput.toJson(batch_entries).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba yamls flat_predictions scientific_out msa
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"

    python3 - << 'PYEOF'
import base64
import json
import sys
import yaml
from pathlib import Path

entries = json.loads(base64.b64decode("${batchEntriesBase64}").decode("utf-8"))
Path("batch_entries.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")

prepared_source = "${params.boltz_prepared_msa_dir ?: ''}"
prepared_sha = "${params.boltz_prepared_msa_sha256 ?: ''}"
hydrate_fn = None
resolved_prepared = ""
if prepared_source:
    sys.path.insert(0, "${params.code_root}")
    sys.path.insert(0, "${params.code_root}/scripts")
    from lib.portable_inputs import resolve_input_path
    from biomodstack_boltz_msa import hydrate_prepared_boltz_task
    resolved_prepared = resolve_input_path(prepared_source)
    hydrate_fn = hydrate_prepared_boltz_task

for entry in entries:
    seq_input = str(entry["sequence"])
    seq_name = str(entry["sequence_name"])
    chains = seq_input.split(":")
    chain_ids = [chr(ord("A") + i) for i in range(len(chains))]
    boltz_yaml = {"version": 1, "sequences": []}
    for chain_id, chain_seq in zip(chain_ids, chains):
        boltz_yaml["sequences"].append({
            "protein": {
                "id": [chain_id],
                "sequence": chain_seq.strip(),
                "msa": "empty",
            }
        })
    if hydrate_fn is not None:
        for seq_entry in boltz_yaml["sequences"]:
            if "protein" in seq_entry:
                seq_entry["protein"].pop("msa", None)
        boltz_yaml = hydrate_fn(boltz_yaml, resolved_prepared, prepared_sha, task_name=seq_name)
    with open(f"yamls/{seq_name}.yaml", "w", encoding="utf-8") as f:
        yaml.dump(boltz_yaml, f, default_flow_style=False)

print(f"[BOLTZ-SEQ-BATCH] Prepared {len(entries)} Boltz-2 YAML(s) for single-container cf-af3 --serve")
PYEOF

    python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
        --input-dir ./yamls \\
        --output-dir boltz_results_yamls/predictions \\
        --output-format pdb \\
        --diffusion-samples ${numSamples} \\
        --recycling-steps ${recycling} \\
        --sampling-steps ${sampling} \\
        ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
        ${params.boltz_step_scale != null ? "--step-scale " + params.boltz_step_scale : ""} \\
        --gpu-count 1 \\
        --bundle /cf_weights/af3am-boltz2 \\
        2>&1 | tee boltz_seq_batch.log

    python3 - << 'PYEOF'
import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path

entries = json.loads(Path("batch_entries.json").read_text(encoding="utf-8"))
pred_root = Path("boltz_results_yamls/predictions")
flat_dir = Path("flat_predictions")
contract_rev = "${params.protein_science_contract_revision == 1 ? '1' : ''}"

for entry in entries:
    seq_name = str(entry["sequence_name"])
    meta = entry["producer_meta"]
    art_id = str(meta["producer_artifact_id"])
    src_dir = pred_root / seq_name
    if not src_dir.is_dir():
        raise SystemExit(f"[BOLTZ-SEQ-BATCH] Missing predictions directory for {seq_name}: {src_dir}")
    sci_entry = Path("scientific_out") / art_id
    sci_preds = sci_entry / "predictions"
    sci_preds.mkdir(parents=True, exist_ok=True)
    binding_b64 = str(entry.get("binding_b64") or "")
    (sci_entry / "boltz_task_binding.json").write_bytes(base64.b64decode(binding_b64) if binding_b64 else b"")
    struct_count = 0
    for item in sorted(src_dir.iterdir()):
        if not item.is_file():
            continue
        shutil.copy2(item, sci_preds / item.name)
        shutil.copy2(item, flat_dir / item.name)
        if item.suffix.lower() in (".pdb", ".cif"):
            struct_count += 1
    if struct_count == 0:
        raise SystemExit(f"[BOLTZ-SEQ-BATCH] Entry {seq_name} produced no structure outputs")
    meta_b64 = base64.b64encode(json.dumps(meta).encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/run_cf_boltz2_adapter.py",
        "--write-manifest-only",
        "--flat-output-dir", str(sci_preds),
        "--manifest-mode", "sequence",
        "--metadata-base64", meta_b64,
        "--manifest-output", str(sci_entry / "producer_candidates.json"),
    ]
    if contract_rev == "1":
        cmd.extend(["--protein-science-contract-revision", "1"])
    subprocess.run(cmd, check=True)
PYEOF
    """
}


// Single-container cf-af3 --serve batching for multi-entry Boltz-2 sequence+MSA folding.
process BoltzFromSequenceWithMSABatchTask {
    label 'Boltz'
    label 'gpu'
    publishDir "${params.out_dir}/run/boltz_seq", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/scientific/boltz", mode: 'copy', pattern: 'scientific_out/*/boltz_task_binding.json', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/scientific/boltz", mode: 'copy', pattern: 'scientific_out/*/producer_candidates.json', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/scientific/boltz", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: 'scientific_out/*/predictions/*', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.pdb", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.cif", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.json", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.npz", enabled: params.protein_science_contract_revision == 1, saveAs: { filename -> filename.split('/')[-1] }

    input:
    tuple val(batch_entries), path(msa_files, stageAs: 'staged_msa/msa??/*')

    output:
    tuple val(batch_entries), path('scientific_out'), emit: batch_entries_out
    path "flat_predictions/*.json", emit: jsons, optional: true
    path "flat_predictions/*.npz", emit: native_identity_artifacts, optional: true
    path "*.log"

    script:
    def recycling = (params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3)
    def sampling = (params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50)
    def numSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def msaList = msa_files instanceof Collection ? msa_files as List : (msa_files ? [msa_files] : [])
    def msaPaths = msaList.collect { it.toString() }
    def payloadBase64 = JsonOutput.toJson([entries: batch_entries, msa_paths: msaPaths]).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba yamls flat_predictions scientific_out msa
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"

    python3 - << 'PYEOF'
import base64
import json
import shutil
import sys
import yaml
from pathlib import Path

payload = json.loads(base64.b64decode("${payloadBase64}").decode("utf-8"))
entries = payload["entries"]
msa_paths = payload["msa_paths"]
Path("batch_entries.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")

prepared_source = "${params.boltz_prepared_msa_dir ?: ''}"
prepared_sha = "${params.boltz_prepared_msa_sha256 ?: ''}"
hydrate_fn = None
resolved_prepared = ""
if prepared_source:
    sys.path.insert(0, "${params.code_root}")
    sys.path.insert(0, "${params.code_root}/scripts")
    from lib.portable_inputs import resolve_input_path
    from biomodstack_boltz_msa import hydrate_prepared_boltz_task
    resolved_prepared = resolve_input_path(prepared_source)
    hydrate_fn = hydrate_prepared_boltz_task

for entry in entries:
    seq_input = str(entry["sequence"])
    seq_name = str(entry["sequence_name"])
    msa_idx = int(entry["msa_index"])
    msa_resolved = None
    if hydrate_fn is None and 0 <= msa_idx < len(msa_paths):
        src = Path(msa_paths[msa_idx])
        if src.is_file():
            dst = Path("msa") / f"{seq_name}_{src.name}"
            shutil.copy2(src, dst)
            msa_resolved = str(dst.resolve())
        elif src.is_dir():
            a3ms = sorted(src.glob("*.a3m"))
            if a3ms:
                dst = Path("msa") / f"{seq_name}_{a3ms[0].name}"
                shutil.copy2(a3ms[0], dst)
                msa_resolved = str(dst.resolve())

    chains = seq_input.split(":")
    chain_ids = [chr(ord("A") + i) for i in range(len(chains))]
    boltz_yaml = {"version": 1, "sequences": []}
    for chain_id, chain_seq in zip(chain_ids, chains):
        prot = {"id": [chain_id], "sequence": chain_seq.strip()}
        if msa_resolved:
            prot["msa"] = msa_resolved
        boltz_yaml["sequences"].append({"protein": prot})
    if hydrate_fn is not None:
        for seq_entry in boltz_yaml["sequences"]:
            if "protein" in seq_entry:
                seq_entry["protein"].pop("msa", None)
        boltz_yaml = hydrate_fn(boltz_yaml, resolved_prepared, prepared_sha, task_name=seq_name)
    with open(f"yamls/{seq_name}.yaml", "w", encoding="utf-8") as f:
        yaml.dump(boltz_yaml, f, default_flow_style=False)

print(f"[BOLTZ-SEQ-MSA-BATCH] Prepared {len(entries)} Boltz-2 YAML(s) for single-container cf-af3 --serve")
PYEOF

    python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
        --input-dir ./yamls \\
        --output-dir boltz_results_yamls/predictions \\
        --output-format pdb \\
        --diffusion-samples ${numSamples} \\
        --recycling-steps ${recycling} \\
        --sampling-steps ${sampling} \\
        ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
        ${params.boltz_step_scale != null ? "--step-scale " + params.boltz_step_scale : ""} \\
        --gpu-count 1 \\
        --bundle /cf_weights/af3am-boltz2 \\
        2>&1 | tee boltz_seq_msa_batch.log

    python3 - << 'PYEOF'
import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path

entries = json.loads(Path("batch_entries.json").read_text(encoding="utf-8"))
pred_root = Path("boltz_results_yamls/predictions")
flat_dir = Path("flat_predictions")
contract_rev = "${params.protein_science_contract_revision == 1 ? '1' : ''}"

for entry in entries:
    seq_name = str(entry["sequence_name"])
    meta = entry["producer_meta"]
    art_id = str(meta["producer_artifact_id"])
    src_dir = pred_root / seq_name
    if not src_dir.is_dir():
        raise SystemExit(f"[BOLTZ-SEQ-MSA-BATCH] Missing predictions directory for {seq_name}: {src_dir}")
    sci_entry = Path("scientific_out") / art_id
    sci_preds = sci_entry / "predictions"
    sci_preds.mkdir(parents=True, exist_ok=True)
    binding_b64 = str(entry.get("binding_b64") or "")
    (sci_entry / "boltz_task_binding.json").write_bytes(base64.b64decode(binding_b64) if binding_b64 else b"")
    struct_count = 0
    for item in sorted(src_dir.iterdir()):
        if not item.is_file():
            continue
        shutil.copy2(item, sci_preds / item.name)
        shutil.copy2(item, flat_dir / item.name)
        if item.suffix.lower() in (".pdb", ".cif"):
            struct_count += 1
    if struct_count == 0:
        raise SystemExit(f"[BOLTZ-SEQ-MSA-BATCH] Entry {seq_name} produced no structure outputs")
    meta_b64 = base64.b64encode(json.dumps(meta).encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/run_cf_boltz2_adapter.py",
        "--write-manifest-only",
        "--flat-output-dir", str(sci_preds),
        "--manifest-mode", "sequence",
        "--metadata-base64", meta_b64,
        "--manifest-output", str(sci_entry / "producer_candidates.json"),
    ]
    if contract_rev == "1":
        cmd.extend(["--protein-science-contract-revision", "1"])
    subprocess.run(cmd, check=True)
PYEOF
    """
}


// Single-container cf-af3 --serve batching for multi-entry Boltz-2 complex folding.
process BoltzFromComplexBatchTask {
    label 'Boltz'
    label 'gpu'
    publishDir "${params.out_dir}/scientific/boltz", mode: 'copy', pattern: 'scientific_out/*/boltz_task_binding.json', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/scientific/boltz", mode: 'copy', pattern: 'scientific_out/*/producer_candidates.json', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/scientific/boltz", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: 'scientific_out/*/predictions/*', saveAs: { fn -> fn.substring('scientific_out/'.length()) }, enabled: params.protein_science_contract_revision == 1
    publishDir "${params.out_dir}/run/boltz_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.pdb", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.cif", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.json", saveAs: { filename -> filename.split('/')[-1] }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: "${structurepredictionPublishMode(workflow.workDir, params.out_dir)}", pattern: "flat_predictions/*.npz", saveAs: { filename -> filename.split('/')[-1] }

    input:
    tuple val(batch_entries), path(complex_yamls, stageAs: 'inputs/yaml??/*'), path(msa_dirs, stageAs: 'inputs/msa??/*')

    output:
    tuple val(batch_entries), path('scientific_out'), emit: batch_entries_out
    path "flat_predictions/*.cif", emit: cifs, optional: true
    path "flat_predictions/*.json", emit: jsons, optional: true
    path "flat_predictions/*.npz", emit: npz, optional: true
    path "*.log"

    script:
    def recycling = (params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3)
    def sampling = (params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50)
    def numSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def yamlList = complex_yamls instanceof Collection ? complex_yamls as List : [complex_yamls]
    def msaList = msa_dirs instanceof Collection ? msa_dirs as List : (msa_dirs ? [msa_dirs] : [])
    def payloadEntries = (0..<batch_entries.size()).collect { idx ->
        batch_entries[idx] + [
            yaml_path: yamlList[idx].toString(),
            msa_dir: idx < msaList.size() ? msaList[idx].toString() : '',
        ]
    }
    def payloadBase64 = JsonOutput.toJson(payloadEntries).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba yamls flat_predictions scientific_out msa
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"

    python3 - << 'PYEOF'
import base64
import json
import shutil
from pathlib import Path

entries = json.loads(base64.b64decode("${payloadBase64}").decode("utf-8"))
Path("batch_entries.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")

for entry in entries:
    cname = str(entry["complex_name"])
    shutil.copy2(Path(entry["yaml_path"]), Path("yamls") / f"{cname}.yaml")
    msa_dir = Path(entry["msa_dir"]) if entry.get("msa_dir") else None
    if msa_dir and msa_dir.is_dir():
        for a3m in msa_dir.glob("*.a3m"):
            shutil.copy2(a3m, Path("msa") / a3m.name)

print(f"[BOLTZ-COMPLEX-BATCH] Staged {len(entries)} complex YAML(s) for single-container cf-af3 --serve")
PYEOF

    python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
        --input-dir ./yamls \\
        --output-dir boltz_results_yamls/predictions \\
        --output-format pdb \\
        --diffusion-samples ${numSamples} \\
        --recycling-steps ${recycling} \\
        --sampling-steps ${sampling} \\
        ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
        ${params.boltz_step_scale != null ? "--step-scale " + params.boltz_step_scale : ""} \\
        --gpu-count 1 \\
        --bundle /cf_weights/af3am-boltz2 \\
        2>&1 | tee boltz_complex_batch.log

    python3 - << 'PYEOF'
import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path

entries = json.loads(Path("batch_entries.json").read_text(encoding="utf-8"))
pred_root = Path("boltz_results_yamls/predictions")
flat_dir = Path("flat_predictions")
contract_rev = "${params.protein_science_contract_revision == 1 ? '1' : ''}"

for entry in entries:
    cname = str(entry["complex_name"])
    src_dir = pred_root / cname
    if not src_dir.is_dir():
        raise SystemExit(f"[BOLTZ-COMPLEX-BATCH] Missing predictions directory for {cname}: {src_dir}")
    sci_entry = Path("scientific_out") / cname
    sci_preds = sci_entry / "predictions"
    sci_preds.mkdir(parents=True, exist_ok=True)
    binding_b64 = str(entry.get("binding_b64") or "")
    (sci_entry / "boltz_task_binding.json").write_bytes(base64.b64decode(binding_b64) if binding_b64 else b"")
    pdb_count = 0
    for item in sorted(src_dir.iterdir()):
        if not item.is_file():
            continue
        shutil.copy2(item, sci_preds / item.name)
        shutil.copy2(item, flat_dir / item.name)
        if item.suffix.lower() in (".pdb", ".cif"):
            pdb_count += 1
    if pdb_count == 0:
        raise SystemExit(f"[BOLTZ-COMPLEX-BATCH] Complex {cname} produced no structure outputs")
    sample_b64 = base64.b64encode(cname.encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/run_cf_boltz2_adapter.py",
        "--write-manifest-only",
        "--flat-output-dir", str(sci_preds),
        "--manifest-mode", "complex",
        "--producer-sample-base64", sample_b64,
        "--manifest-output", str(sci_entry / "producer_candidates.json"),
    ]
    if contract_rev == "1":
        cmd.extend(["--protein-science-contract-revision", "1"])
    subprocess.run(cmd, check=True)
PYEOF
    """
}


workflow ProtenixSequenceDispatch {
    take:
    typed_inputs

    main:
    def protenixGpuCount = ((params.get('protenix_gpu_count', 1) ?: 1) as Integer)
    def canBatch = useColabfoldCudaForProtenix(params) && protenixGpuCount <= 1
    def preparedMsaArg = params.protenix_prepared_msa_dir ? file(params.protenix_prepared_msa_dir, checkIfExists: true) : []
    def partitioned = typed_inputs.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && rows.collect { it[2].toString() }.toSet().size() == rows.size()
        single: true
    }
    ProtenixPredict(partitioned.single.flatMap { it }.map { meta, seq, name ->
        tuple(meta, seq, name, preparedMsaArg)
    })
    ProtenixPredictBatch(partitioned.batched.map { rows ->
        def entries = rows.collect { meta, seq, name ->
            [producer_meta: meta, sequence: seq.toString(), sequence_name: name.toString()]
        }
        tuple(entries, preparedMsaArg)
    })
    def batch_typed_cifs = ProtenixPredictBatch.out.batch_entries_out.flatMap { batch_entries, entries_root ->
        (0..<batch_entries.size()).collect { idx ->
            def entry = batch_entries[idx]
            def entryDir = entries_root.resolve("entry_${idx}")
            def manifestPath = entryDir.resolve('producer_candidates.json')
            def cifs = collectRegularFilesWithSuffix(entryDir.resolve('predictions'), ['.cif'])
            tuple(entry.producer_meta, manifestPath, cifs)
        }
    }
    typed_cifs = ProtenixPredict.out.typed_cifs.mix(batch_typed_cifs)

    emit:
    typed_cifs = typed_cifs
}


workflow OpenDDESequenceDispatch {
    take:
    typed_inputs

    main:
    def canBatch = useColabfoldCudaForOpenDDE(params)
    def preparedMsaArg = params.opendde_prepared_msa_dir ? file(params.opendde_prepared_msa_dir, checkIfExists: true) : []
    def partitioned = typed_inputs.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && rows.collect { it[2].toString() }.toSet().size() == rows.size()
        single: true
    }
    OpenDDEPredict(partitioned.single.flatMap { it }.map { meta, seq, name ->
        tuple(meta, seq, name, preparedMsaArg)
    })
    OpenDDEPredictBatch(partitioned.batched.map { rows ->
        def entries = rows.collect { meta, seq, name ->
            [producer_meta: meta, sequence: seq.toString(), sequence_name: name.toString()]
        }
        tuple(entries, preparedMsaArg)
    })
    def batch_typed_cifs = OpenDDEPredictBatch.out.batch_entries_out.flatMap { batch_entries, entries_root ->
        (0..<batch_entries.size()).collect { idx ->
            def entry = batch_entries[idx]
            def entryDir = entries_root.resolve("entry_${idx}")
            def manifestPath = entryDir.resolve('producer_candidates.json')
            def cifs = collectRegularFilesWithSuffix(entryDir.resolve('predictions'), ['.cif'])
            tuple(entry.producer_meta, manifestPath, cifs)
        }
    }
    typed_cifs = OpenDDEPredict.out.typed_cifs.mix(batch_typed_cifs)

    emit:
    typed_cifs = typed_cifs
}


workflow ESMFold2MSADispatch {
    take:
    contract_inputs

    main:
    def esmfold2GpuCount = ((params.get('esmfold2_gpu_count', 1) ?: 1) as Integer)
    def canBatch = useColabfoldCudaForESMFold2(params) && esmfold2GpuCount <= 1
    def partitioned = contract_inputs.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 &&
            rows.collect { it[1].esmf_sequence_name.toString() }.toSet().size() == rows.size() &&
            !rows.any { row -> row[2].any { s -> s.toString().toLowerCase().endsWith('.sto') || s.toString().toLowerCase().endsWith('.stockholm') } }
        single: true
    }
    ESMFold2MSAPredict(partitioned.single.flatMap { it })
    ESMFold2MSAPredictBatch(partitioned.batched.map { rows ->
        def entries = []
        def allSources = []
        def allFiles = []
        def seenSources = [] as Set
        rows.each { meta, request, sources, files ->
            entries << [producer_meta: meta, request: request]
            def fileList = files instanceof Collection ? files as List : (files ? [files] : [])
            sources.eachWithIndex { src, i ->
                if (seenSources.add(src)) {
                    allSources << src
                    allFiles << fileList[i]
                }
            }
        }
        tuple(entries, allSources, allFiles)
    })
    def batch_typed_cifs = ESMFold2MSAPredictBatch.out.batch_results_out.flatMap { batch_entries, results_root ->
        batch_entries.collect { entry ->
            def seqName = entry.request.esmf_sequence_name.toString()
            def outDir = results_root.resolve(seqName).resolve('esmfold2_results')
            def structs = collectRegularFilesWithSuffix(outDir, ['.cif', '.pdb'])
            tuple(entry.producer_meta, structs)
        }
    }
    typed_cifs = ESMFold2MSAPredict.out.typed_cifs.mix(batch_typed_cifs)

    emit:
    typed_cifs = typed_cifs
}


workflow ESMFold2SequenceDispatch {
    take:
    typed_inputs

    main:
    def esmfold2GpuCount = ((params.get('esmfold2_gpu_count', 1) ?: 1) as Integer)
    def canBatch = useColabfoldCudaForESMFold2(params) && esmfold2GpuCount <= 1
    def partitioned = typed_inputs.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && rows.collect { it[2].toString() }.toSet().size() == rows.size()
        single: true
    }
    ESMFold2Predict(partitioned.single.flatMap { it })
    ESMFold2PredictBatch(partitioned.batched.map { rows ->
        rows.collect { meta, seq, name ->
            [producer_meta: meta, sequence: seq.toString(), sequence_name: name.toString()]
        }
    })
    def batch_typed_cifs = ESMFold2PredictBatch.out.batch_results_out.flatMap { batch_entries, results_root ->
        batch_entries.collect { entry ->
            def seqName = entry.sequence_name.toString()
            def outDir = results_root.resolve(seqName).resolve('esmfold2_results')
            def structs = collectRegularFilesWithSuffix(outDir, ['.cif', '.pdb'])
            tuple(entry.producer_meta, structs)
        }
    }
    typed_cifs = ESMFold2Predict.out.typed_cifs.mix(batch_typed_cifs)

    emit:
    typed_cifs = typed_cifs
}


workflow BoltzComplexDispatch {
    take:
    prepared_ch

    main:
    def boltzGpuCount = ((params.get('boltz_gpu_count', 1) ?: 1) as Integer)
    def geometryMode = params.boltz_target_geometry_mode ?: (params.boltz_anchor_target ? 'conditioned' : 'flexible')
    def canBatch = useColabfoldCudaForBoltz2(params) && boltzGpuCount <= 1 && geometryMode == 'flexible'
    def partitioned = prepared_ch.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && rows.collect { it[0].toString() }.toSet().size() == rows.size()
        single: true
    }
    BoltzFromComplex(partitioned.single.flatMap { it })
    BoltzFromComplexBatchTask(partitioned.batched.map { rows ->
        def entries = rows.collect { complex_name, complex_yaml, msa_dir ->
            [
                complex_name: complex_name.toString(),
                binding_b64: boltzTaskBindingBase64(complex_name, 'BoltzFromComplex'),
            ]
        }
        def yamls = rows.collect { it[1] }
        def msaDirs = rows.collect { it[2] }
        tuple(entries, yamls, msaDirs)
    })
    def batch_canonical_pdbs = BoltzFromComplexBatchTask.out.batch_entries_out.flatMap { batch_entries, sci_root ->
        batch_entries.collect { entry ->
            def cname = entry.complex_name.toString()
            def entryRoot = sci_root.resolve(cname)
            def manifestPath = entryRoot.resolve('producer_candidates.json')
            def pdbs = collectRegularFilesWithSuffix(entryRoot.resolve('predictions'), ['.pdb'])
            tuple(cname, manifestPath, pdbs)
        }
    }
    canonical_pdbs = BoltzFromComplex.out.canonical_pdbs.mix(batch_canonical_pdbs)

    emit:
    canonical_pdbs = canonical_pdbs
}


workflow ProtenixComplexDispatch {
    take:
    protenix_json_ch

    main:
    def protenixGpuCount = ((params.get('protenix_gpu_count', 1) ?: 1) as Integer)
    def canBatch = useColabfoldCudaForProtenix(params) && protenixGpuCount <= 1 && !protenixComplexFinalizesGeometry(params)
    def partitioned = protenix_json_ch.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && hasDistinctComplexTaskNames(rows)
        single: true
    }
    ProtenixFromComplex(partitioned.single.flatMap { it })
    ProtenixFromComplexBatch(partitioned.batched.map { rows ->
        def samples = rows.collect { it[0] }
        def jsons = rows.collect { it[1] }
        def preparedMsa = rows[0][2]
        tuple(samples, jsons, preparedMsa)
    })
    def batch_canonical = ProtenixFromComplexBatch.out.batch_entries_out.flatMap { batch_samples, entries_root ->
        (0..<batch_samples.size()).collect { idx ->
            def entryDir = entries_root.resolve("entry_${idx}")
            def manifestPath = entryDir.resolve('producer_candidates.json')
            def cifs = collectRegularFilesWithSuffix(entryDir.resolve('predictions'), ['.cif'])
            tuple(batch_samples[idx], manifestPath, cifs)
        }
    }
    canonical_structures = ProtenixFromComplex.out.canonical_structures.mix(batch_canonical)

    emit:
    canonical_structures = canonical_structures
}


workflow OpenDDEComplexDispatch {
    take:
    opendde_json_ch

    main:
    def canBatch = useColabfoldCudaForOpenDDE(params)
    def partitioned = opendde_json_ch.collect(flat: false).branch { rows ->
        batched: canBatch && rows.size() > 1 && hasDistinctComplexTaskNames(rows)
        single: true
    }
    OpenDDEFromComplex(partitioned.single.flatMap { it })
    OpenDDEFromComplexBatch(partitioned.batched.map { rows ->
        def samples = rows.collect { it[0] }
        def jsons = rows.collect { it[1] }
        def preparedMsa = rows[0][2]
        tuple(samples, jsons, preparedMsa)
    })
    def batch_canonical = OpenDDEFromComplexBatch.out.batch_entries_out.flatMap { batch_samples, entries_root ->
        (0..<batch_samples.size()).collect { idx ->
            def entryDir = entries_root.resolve("entry_${idx}")
            def manifestPath = entryDir.resolve('producer_candidates.json')
            def cifs = collectRegularFilesWithSuffix(entryDir.resolve('predictions'), ['.cif'])
            tuple(batch_samples[idx], manifestPath, cifs)
        }
    }
    canonical_structures = OpenDDEFromComplex.out.canonical_structures.mix(batch_canonical)

    emit:
    canonical_structures = canonical_structures
}


// Workflow for structure prediction from sequence
workflow structure_prediction_wf {
    take:
    input_ch // Channel of [sequence, sequence_name]


    main:
    def pred_method = params.pred_method ?: 'boltz'
    def boltz_use_msa = resolveBooleanParam(params.boltz_use_msa, false)
    def protenix_use_msa = resolveBooleanParam(params.protenix_use_msa, true)
    def esmComplexDocument = pred_method == 'esmfold2' ? esmfold2ComponentDocument(params) : null
    typed_inputs = normalizeSequenceProducerInputs(input_ch, esmComplexDocument)
    if (pred_method in ['boltz', 'boltz_protenix']) {
        typed_inputs = checkedBoltzInputs(typed_inputs,
            boltz_use_msa ? 'BoltzFromSequenceWithMSATask' : 'BoltzFromSequenceTask')
    }


    structures = channel.empty()
    canonical_structures = channel.empty()


    // Determine which predictors need MSA
    def need_boltz_msa  = (pred_method in ['boltz', 'boltz_protenix'] && boltz_use_msa)
    // Protenix resolves its own MSA backend in the prediction module.
    // Do not trigger parent GenerateLocalMSA just because Protenix MSA is enabled.
    def need_msa = need_boltz_msa


    if (need_msa) {
        def provided_msa = params.boltz_prepared_msa_dir ? file(params.boltz_prepared_msa_dir, checkIfExists: true) : (params.msa_path ? file(portableBoltzInputPath(params.msa_path)) : null)
        def hasProvidedMsa = provided_msa && provided_msa.exists()


        if (hasProvidedMsa) {
            // Use precomputed MSA (e.g., from MSA batch job)
            def inputs_with_msa = typed_inputs.map { producer_meta, seq, name ->
                tuple(producer_meta, seq, name, provided_msa)
            }


            if (pred_method == 'boltz' || pred_method == 'boltz_protenix') {
                BoltzFromSequenceWithMSA(inputs_with_msa)
                structures = structures.mix(BoltzFromSequenceWithMSA.out.pdbs, BoltzFromSequenceWithMSA.out.cifs)
                canonical_structures = canonical_structures.mix(BoltzFromSequenceWithMSA.out.canonical_structures)
            }


            if (pred_method == 'protenix' || pred_method == 'boltz_protenix') {
                // Protenix takes [sequence, name] and handles MSA internally via protenix prep
                ProtenixSequenceDispatch(typed_inputs)
                protenix_canonical_outputs = canonicalProducerOutputs(
                    ProtenixSequenceDispatch.out.typed_cifs, 'protenix'
                )
                structures = structures.mix(
                    protenix_canonical_outputs.map { producer_meta, predicted -> predicted }
                )
                canonical_structures = canonical_structures.mix(protenix_canonical_outputs)
            }
        } else {
            def queries = typed_inputs.map { meta, seq, name -> tuple(seq, name) }.unique { it[0] }
            GenerateLocalMSA(queries)
            def alignments = GenerateLocalMSA.out.msa.map { seq, name, msa -> tuple(seq, msa) }
            def inputs_with_msa = typed_inputs.map { meta, seq, name -> tuple(seq, meta, name) }
                .combine(alignments, by: 0).map { seq, meta, name, msa -> tuple(meta, seq, name, msa) }


            // STEP 3: Run predictions with cached MSA
            if (pred_method == 'boltz' || pred_method == 'boltz_protenix') {
                BoltzFromSequenceWithMSA(inputs_with_msa)
                structures = structures.mix(BoltzFromSequenceWithMSA.out.pdbs, BoltzFromSequenceWithMSA.out.cifs)
                canonical_structures = canonical_structures.mix(BoltzFromSequenceWithMSA.out.canonical_structures)
            }


            if (pred_method == 'protenix' || pred_method == 'boltz_protenix') {
                ProtenixSequenceDispatch(typed_inputs)
                protenix_canonical_outputs = canonicalProducerOutputs(
                    ProtenixSequenceDispatch.out.typed_cifs, 'protenix'
                )
                structures = structures.mix(
                    protenix_canonical_outputs.map { producer_meta, predicted -> predicted }
                )
                canonical_structures = canonical_structures.mix(protenix_canonical_outputs)
            }
        }
    }
    else {
        // No MSA needed - run directly
        if (pred_method == 'boltz' || pred_method == 'boltz_protenix') {
            BoltzFromSequence(typed_inputs)
            structures = structures.mix(BoltzFromSequence.out.pdbs, BoltzFromSequence.out.cifs)
            canonical_structures = canonical_structures.mix(BoltzFromSequence.out.canonical_structures)
        }


        if (pred_method == 'protenix' || pred_method == 'boltz_protenix') {
            // Protenix handles its own MSA via built-in protenix prep or ESM
            ProtenixSequenceDispatch(typed_inputs)
            protenix_canonical_outputs = canonicalProducerOutputs(
                ProtenixSequenceDispatch.out.typed_cifs, 'protenix'
            )
            structures = structures.mix(
                protenix_canonical_outputs.map { producer_meta, predicted -> predicted }
            )
            canonical_structures = canonical_structures.mix(protenix_canonical_outputs)
        }


        if (pred_method == 'opendde') {
            // OpenDDE v2 consumes controller-prepared Neurosnap/ColabFold MSAs
            OpenDDESequenceDispatch(typed_inputs)
            opendde_canonical_outputs = canonicalProducerOutputs(
                OpenDDESequenceDispatch.out.typed_cifs, 'opendde'
            )
            structures = structures.mix(
                opendde_canonical_outputs.map { producer_meta, predicted -> predicted }
            )
            canonical_structures = canonical_structures.mix(opendde_canonical_outputs)
        }


        if (pred_method == 'esmfold2') {
            def esmfold2_outputs
            if (params.containsKey('core_protein_scientific_contract') || params.sequence_batch_json_path) {
                def esmSettings = new LinkedHashMap(params)
                if (params.sequence_batch_json_path) esmSettings.core_protein_scientific_contract = 1
                ESMFold2MSADispatch(esmfold2ContractInputs(typed_inputs, esmSettings))
                esmfold2_outputs = ESMFold2MSADispatch.out.typed_cifs
            } else {
                ESMFold2SequenceDispatch(typed_inputs)
                esmfold2_outputs = ESMFold2SequenceDispatch.out.typed_cifs
            }
            esmfold2_canonical_outputs = canonicalProducerOutputs(
                esmfold2_outputs, 'esmfold2'
            )
            structures = structures.mix(
                esmfold2_canonical_outputs.map { producer_meta, predicted -> predicted }
            )
            canonical_structures = canonical_structures.mix(esmfold2_canonical_outputs)
        }
    }


    canonical_structures = canonical_structures.unique { producer_meta, predicted ->
        def producerIdentity = producer_meta.producer_artifact_id ?: producer_meta.producer_artifact_key
        def representationKey = producer_meta.producer_output_key ?: producer_meta.producer_artifact_key
        def representationStem = representationKey.toString().replaceFirst(/\.(pdb|cif|mmcif)$/, '')
        def representationDigest = producer_meta.producer_representation_sha256 ?:
            producer_meta.producer_artifact_sha256 ?: producer_meta.producer_artifact_key
        "${producer_meta.producer_method}:${producerIdentity}:${producer_meta.producer_rank}:${representationStem}:${representationDigest}"
    }


    emit:
    structures
    canonical_structures
}


// ─────────────────────────────────────────────────────────────────────────────
// COMPLEX PREDICTION WORKFLOW
// ─────────────────────────────────────────────────────────────────────────────
// Centralized routing for complex (multi-chain + ligand) structure predictions.
// Dispatches to the appropriate predictor based on params.pred_method.
// Input: channel of [name, complex_json, msa_file] tuples


workflow complex_prediction_wf {
    take:
    input_ch  // Channel of [name, complex_json, msa_file]


    main:
    def pred_method = params.pred_method ?: 'boltz'
    boltz_inputs = !(pred_method in ['protenix', 'opendde']) ? checkedBoltzInputs(input_ch, 'BoltzFromComplex') : input_ch


    structures = channel.empty()
    canonical_candidates = channel.empty()


    if (pred_method == 'protenix') {
        // Convert BMS JSON → Protenix-format JSON, then predict.
        PrepProtenixComplex(input_ch.map { name, complexJson, msaFile ->
            tuple(name, complexJson, msaFile, params.protenix_prepared_msa_dir ? file(params.protenix_prepared_msa_dir, checkIfExists: true) : [])
        })
        ProtenixComplexDispatch(PrepProtenixComplex.out.protenix_json)
        canonical_candidates = complexCanonicalProducerOutputs(
            ProtenixComplexDispatch.out.canonical_structures, 'protenix'
        )
        structures = canonical_candidates.map { producer_meta, predicted -> predicted }
    }
    else if (pred_method == 'opendde') {
        // Convert BMS JSON -> OpenDDE v2 JSON, then predict.
        PrepOpenDDEComplex(input_ch.map { name, complexJson, msaFile ->
            tuple(name, complexJson, msaFile, params.opendde_prepared_msa_dir ? file(params.opendde_prepared_msa_dir, checkIfExists: true) : [])
        })
        OpenDDEComplexDispatch(PrepOpenDDEComplex.out.opendde_json)
        canonical_candidates = complexCanonicalProducerOutputs(
            OpenDDEComplexDispatch.out.canonical_structures, 'opendde'
        )
        structures = canonical_candidates.map { producer_meta, predicted -> predicted }
    }
    else if (pred_method == 'boltz_protenix') {
        // Run both Boltz + Protenix in parallel without collapsing producer identity.
        PrepareComplexWithMSA(boltz_inputs)
        BoltzComplexDispatch(PrepareComplexWithMSA.out.prepared)


        PrepProtenixComplex(input_ch.map { name, complexJson, msaFile ->
            tuple(name, complexJson, msaFile, params.protenix_prepared_msa_dir ? file(params.protenix_prepared_msa_dir, checkIfExists: true) : [])
        })
        ProtenixComplexDispatch(PrepProtenixComplex.out.protenix_json)


        boltz_candidates = complexCanonicalProducerOutputs(
            BoltzComplexDispatch.out.canonical_pdbs
        )
        protenix_candidates = complexCanonicalProducerOutputs(
            ProtenixComplexDispatch.out.canonical_structures, 'protenix'
        )
        canonical_candidates = boltz_candidates.mix(protenix_candidates)
        structures = canonical_candidates.map { producer_meta, predicted -> predicted }
    }
    else {
        // Default: Boltz-2 complex prediction.
        PrepareComplexWithMSA(boltz_inputs)
        BoltzComplexDispatch(PrepareComplexWithMSA.out.prepared)
        canonical_candidates = complexCanonicalProducerOutputs(
            BoltzComplexDispatch.out.canonical_pdbs
        )
        structures = canonical_candidates.map { producer_meta, predicted -> predicted }
    }


    emit:
    structures
    canonical_candidates
}
