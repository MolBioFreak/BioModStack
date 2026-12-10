"""One-process official generation/evaluation adapter; no sampler or CLI shell."""
from __future__ import annotations
import argparse
import importlib.metadata
import json
from pathlib import Path
import os
import traceback
from lib.rfd4_proteina_contract import normalize_request, native_overlay, request_identity, selected_dependencies, SOURCE_REVISION
from bms_rfd4.inputs import prepare_inputs
from bms_rfd4.publication import NativeObserver, publish


def compose_selected_config(request, config_dir, *, bindings=None):
    """Native Hydra composition, without source acquisition or runtime path binding."""
    from hydra import compose, initialize_config_dir
    from omegaconf import OmegaConf, open_dict
    request=normalize_request(request)
    groups=[]
    for group,name in request.get('groups',{}).items():
        groups.append(('+' if group=='guidance' else '')+group+'='+name)
    refold_sel = request.get('providers', {}).get('refolding_oracles')
    explicit_refold_profile = refold_sel['profile'] if isinstance(refold_sel, dict) else None
    oracle_family = request.get('oracle_parameter_family')
    use_protenix_oracle = (
        explicit_refold_profile == 'protenix'
        or (explicit_refold_profile is None and oracle_family != 'af3')
    )
    for section,selection in request.get('providers',{}).items():
        profile_name = 'af3' if (section == 'refolding_oracles' and selection['profile'] == 'protenix') else selection['profile']
        groups.append('metrics/'+section+'='+profile_name)
    with initialize_config_dir(config_dir=str(Path(config_dir).resolve()),version_base='1.3'):
        cfg=compose(config_name='inference' if request['mode']=='generate' else 'evaluate',overrides=groups)
    if use_protenix_oracle:
        protenix_cfg_path = Path(__file__).resolve().parent / 'configs/metrics/refolding_oracles/protenix.yaml'
        with open_dict(cfg):
            cfg.metrics.refolding_oracles = OmegaConf.load(protenix_cfg_path)
    native_tables={'checkpoints','rewards','save_criteria','continuation_criteria','metric_thresholds',
                   'frac_under_thresholds','input_kwarg_names','term_cutoffs','terms'}
    def apply(node,values,path=()):
        for k,v in values.items():
            # Guidance metrics are an explicit selected-name table, not partial
            # constructor overrides. An empty list must clear inherited metrics.
            replace_table=k in native_tables or (*path,k)==('guidance','metrics')
            if isinstance(v,dict) and not replace_table and k in node and OmegaConf.is_dict(node[k]) and not (
                '_target_' in v and node[k].get('_target_')!=v['_target_']):apply(node[k],v,(*path,k))
            else:node[k]=v
    with open_dict(cfg):
        apply(cfg,native_overlay(request,bindings=bindings))
    return cfg


def compose_native(request, config_dir, *, inputs, output, bundle=None, bindings=None):
    """Compose at the same owner, then bind execution-owned paths."""
    from omegaconf import OmegaConf, open_dict
    request = normalize_request(request)
    cfg = compose_selected_config(request, config_dir, bindings=bindings)
    with open_dict(cfg):
        cfg.inputs=str(Path(inputs).resolve())
        cfg.out_dir=str(Path(output).resolve())
        if request['mode']=='generate':
            cfg.hf_ckpt_path=str(Path(bundle).resolve())
            cfg.hf_ckpt_revision=None  # local single paired layout, not a second HF download
            for slot,key in [('resume_slot','search.resume_from'),('adapter_slot','adapter_path')]:
                if request.get(slot) is not None:OmegaConf.update(cfg,key,str(Path((bindings or {})[request[slot]]).resolve()),force_add=True)
    return cfg


def write_evaluation_tasks(request, identity, destination):
    """Compile typed slot labels into native task_csv using retained exact paths."""
    import csv
    if 'evaluation_tasks' not in request:return None
    paths={row['slot']:row['native'] for row in identity if 'slot' in row}
    path=Path(destination)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=['designed_structure_path','task'])
        writer.writeheader()
        for row in request['evaluation_tasks']:
            writer.writerow({'designed_structure_path':paths[row['slot']],'task':row['task']})
    return path.resolve()


def oracle_environment(request, runtime_bindings, *, cache_root=None):
    """Select only the requested refolding oracle family, through system-owned paths.

    Protenix V2 runs on colabfold-cuda CUDA kernels via PROTENIX_IMAGE,
    PROTENIX_MODEL_DIR, and PROTENIX_CCD_PATH.
    """
    deps=selected_dependencies(request)
    active=set(deps['active_oracle_profiles'])
    selected={profile for profile in active if profile=='af2'}
    for profile in active.intersection({'protenix','af3'}):
        selected.add(deps.get('oracle_parameter_family') or profile)
    result={}
    for family in selected:
        if family not in runtime_bindings:
            if request.get('oracle_parameter_family')==family:
                raise ValueError(f'Explicit {family.upper()} oracle requires its selected runtime path binding')
            continue  # Preserve official environment defaults when not explicitly rebound.
        if family == 'protenix':
            for key in ('PROTENIX_IMAGE', 'PROTENIX_MODEL_DIR', 'PROTENIX_CCD_PATH'):
                if key in runtime_bindings[family]:
                    result[key] = str(runtime_bindings[family][key])
            continue
        prefix='AF2' if family=='af2' else 'AF3'
        for suffix in ('IMAGE', 'MODEL_DIR', 'JAX_CACHE_DIR'):
            key=prefix+'_'+suffix
            if suffix == 'JAX_CACHE_DIR' and cache_root is not None:
                # The output belongs to this attempt/task, not shared immutable CAS.
                path = Path(cache_root).resolve() / family / 'jax'
                path.mkdir(parents=True, exist_ok=True)
                result[key] = str(path)
            elif key in runtime_bindings[family]:
                result[key]=str(runtime_bindings[family][key])
    # Foldseek bindings were filtered by the model-owned selected-asset compiler.
    # They are runtime authority, never an operator path or a family union.
    for key in ('FOLDSEEK_EXEC', 'CATH_FOLDSEEK_DB', 'CATH_DOMAIN_LIST'):
        if key in runtime_bindings.get('foldseek', {}):
            result[key] = str(runtime_bindings['foldseek'][key])
    return result


def run(request,bindings,output,*,bundle=None,runtime_identity=None,prepared_inputs=None,config_dir=None,oracle_runtime=None):
    from bms_rfd4.cache import compile_environment
    request = normalize_request(request)
    # rfproteina imports torch/cuEquivariance; cache paths must precede that import.
    with compile_environment(request, output):
        return _run(request, bindings, output, bundle=bundle, runtime_identity=runtime_identity,
                    prepared_inputs=prepared_inputs, config_dir=config_dir, oracle_runtime=oracle_runtime)


def _run(request,bindings,output,*,bundle=None,runtime_identity=None,prepared_inputs=None,config_dir=None,oracle_runtime=None):
    import rfproteina
    from omegaconf import OmegaConf
    request=normalize_request(request)
    root=Path(output).resolve(); root.mkdir(parents=True,exist_ok=True)
    observer=NativeObserver()
    receipt={'request_identity':request_identity(request),'reviewed_source_revision':SOURCE_REVISION,
             'runtime_identity':runtime_identity or {},'execution_status':'running',
             'native_package_version':importlib.metadata.version('rfd4-proteina')}
    cfg=None
    previous_environment={}
    try:
        environment=oracle_environment(request,oracle_runtime or {},cache_root=root/'.cache/oracles')
        previous_environment={key:os.environ.get(key) for key in environment}
        os.environ.update(environment)
        receipt['oracle_environment']=environment
        if prepared_inputs is None:
            inputs,identity=prepare_inputs(request,bindings,root/'prepared')
            receipt['input_identity']=identity
        else:
            inputs=Path(prepared_inputs).resolve()
            identity_path = inputs.parent / 'input_identity.json'
            if 'evaluation_tasks' in request:
                identity = json.loads(identity_path.read_text())  # Existing required task mapping.
            else:
                identity = []
                try:
                    if identity_path.is_file():
                        identity = json.loads(identity_path.read_text())
                except (OSError, ValueError) as exc:
                    receipt['input_identity_error'] = str(exc)  # Observation, not an execution gate.
            receipt['input_identity'] = identity
        if config_dir is None:
            import rootutils
            config_dir=rootutils.find_root(rfproteina.__file__,indicator='.project-root')/'configs'
        cfg=compose_native(request,config_dir,inputs=inputs,output=root/'native',bundle=bundle,bindings=bindings)
        if request['mode']=='evaluate':
            task_csv=write_evaluation_tasks(request,identity,root/'prepared/task_mapping.csv')
            if task_csv is not None:cfg.task_csv=str(task_csv)
        (root/'requested.json').write_text(json.dumps(request,indent=2)+'\n')
        from bms_rfd4.worker_observation import observe_metrics_workers
        _orig_release = None
        _proteina_mod = None
        if os.environ.get('PROTENIX_LAUNCHER_SOCKET_TEMPLATE'):
            try:
                import rfproteina.proteina as _proteina_mod
                from bms_rfd4.protenix_oracle import release_protenix_daemon
                _orig_release = getattr(_proteina_mod, 'release_af3_daemon', None)
                if callable(_orig_release):
                    def _release_both(timeout_s: float = 5.0) -> bool:
                        r1 = _orig_release(timeout_s=timeout_s)
                        r2 = release_protenix_daemon(timeout_s=timeout_s)
                        return bool(r1 or r2)
                    _proteina_mod.release_af3_daemon = _release_both
            except Exception:
                _orig_release = None
                _proteina_mod = None
        try:
            with observe_metrics_workers(observer, root), observer.installed():
                if request['mode']=='generate':
                    from rfproteina.generate import run_generation
                    run_generation(cfg,job_id=0)
                else:
                    from rfproteina.evaluate import run_evaluate
                    run_evaluate(cfg)
        finally:
            if _proteina_mod is not None and _orig_release is not None:
                _proteina_mod.release_af3_daemon = _orig_release
        receipt['execution_status']='completed'
    except BaseException as exc:
        receipt.update(execution_status='failed',error=f'{type(exc).__name__}: {exc}')
        raise
    finally:
        for key,value in previous_environment.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value
        if cfg is not None:
            # Includes the seed resolved/mutated by run_generation, even metrics-off.
            try:effective=OmegaConf.to_container(cfg,resolve=True)
            except Exception as exc:
                effective=OmegaConf.to_container(cfg,resolve=False)
                receipt['config_resolution_error']=str(exc)
            (root/'effective_config.json').write_text(json.dumps(effective,indent=2)+'\n')
            receipt['effective_config']='effective_config.json'
            receipt['resolved_seed']=effective.get('seed')
        (root/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
        publish(root,request,receipt,observer)
    return receipt


def rfd4_cf_fallback_reasons(request, *, oracle_runtime=None):
    from bms_rfd4.run_cf import rfd4_cf_fallback_reasons as _cf_reasons
    return _cf_reasons(request, oracle_runtime=oracle_runtime)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--request',required=True)
    parser.add_argument('--bindings',required=True)
    parser.add_argument('--bundle')
    parser.add_argument('--output',required=True)
    parser.add_argument('--prepared-inputs')
    parser.add_argument('--backend',choices=('pytorch','colabfold_cuda'),default='pytorch')
    parser.add_argument('--int8-dir',default=None)
    parser.add_argument('--ccd',default=None)
    parser.add_argument('--provenance',default=None)
    args=parser.parse_args()
    payload=json.loads(Path(args.request).read_text())
    base=Path(args.bindings).resolve().parent
    bindings={slot:str((base/path).resolve()) if not Path(path).is_absolute() else path
              for slot,path in json.loads(Path(args.bindings).read_text()).items()}
    req_obj=payload.get('request',payload)
    oracle_rt=(json.loads(os.environ['BMS_RFD4_ORACLE_RUNTIME'])
               if 'BMS_RFD4_ORACLE_RUNTIME' in os.environ else payload.get('oracle_runtime'))
    if args.backend=='colabfold_cuda':
        if not args.int8_dir:
            raise ValueError('--int8-dir is required when --backend=colabfold_cuda')
        from bms_rfd4.run_cf import DEFAULT_PROVENANCE_PATH, run_cf
        run_cf(req_obj,bindings,args.output,int8_dir=args.int8_dir,
               runtime_identity=payload.get('runtime_identity'),
               provenance_path=args.provenance or DEFAULT_PROVENANCE_PATH,
               ccd_path=args.ccd)
        return
    run(req_obj,bindings,args.output,bundle=args.bundle,
        runtime_identity=payload.get('runtime_identity'),prepared_inputs=args.prepared_inputs,
        oracle_runtime=oracle_rt)

if __name__=='__main__':main()
