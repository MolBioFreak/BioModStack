// Route identity is scientific intent: an unknown saved selector must not silently fall back.
export type ExistingDeNovoGenerator = 'boltzgen' | 'ppiflow' | 'bindcraft2' | 'opendde_co';

export function resolveExistingDeNovoGenerator(values: Record<string, unknown> = {}): ExistingDeNovoGenerator | null {
    const explicit = values.denovo_generator ?? values.generator;
    if (explicit !== undefined && explicit !== null && String(explicit).trim()) {
        const rawSelected = String(explicit).trim().toLowerCase();
        const selected = rawSelected === 'opendde' ? 'opendde_co' : rawSelected;
        if (selected !== 'boltzgen' && selected !== 'ppiflow' && selected !== 'bindcraft2' && selected !== 'opendde_co') return null;
        // A saved selector cannot override a different model-owned execution mode.
        const mode = values.mode ?? (values.stage_family === 'ppiflow' ? values.stage_mode : undefined);
        if (mode !== undefined && mode !== null && String(mode).trim()) {
            const expected = mode === 'generator_backbone_refine' ? 'ppiflow'
                : mode === 'nanobody_binder' ? 'boltzgen'
                    : mode === 'campaign' ? 'bindcraft2'
                        : mode === 'design_backbone' ? 'opendde_co' : null;
            if (expected !== selected) return null;
        }
        return selected;
    }
    const stage = values.stage_family === 'ppiflow' ? values.stage_mode : values.mode;
    if (stage === 'generator_backbone_refine') return 'ppiflow';
    if (stage === 'campaign' && (values.model_id === 'bindcraft2' || values.stage_family === 'bindcraft2')) return 'bindcraft2';
    if (stage === 'design_backbone' && (values.model_id === 'opendde' || values.stage_family === 'opendde' || values.pcad_backend === 'opendde_co')) return 'opendde_co';
    if (values.boltzgen_mode === 'nanobody_binder' || values.mode === 'nanobody_binder') return 'boltzgen';
    if (typeof stage === 'string' && stage.trim() && ![
        'binder_design', 'antibody_denovo', 'antibody_denovo_pipeline', 'antibody_refinement_pipeline',
    ].includes(stage)) return null;
    return 'boltzgen';
}

const GENERATOR_IDENTITY: Record<ExistingDeNovoGenerator, { model_id: string; mode: string; stage_family: string; stage_mode: string }> = {
    bindcraft2: { model_id: 'bindcraft2', mode: 'campaign', stage_family: 'bindcraft2', stage_mode: 'campaign' },
    ppiflow: { model_id: 'antibody_denovo', mode: 'generator_backbone_refine', stage_family: 'ppiflow', stage_mode: 'generator_backbone_refine' },
    boltzgen: { model_id: 'boltzgen', mode: 'nanobody_binder', stage_family: 'boltzgen', stage_mode: 'nanobody_binder' },
    opendde_co: { model_id: 'opendde', mode: 'design_backbone', stage_family: 'opendde', stage_mode: 'design_backbone' },
};

export function applyDeNovoGeneratorSelection(
    draft: Record<string, UntypedApiValue>,
    engine: ExistingDeNovoGenerator,
): Record<string, UntypedApiValue> {
    const next: Record<string, UntypedApiValue> = { ...draft };
    delete next.mode;
    delete next.model_id;
    delete next.stage_family;
    delete next.stage_mode;
    delete next.generator;
    return {
        ...next,
        denovo_generator: engine,
        generator: engine,
        ...GENERATOR_IDENTITY[engine],
    };
}

export function hydrateInitialStageSelection(values: Record<string, unknown> = {}) {
    return {
        sequence_design: values.initial_orchestration_sequence_design !== undefined
            ? values.initial_orchestration_sequence_design === true
            : values.seq_designer !== undefined ? values.seq_designer !== 'none'
                : [values.seq_design_fampnn, values.seq_design_caliby, values.seq_design_antifold, values.seq_design_proteinmpnn].some(value => value === true),
        ppiflow: values.initial_orchestration_ppiflow !== undefined ? values.initial_orchestration_ppiflow === true
            : values.run_ppiflow_backbone_refine === true || values.run_ppiflow_maturation === true,
        validation: values.initial_orchestration_validation !== undefined ? values.initial_orchestration_validation === true : values.run_structure_validation === true,
        qc: values.initial_orchestration_qc !== undefined ? values.initial_orchestration_qc === true
            : [values.run_frustratometer, values.run_anarcii_post, values.run_immunogenicity_scoring].some(value => value === true),
    };
}
