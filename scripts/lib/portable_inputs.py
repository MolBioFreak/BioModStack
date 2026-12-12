"""Typed native input references and placement bindings, not a scientific compiler.

The core is stdlib-only. YAML callers supply their native safe loader/dumper;
JSON discovery never imports an API or a scientific runtime. Archived documents
are never modified. Bindings are supplied by the trusted placement owner.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import stat

ENV = "BMS_PORTABLE_INPUT_BINDINGS"
SCHEMA = "bms.portable-input-bindings.v1"
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024


def _contained(path, roots):
    candidate = Path(os.path.abspath(path))
    resolved = candidate.resolve(strict=True)
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise ValueError(f"Portable input outside approved roots: {candidate}")
    return resolved


def file_stamp(path):
    """Invocation-local change identity; access time is not a mutation."""
    info = path.stat(follow_symlinks=False)
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _identity(path):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Portable input must be a regular file")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            digest.update(block)
    return digest.hexdigest(), size


def selected_weight_member(root, relative, *, sha256):
    """Resolve a native name within its selected layout or exact pinned object.

    A pinned layout's only external authority is the selected digest's existing
    acquisition object, not a configurable collection of allowed roots.
    """
    import re
    if not re.fullmatch(r"[0-9a-f]{64}", str(sha256)):
        raise ValueError("Invalid selected weight digest")
    member = Path(relative)
    if (not isinstance(relative, str) or '\\' in relative or member.is_absolute()
            or any(p in {'', '.', '..'} for p in relative.split('/'))):
        raise ValueError("Invalid selected weight member")
    root = Path(root).resolve(strict=True)
    target = (root / member).resolve(strict=True)
    if not target.is_relative_to(root):
        # layouts/<dependency>/<layout digest> is the publisher's existing
        # namespace. Only its digest-selected CAS leaf may escape that layout.
        if (root.parent.parent.name != "layouts" or
                not re.fullmatch(r"[0-9a-f]{64}", root.name) or
                target != root.parents[2] / "objects" / "sha256" / sha256 / "runtime.sif"):
            raise ValueError("Selected weight escapes configured layout authority")
    return target


def cm_checkpoint_inventory(document, *, weights_root):
    """Inventory the sealed selection, including retained versions, without copies.

    The sealed digest selects the acquisition object. A legacy native name is
    usable only when it still has those exact bytes; never substitute a default.
    """
    import re
    digest = document["confornets"]["checkpoint"]["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
        raise ValueError("Invalid CM checkpoint digest")
    root = Path(weights_root).resolve(strict=True)
    object_path = root / "objects" / "sha256" / digest / "runtime.sif"
    if object_path.exists():
        # Keep generic CAS/image custody: no-follow regular single-link object.
        from .shared_runtime_images import _file, _hash, _check_file
        with _file(object_path) as (fd, parent, before):
            if before.st_nlink != 1 or _hash(fd) != digest:
                raise ValueError("CM selected object identity mismatch")
            _check_file(object_path, fd, parent, before)
            path, size = object_path, before.st_size
    else:
        layout = (root / 'openfold3').resolve(strict=True)
        if not layout.is_relative_to(root):
            raise ValueError('CM checkpoint layout escapes managed weights root')
        path = selected_weight_member(layout, "of3-p2-155k.pt", sha256=digest)
        from .shared_runtime_images import _file, _hash
        with _file(path) as (fd, parent, before):
            observed = _hash(fd)
            after = os.fstat(fd)
            visible = path.stat(follow_symlinks=False)
            fields = ('st_dev', 'st_ino', 'st_mode', 'st_size', 'st_mtime_ns')
            if (observed != digest or any(getattr(before, key) != getattr(row, key)
                    for key in fields for row in (after, visible))):
                raise ValueError("CM selected checkpoint digest/identity mismatch")
            size = before.st_size
    return {str(path): dict(sha256=digest, size_bytes=size, format="pt", path=str(path))}


def bind_cm_checkpoint(document, *, owner, runtime_references):
    """Bind sealed logical identity to an exact inventoried installed member.

    The caller owns inventory and placement; this does not select a default,
    acquire bytes, rewrite a request or create another payload registry.
    Returned shape is the existing portable envelope's binding entry.
    """
    checkpoint = document["confornets"]["checkpoint"]
    source = os.path.abspath(Path(owner).parent / checkpoint["path"])
    matches = [(path, item) for path, item in runtime_references.items()
               if item.get("sha256") == checkpoint["sha256"]]
    if not matches:
        raise ValueError("CM checkpoint digest is not a selected dependency")
    path, selected = sorted(matches, key=lambda pair: str(pair[0]))[0]
    selector = ["confornets", "checkpoint", "path"]
    reference = dict(selected, source_path=str(path), reference_path=source,
                     owner=str(owner), selector=selector, role="runtime")
    reference["logical_id"] = "native-runtime:" + hashlib.sha256(
        json.dumps([source, str(owner), selector], separators=(",", ":")).encode()).hexdigest()
    return {"reference": reference, "path": str(path)}


def _bindings():
    value = os.environ.get(ENV)
    if not value:
        return None
    path = Path(value)
    if path.stat().st_size > MAX_DOCUMENT_BYTES:
        raise ValueError("Portable bindings exceed document bound")
    payload = json.loads(path.read_bytes())
    if payload.get("schema") != SCHEMA or not payload.get("roots"):
        raise ValueError("Invalid portable input binding schema/roots")
    return payload


def resolve_input_path(value, *, owner=None):
    """Resolve an exact file binding and verify bytes; local use is unchanged.

    Relative references are interpreted against their native document owner.
    Unbound worker-created files must remain inside approved worker roots.
    Directory bindings are exact root identities, never prefix replacements.
    """
    raw = Path(value)
    if not raw.is_absolute() and owner:
        raw = Path(owner).parent / raw
    payload = _bindings()
    if payload is None:
        return raw
    key = os.path.abspath(raw)
    roots = [Path(root).resolve(strict=False) for root in payload["roots"]]
    raw_value_str = str(value).strip()
    matches = [item for item in payload.get("bindings", [])
               if key in (item["reference"]["source_path"], item["reference"].get("reference_path"), item["path"])
               or (not Path(value).is_absolute() and raw_value_str and raw_value_str == item["reference"].get("relative_source_path"))]
    # Nextflow may stage an exact verified artifact through a task symlink.
    # Only its already-declared immutable target is accepted, never a new read.
    if not matches and raw.exists():
        target = str(raw.resolve(strict=True))
        matches = [item for item in payload.get("bindings", []) if item["path"] == target]
    if matches:
        identities = {(item["path"], item["reference"]["sha256"], item["reference"]["size_bytes"])
                      for item in matches}
        if len(identities) != 1:
            raise ValueError("Ambiguous portable input binding")
        target, digest, size = identities.pop()
        path = _contained(target, roots)
        if _identity(path) != (digest, size):
            raise ValueError("Portable input binding digest/size mismatch")
        return path
    directories = [item for item in payload.get("directories", [])
                   if key in (item["source_path"], item["path"])]
    if directories:
        if len({item["path"] for item in directories}) != 1:
            raise ValueError("Ambiguous portable directory binding")
        path = _contained(directories[0]["path"], roots)
        if not path.is_dir():
            raise ValueError("Portable directory binding is not a directory")
        return path
    # A relative reference can be rooted at a relocated immutable document.
    # Translate its owner back to the source identity for exact lookup, not a
    # global pathname replacement and not an arbitrary directory prefix alias.
    if owner and not Path(value).is_absolute():
        source_owners = {item["reference"]["source_path"] for item in payload.get("bindings", [])
                         if os.path.abspath(owner) == item["path"]}
        if len(source_owners) == 1:
            return resolve_input_path(Path(source_owners.pop()).parent / value)
    return _contained(raw, roots)


def trusted_results_root(default):
    payload = _bindings()
    if payload is None:
        return Path(default).resolve()
    root = payload.get("results_root")
    if not root:
        raise ValueError("Portable canonical request requires worker results_root binding")
    return _contained(root, [Path(p).resolve(strict=False) for p in payload["roots"]])


def native_reference_fields(document, format):
    """Yield (selector tuple, native path, role); no arbitrary string walking."""
    def field(obj, key, prefix, role="input"):
        value = obj.get(key) if isinstance(obj, dict) else None
        if isinstance(value, str) and value and value != "empty":
            yield prefix + (key,), value, role
    if format == "md-job":
        inp = document.get("input", {})
        for key in ("structure", "coordinates", "topology"):
            yield from field(inp, key, ("input",), key)
        if document.get("schema") == "bms.md.job.v3":
            for key in ("tpr", "checkpoint", "index", "restraint_reference"):
                yield from field(inp, key, ("input",), key)
            for i, window in enumerate(document.get("windows") or []):
                yield from field(window, "coordinates", ("windows", i), "coordinates")
            for i, stage in enumerate(document.get("stages", [])):
                yield from field(stage, "mdp_file", ("stages", i), "mdp")
        closure = inp.get("topology_closure", {})
        for i, item in enumerate(closure.get("files", [])):
            yield ("input", "topology_closure", "files", i, "path"), str(Path(closure["root"]) / item["path"]), "topology-include"
    elif format == 'bc2-compilation':
        # Only executable source reads, not requested_settings provenance or
        # project_folder (a native output destination), belong to input closure.
        request = document.get('native_request', {})
        for i, target in enumerate(request.get('targets', [])):
            yield from field(target, 'target_path', ('native_request', 'targets', i), 'target')
        yield from field(request, 'binder_scaffold', ('native_request',), 'scaffold')
    elif format == "boltz-authority":
        for source in document.get("input_files", {}):
            yield ("input_files", source), source, "input"
    elif format == "protenix-complex":
        for i, component in enumerate(document.get("components", [])):
            for key, role in (("ligand_file", "ligand"), ("unpairedMsaPath", "msa"),
                              ("pairedMsaPath", "msa"), ("templatesPath", "template")):
                yield from field(component, key, ("components", i), role)
            yield from field(component.get("msa", {}), "precomputed_msa_dir",
                             ("components", i, "msa"), "msa")
    elif format == "boltz-complex":
        for i, component in enumerate(document.get("components", [])):
            yield from field(component, "msa_path", ("components", i), "msa")
    elif format == "boltz-batch":
        for i, entry in enumerate(document):
            yield from field(entry, "complex_json", (i,), "boltz-complex")
    elif format == "boltz-yaml":
        for i, entry in enumerate(document.get("sequences", [])):
            yield from field(entry.get("protein", {}), "msa", ("sequences", i, "protein"), "msa")
            ligand = entry.get("ligand", {})
            if not ligand.get("smiles") and not ligand.get("ccd"):
                yield from field(ligand, "path", ("sequences", i, "ligand"), "ligand")
        for i, entry in enumerate(document.get("templates", [])):
            for key in ("cif", "pdb"):
                yield from field(entry, key, ("templates", i), "template")
    elif format == "shape-request":
        # The existing immutable request owns these snapshots. Original paths
        # and requested_* settings are provenance, never fresh input reads.
        for i, source in enumerate(document.get("native_input_sources", [])):
            yield from field(source, "path", ("native_input_sources", i))
    elif format == "laproteina-evaluation":
        for key in ("source_directory", "config_path"):
            yield from field(document, key, (), "native-snapshot")
    elif format == "protein-cad":
        for section, fields in {"laproteina": ("motif_pdb", "checkpoint_dir", "data_path"),
                                "disco": ("input_json_path", "compiled_input_json", "ligand_sdf", "checkpoint_path", "hf_cache_path", "cutlass_path")}.items():
            if document.get("backend") and section != document["backend"]:
                continue
            for key in fields:
                role = "runtime" if key in {"checkpoint_dir", "data_path", "checkpoint_path", "hf_cache_path", "cutlass_path"} else "disco-json" if "json" in key else "input"
                yield from field(document.get(section, {}), key, (section,), role)
    elif format == "disco-json":
        for i, job in enumerate(document):
            for j, entry in enumerate(job.get("sequences", [])):
                ligand = entry.get("ligand", {}).get("ligand")
                if isinstance(ligand, str) and ligand.startswith("FILE_"):
                    yield (i, "sequences", j, "ligand", "ligand"), ligand[5:], "ligand"
    elif format == "cm-request":
        settings = document.get("confornets", {})
        for key in ("checkpoint", "config"):
            yield from field(settings.get(key), "path", ("confornets", key), "runtime-snapshot" if key == "checkpoint" else "input")
        for i, item in enumerate(settings.get("references", [])):
            yield from field(item, "staged_path", ("confornets", "references", i), "reference")
        yield from field(settings.get("transfer_source"), "staged_path", ("confornets", "transfer_source"), "transfer-source")
        bioemu2 = document.get("bioemu2")
        propagation = bioemu2.get("propagation") if isinstance(bioemu2, dict) else None
        x0_sources = propagation.get("x0_sources") if isinstance(propagation, dict) else None
        if isinstance(x0_sources, list):
            for i, item in enumerate(x0_sources):
                yield from field(item, "staged_path", ("bioemu2", "propagation", "x0_sources", i), "reference")


def bind_native_document(document, format, *, owner=None):
    """Make a derived execution object; identities in original stay untouched."""
    if format in {"boltz-authority", "cm-request"}:
        raise ValueError("Sealed native authority must use access bindings, not derived documents")
    result = copy.deepcopy(document)
    for selector, value, role in native_reference_fields(document, format):
        # MD closure members retain relative names; the native copy owner resolves
        # each member independently, preserving topology include semantics.
        if format == "md-job" and role == "topology-include":
            continue
        target = result
        for part in selector[:-1]:
            target = target[part]
        path = str(resolve_input_path(value, owner=owner))
        target[selector[-1]] = "FILE_" + path if format == "disco-json" else path
    return result


def _format(document, path):
    if isinstance(document, dict):
        if document.get("schema") == "laproteina_evaluation_request_v1":
            return "laproteina-evaluation"
        if document.get('schema_version') == 1 and 'native_request' in document and 'upstream_commit' in document:
            return 'bc2-compilation'
        if str(document.get("schema", "")).startswith("bms.md.job."):
            return "md-job"
        if document.get("schema_name") == "cm_request" and "request_sha256" in document:
            return "cm-request"
        if document.get("backend") in {"disco", "laproteina"}:
            return "protein-cad"
        if document.get("schema_name") == "boltz_launch_authority":
            return "boltz-authority"
        if "components" in document:
            return "boltz-complex"
        if "sequences" in document:
            return "boltz-yaml"
    if isinstance(document, list) and document:
        if isinstance(document[0], dict) and "complex_json" in document[0]:
            return "boltz-batch"
        if isinstance(document[0], dict) and "sequences" in document[0]:
            return "disco-json"
    return "json"


def prepared_generation_source_fields(model_id, mode, params):
    """Original source settings are provenance once the native tree is prepared.

    Do not reacquire controller sources on replay; only these model-owned input
    slots are superseded. Other parameters retain existing discovery behavior.
    """
    if model_id == 'laproteina' and params.get('laproteina_evaluation_input_closure'):
        return {'laproteina_evaluation_request', 'native_sources'}
    rfd4_selected = (model_id == 'rfd4_proteina' or
                     (model_id == 'protein_modification_experimental' and
                      mode == 'de_novo_design' and params.get('generator') == 'rfd4_proteina'))
    if rfd4_selected and params.get('rfd4_input_closure'):
        return {'rfd4_request', 'native_sources'}
    complexa_selected = (model_id == 'complexa' or
                        (model_id == 'protein_modification_experimental' and
                         mode == 'de_novo_design' and params.get('generator') == 'complexa'))
    if complexa_selected and params.get('complexa_request_dir'):
        return {'complexa_request', 'native_sources'}
    if (model_id == 'protonpottsmpnn' and mode == 'redesign'
            and params.get('protonpottsmpnn_design_request') and params.get('protonpottsmpnn_design_input')):
        return {'target_pdb', 'source_pdb_path', 'pdb_paths', 'source_identity_json',
                'selected_input_dir', 'selected_input_manifest', 'source_selection_manifest_path'}
    if (model_id == 'ligandmpnn' and mode in {'ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'}
            and params.get('ligandmpnn_design_request') and params.get('ligandmpnn_design_input')):
        return {'target_pdb', 'ligand_pdb'}
    if (model_id == 'caliby_experimental' and mode in {'ensemble_design', 'sidechain_pack'}
            and params.get('caliby_request_dir')):
        return {'ensembles', 'structures'}
    if (model_id == 'ppiflow' and mode in {'protein_binder', 'antibody_binder', 'nanobody_binder'}
            and params.get('ppiflow_generation_request')):
        return {'target_pdb', 'framework_pdb', 'input_csv'}
    if model_id in {'boltzgen', 'boltzgen_child'} and params.get('boltzgen_yaml_config'):
        return {'target_pdb', 'input_pdb', 'ligand_pdb', 'dna_structure', 'scaffold_path',
                'boltzgen_target_pdb_path', 'boltzgen_input_pdb', 'boltzgen_ligand_pdb',
                'boltzgen_dna_structure', 'boltzgen_scaffold_path', 'boltzgen_nanobody_scaffold_specs'}
    return set()


NGS_OPTIONAL_INPUTS = frozenset({"pod5_dir", "sample_sheet", "duplex_pairs",
    "wf_clone_primers", "wf_clone_insert_reference", "wf_clone_host_reference",
    "wf_clone_regions_bedfile", "reference_set_manifest", "comparison_panel_snapshot"})


def selected_ngs_input_fields(mode, params):
    """Transport-only native selections; do not expand the approval roster."""
    selected = set()
    if params.get("pod5_dir"):
        selected.update({"pod5_dir", "sample_sheet", "duplex_pairs"})
    workflow = params.get("ont_workflow_id") or {
        "clone_validation": "wf_clone_validation",
        "construct_screening": "ont_construct_screening",
        "pooled_reference_assignment": "ont_pooled_reference_assignment",
    }.get(mode, mode)
    if workflow == "wf_clone_validation" or (workflow == "ont_construct_screening"
                                              and params.get("run_assembly") is True):
        selected.update(key for key in NGS_OPTIONAL_INPUTS if key.startswith("wf_clone_"))
    if workflow == "ont_pooled_reference_assignment":
        selected.add("reference_set_manifest")
    run_qc = params.get("run_fastq_qc", params.get("run_multimer_qc", True)) is not False
    if workflow == "ont_construct_screening":
        run_qc = params.get("run_fastq_qc") is not False
    if workflow in {"ont_fastq_qc", "ont_plasmid_qc", "ont_construct_screening"} and run_qc and params.get("reference_fasta"):
        selected.add("comparison_panel_snapshot")
    return {key: params[key] for key in sorted(selected) if params.get(key)}


def discover_native_input_references(model_id, mode, params, generated_inputs, *, output_dir, allowed_roots, yaml_loader=None, runtime_references=None, document_owners=None, input_inventory=None):
    """Discover declared native closure. YAML uses the caller's native safe loader.

    Generated inputs must already be materialized; their immutable payload is
    checked if supplied by the compiler. Runtime fields are labeled separately.
    """
    roots = [Path(p).resolve(strict=False) for p in allowed_roots]
    records = []
    visited = set()
    scanned_directories = set()
    identities = {}
    inventory_supplied = runtime_references is not None
    runtime_references = runtime_references or {}
    document_owners = document_owners or {}
    def visit(value, owner, selector, role="input", lineage=(), source_owner=None, snapshot_sha256=None):
        orig_raw = Path(value)
        raw = orig_raw
        if not raw.is_absolute():
            raw = Path(source_owner or owner).parent / raw if owner else Path(output_dir) / raw
            if not raw.exists():
                for root_candidate in roots:
                    managed_candidate = root_candidate / orig_raw
                    if managed_candidate.exists():
                        raw = managed_candidate
                        break
        if role == "runtime":
            # The dependency owner has already inventoried these bytes. Never
            # enumerate a model tree as biological input acquisition.
            key = os.path.abspath(raw)
            selected = runtime_references.get(key)
            if selected is None:
                raise ValueError(f"Native runtime reference is not a selected dependency: {key}")
            record = dict(selected, source_path=key, role=role, owner=str(owner or "params"),
                          selector=list(selector), lineage=list(lineage))
            record["logical_id"] = "native-runtime:" + hashlib.sha256(
                json.dumps([key, str(owner), selector], separators=(",", ":")).encode()).hexdigest()
            records.append(record)
            return
        path = _contained(raw, roots)
        if path.is_dir():
            if role == "runtime-snapshot":
                raise ValueError("Request-owned runtime snapshot must be a regular file")
            if path in scanned_directories:
                return
            scanned_directories.add(path)
            for child in sorted(path.rglob("*")):
                _contained(child, roots)
                if child.is_file():
                    visit(child, owner, selector + (child.relative_to(path).as_posix(),), role, lineage)
            return
        if path not in identities:
            observed = (input_inventory or {}).get(str(path))
            identities[path] = (observed[:2] if observed is not None and
                                observed[2] == file_stamp(path) else _identity(path))
        digest, size = identities[path]
        if role == "runtime-snapshot":
            if digest != snapshot_sha256:
                raise ValueError("Request-owned runtime snapshot differs from declared checkpoint digest")
            # Read-only approval binds the immutable request-owned snapshot, not
            # an installed model tree. Transport additionally proves membership
            # in the selected dependency owner's concrete runtime inventory.
            if inventory_supplied and not any(
                    item.get("sha256") == digest and item.get("size_bytes") == size
                    for item in runtime_references.values()):
                raise ValueError("Request-owned runtime snapshot is not a selected dependency")
        identity = json.dumps([model_id, mode, str(owner or "params"), selector, digest], separators=(",", ":"))
        logical_id = "native-input:" + hashlib.sha256(identity.encode()).hexdigest()
        record = dict(logical_id=logical_id, role=role, format=path.suffix.lstrip(".") or "binary", source_path=str(path), sha256=digest, size_bytes=size, owner=str(owner or "params"), lineage=list(lineage), selector=list(selector))
        if os.path.abspath(raw) != str(path):
            record["reference_path"] = os.path.abspath(raw)
        if not orig_raw.is_absolute():
            record["relative_source_path"] = str(value).strip()
            if owner:
                owner_rel = os.path.abspath(Path(owner).parent / value)
                if owner_rel != str(path):
                    record["reference_path"] = owner_rel
        if source_owner and not Path(value).is_absolute():
            record["reference_path"] = os.path.abspath(Path(owner).parent / value)
        records.append(record)
        if role == 'ppiflow-csv' and path not in visited:
            # Native CSV processed_path is a source read, unlike observational
            # original paths archived inside the prepared request JSON.
            import csv
            visited.add(path)
            with path.open(newline='') as handle:
                for index, row in enumerate(csv.DictReader(handle)):
                    if row.get('processed_path'):
                        visit(row['processed_path'], path, ('processed_path', index),
                              lineage=(*lineage, logical_id))
            return
        if path in visited or role in {"runtime", "native-snapshot"} or path.suffix.lower() not in {".json", ".yaml", ".yml"}:
            return
        visited.add(path)
        if size > MAX_DOCUMENT_BYTES:
            raise ValueError("Native reference document exceeds bound")
        data = path.read_bytes()
        if path.suffix.lower() in {".yaml", ".yml"}:
            if yaml_loader is None:
                raise ValueError("YAML native discovery requires caller's safe yaml_loader")
            document = yaml_loader(data)
        else:
            document = json.loads(data)
        fmt = _format(document, path)
        if model_id in {"protenix", "opendde"} and fmt == "boltz-complex":
            fmt = "protenix-complex"
        record["format"] = fmt
        for child_selector, child, child_role in native_reference_fields(document, fmt):
            if fmt == "cm-request" and child_role == "runtime-snapshot" and inventory_supplied:
                binding = bind_cm_checkpoint(document, owner=document_owners.get(str(path), path),
                                             runtime_references=runtime_references)
                checkpoint_record = binding["reference"]
                checkpoint_record["owner"] = str(path)
                checkpoint_record["reference_path"] = os.path.abspath(path.parent / child)
                checkpoint_record["lineage"] = [*lineage, logical_id]
                records.append(checkpoint_record)
                continue
            visit(child, path, child_selector, child_role, (*lineage, logical_id),
                  source_owner=document_owners.get(str(path)) if child_role != "msa" else None,
                  snapshot_sha256=document.get("confornets", {}).get("checkpoint", {}).get("sha256")
                  if fmt == "cm-request" and child_role == "runtime-snapshot" else None)
        if fmt == "cm-request":
            visit(path.parent / "cm_runtime_registry_v1.json", path, ("runtime_registry",), "runtime-config", (*lineage, logical_id))
            visit(path.parent / "cm_coordinate_plan_v1.json", path, ("coordinate_plan",), "coordinate-plan", (*lineage, logical_id))
            snapshots_path = path.parent / "cm_complex_snapshots_v1.json"
            if document.get("backend") in {"protenix_v2_ensemble", "opendde_v2_ensemble", "bioemu2_ensemble"} or snapshots_path.is_file():
                visit(snapshots_path, path, ("complex_snapshots",), "complex-snapshots", (*lineage, logical_id))
    keys = {"complex_json_path", "sequence_batch_json_path", "msa_path", "unpairedMsaPath", "pairedMsaPath", "bcp_input_path", "input_path", "cm_request_path", "cm_coordinate_plan_path", "md_job_config", "laproteina_motif_pdb", "disco_input_json_path", "disco_ligand_sdf", "protein_cad_request", "boltz_launch_authority_path", "boltz_prepared_msa_dir", "opendde_prepared_msa_dir", "opendde_complex_components_file", "opendde_distance_constraint_file", "opendde_tfg_constraint_file"}
    # The CAD compiler consumes the public names and emits pcad_* slots.
    # Discover the same immutable documents after compilation so nested FILE_
    # references reach the existing portable binding owner, not a JSON rewrite.
    keys.update({'pcad_laproteina_motif_pdb', 'pcad_disco_input_json_path', 'pcad_disco_jobs_source_path',
                 'pcad_disco_ligand_sdf'})
    if model_id in {'antibody_denovo', 'template_antibody_denovo'} and mode in {
            'antibody_denovo_pipeline', 'antibody_refinement_pipeline'}:
        # Full-root preview and transport must bind the actual native biological
        # inputs, not just the path strings in the selected compiler plan.
        keys.update({'target_pdb', 'selected_input_dir', 'selected_input_manifest',
                     'rfantibody_input_pdbs', 'fampnn_collected_pdbs',
                     'manual_mutation_fixed_positions_json'})
    if (model_id, mode) in {('template_antibody_denovo', 'maturation_child'),
                           ('binder_refinement', 'refine'), ('caliby_binder', 'design')}:
        keys.add('source_identity_json')
        for index, path in enumerate(str(params.get('pdb_paths') or '').split(',')):
            if path.strip():
                visit(path.strip(), None, ('pdb_paths', index))
    if params.get('mpnn_bias_AA_jsonl'):
        keys.add('mpnn_bias_AA_jsonl')
    if model_id == 'protonpottsmpnn' and mode == 'redesign':
        keys.update({'protonpottsmpnn_design_request', 'protonpottsmpnn_design_input'})
        if not (params.get('protonpottsmpnn_design_request') and params.get('protonpottsmpnn_design_input')):
            keys.add('target_pdb')
    if model_id == 'ligandmpnn' and mode in {'ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'}:
        keys.update({'ligandmpnn_design_request', 'ligandmpnn_design_input'})
        if not (params.get('ligandmpnn_design_request') and params.get('ligandmpnn_design_input')):
            keys.update({'target_pdb', 'ligand_pdb'})
    if model_id == 'caliby_experimental' and mode in {'ensemble_design', 'sidechain_pack'}:
        keys.add('caliby_request_dir')
        if not params.get('caliby_request_dir'):
            if mode == 'ensemble_design':
                for i, ensemble in enumerate(params.get('ensembles', [])):
                    for j, state in enumerate(ensemble.get('states', [])):
                        visit(state['path'], None, ('ensembles', i, 'states', j, 'path'))
            else:
                for i, state in enumerate(params.get('structures', [])):
                    visit(state['path'], None, ('structures', i, 'path'))
    if model_id == 'esmfold2':
        # Preview sees public components before the compiler writes their native
        # document. Reuse its typed MSA fields and the existing visit/roots owner;
        # esmf_use_msa controls search, not explicitly supplied component inputs.
        components = params.get('complex_components') or []
        prefix = ('complex_components',)
        if isinstance(components, dict):
            key = 'components' if 'components' in components else 'sequences'
            components = components.get(key, [])
            prefix += (key,)
        for selector, value, role in native_reference_fields(
                {'components': components}, 'boltz-complex'):
            visit(value, None, (*prefix, *selector[1:]), role)
    if model_id == 'molecular_dynamics':
        spec_input = (params.get('md_job_spec') or {}).get('input') or {}
        if spec_input.get('structure'):
            visit(spec_input['structure'], None, ('md_job_spec', 'input', 'structure'), 'native-snapshot')
    snapshot = (params.get('md_source_provenance') or {}).get('snapshot') or {}
    if snapshot.get('structure'):
        # The collector consumes this executable derivative binding as well as
        # md_job_spec.input.structure. Preserve the typed provenance around it.
        visit(snapshot['structure'], None,
              ('md_source_provenance', 'snapshot', 'structure'), 'native-snapshot')
    original_snapshot = (params.get('md_source_provenance') or {}).get('original_snapshot') or {}
    if original_snapshot.get('path'):
        # Retain the original document independently of the selected MODEL
        # derivative. Historical Jobs need not carry this optional metadata.
        visit(original_snapshot['path'], None,
              ('md_source_provenance', 'original_snapshot', 'path'), 'native-snapshot')
    if (model_id == 'rfd4_proteina' or
            (model_id == 'protein_modification_experimental' and mode == 'de_novo_design'
             and params.get('generator') == 'rfd4_proteina')) and params.get('rfd4_input_closure'):
        # The model preparation owner has already retained each selected slot,
        # including native state companions. Preserve this relative tree; never
        # deserialize state or rediscover paths inside annotation/provenance.
        visit(params['rfd4_input_closure'], None, ('rfd4_input_closure',), 'native-snapshot')
    # Prepared source trees are owned by the selected native generator, not
    # arbitrary params on another model or experimental workflow.
    generation_model = (params.get('generator')
                        if model_id == 'protein_modification_experimental'
                        and mode == 'de_novo_design' else model_id)
    if model_id == 'laproteina' and params.get('laproteina_evaluation_input_closure'):
        visit(params['laproteina_evaluation_input_closure'], None, ('laproteina_evaluation_input_closure',), 'native-snapshot')
        keys.add('laproteina_evaluation_input_closure')
    if generation_model == 'rfd4_proteina':
        keys.add('rfd4_input_closure')
    elif generation_model == 'complexa':
        if params.get('complexa_request_dir'):
            # Checked structures and explicitly consumed companions are already
            # retained by Complexa's preparation owner. Source ledgers are
            # provenance, not another native document/path discovery surface.
            visit(params['complexa_request_dir'], None, ('complexa_request_dir',), 'native-snapshot')
        keys.add('complexa_request_dir')
    if model_id in {'family_msa_protein', 'family_msa_nucleic'} and params.get('family_msa_request_dir'):
        visit(params['family_msa_request_dir'], None, ('family_msa_request_dir',), 'native-snapshot')
    if model_id == 'bindcraft2':
        keys.add('bc2_compilation')
    if model_id == 'ppiflow' and mode in {'protein_binder', 'antibody_binder', 'nanobody_binder'}:
        keys.add('ppiflow_generation_request')
        if not params.get('ppiflow_generation_request'):
            keys.update({'target_pdb', 'framework_pdb'})
            if params.get('input_csv'):
                visit(params['input_csv'], None, ('input_csv',), 'ppiflow-csv')
    if model_id in {'boltzgen', 'boltzgen_child'}:
        keys.add('boltzgen_yaml_config')
        if not params.get('boltzgen_yaml_config'):
            keys.update({'boltzgen_target_pdb_path', 'boltzgen_scaffold_path',
                         'boltzgen_input_pdb', 'boltzgen_ligand_pdb', 'boltzgen_dna_structure'})
    keys.difference_update(prepared_generation_source_fields(model_id, mode, params))
    if model_id == "nanopore":
        keys.update({"fastq_path", "reference_fasta", "bam_path"})
    # Explicit editor jobs retain their original document owner separately from
    # the reversible selected-file fallback. Discover edited/new FILE_ members too.
    jobs = params.get('pcad_disco_jobs_json', params.get('disco_jobs'))
    disco_selected = (model_id == 'protein_cad_experimental' or (
        model_id == 'protein_modification_experimental' and mode == 'de_novo_design'
    )) and params.get('pcad_backend', params.get('backend', params.get('generator', 'disco'))) == 'disco'
    if disco_selected and isinstance(jobs, str):
        jobs = json.loads(jobs)
    if disco_selected:
        fallbacks = {'pcad_disco_input_json_path', 'disco_input_json_path'}
        ligands = {'pcad_disco_ligand_sdf', 'disco_ligand_sdf'}
        keys.discard('pcad_disco_jobs_source_path')
        if jobs is not None:
            keys.difference_update(fallbacks | ligands)
            if params.get('pcad_disco_jobs_source_path'):
                # Retain original bytes, but edited jobs alone own active FILE_
                # dependencies; removed original rows must not be enumerated.
                visit(params['pcad_disco_jobs_source_path'], None,
                      ('pcad_disco_jobs_source_path',), 'native-snapshot')
        elif any(params.get(key) for key in fallbacks):
            keys.difference_update(ligands)
        elif params.get('pcad_task', params.get('design_task', params.get('task'))) != 'ligand_conditioned':
            keys.difference_update(ligands)
    for key in sorted(keys & params.keys()):
        if params[key]:
            visit(params[key], None, (key,))
    if jobs is not None and disco_selected:
        owner = params.get('pcad_disco_jobs_source_path') or None
        for selector, value, role in native_reference_fields(jobs, 'disco-json'):
            visit(value, owner, ('pcad_disco_jobs_json', *selector), role)
    custody = params.get('ont_input_provenance') or {}
    if model_id == 'nanopore' and custody.get('source') == 'managed_fastq_launch_snapshot':
        received = next((record for record in records if record['selector'] == ['fastq_path']), None)
        if (received is None or received['sha256'] != custody.get('sha256')
                or received['size_bytes'] != custody.get('size_bytes')):
            raise ValueError('Portable FASTQ differs from its immutable native launch snapshot')
    for item in generated_inputs:
        relative = item.get("relative_path") if isinstance(item, dict) else item.relative_path
        if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
            raise ValueError("Generated input requires contained relative path")
        path = Path(output_dir) / relative
        payload = item.get("payload") if isinstance(item, dict) else getattr(item, "payload", None)
        contained = _contained(path, roots)
        if payload is not None:
            if contained not in identities:
                identities[contained] = _identity(contained)
            if identities[contained] != (hashlib.sha256(payload).hexdigest(), len(payload)):
                raise ValueError("Generated native input differs from compiler bytes")
        visit(path, None, ("generated_inputs", relative))
    return list({record["logical_id"]: record for record in records}.values())


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Resolve a typed native input binding")
    parser.add_argument("operation", choices=["resolve"])
    parser.add_argument("path")
    args = parser.parse_args()
    print(resolve_input_path(args.path))
