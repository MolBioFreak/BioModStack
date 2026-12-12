import { useQuery } from '@tanstack/react-query';
import { fetchModelById, type StructureToOpenDDEJsonResponse } from '../../../lib/api';
import {
    OPENDDE_WEIGHTS_LICENSE,
    type OpenDDEBond,
    type OpenDDEComponent,
    type OpenDDEDistanceConstraint,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from '../chemistryModel/types';
import { openddeChemistryErrors, openddeSettingsErrors } from '../chemistryModel/validationAndRemap';
import { OpenDDEDistanceConstraintsSection } from './OpenDDEDistanceConstraintsSection';
import { OpenDDEEntityChemistrySection } from './OpenDDEEntityChemistrySection';
import { OpenDDEStructureImportSection } from './OpenDDEStructureImportSection';
import { OpenDDERuntimeControls } from './OpenDDERuntimeControls';
import { OpenDDETfgGuidanceSection } from './OpenDDETfgGuidanceSection';
import { hintClass } from './styles';

export interface OpenDDEChemistryControlsProps {
    settings: OpenDDESettings;
    onSettingsChange: (next: OpenDDESettings) => void;
    components: OpenDDEComponent[];
    onComponentChange: (key: string, patch: Partial<OpenDDEComponent>) => void;
    bonds?: OpenDDEBond[];
    onBondsChange: (bonds: OpenDDEBond[]) => void;
    distanceConstraint?: OpenDDEDistanceConstraint;
    onDistanceConstraintChange: (next: OpenDDEDistanceConstraint | undefined) => void;
    tfgConstraint?: OpenDDETfgConstraint;
    onTfgConstraintChange: (next: OpenDDETfgConstraint | undefined) => void;
    disabled?: boolean;
    hideRuntimeControls?: boolean;
    hideValidationAlerts?: boolean;
    onImportStructure?: (result: StructureToOpenDDEJsonResponse) => void;
}

export function OpenDDEChemistryControls({
    settings,
    onSettingsChange,
    components,
    onComponentChange,
    bonds,
    onBondsChange,
    distanceConstraint,
    onDistanceConstraintChange,
    tfgConstraint,
    onTfgConstraintChange,
    disabled = false,
    hideRuntimeControls = false,
    hideValidationAlerts = false,
    onImportStructure,
}: OpenDDEChemistryControlsProps) {
    const modelQuery = useQuery({
        queryKey: ['model', 'opendde'],
        queryFn: () => fetchModelById('opendde'),
    });
    const schema = modelQuery.data?.data?.modes?.find((mode: { id: string }) => mode.id === 'complex')?.parameter_schema;

    const validationErrors = [
        ...openddeSettingsErrors(settings),
        ...openddeChemistryErrors(
            components.map((component) => component.id),
            bonds,
            distanceConstraint,
            tfgConstraint,
        ),
    ];

    return (
        <section aria-label="OpenDDE v2 settings and chemistry" className="space-y-4">
            {!hideRuntimeControls && (
                <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h3 className="text-sm font-semibold text-indigo-300">OpenDDE v2 Settings</h3>
                            <p className={hintClass}>
                                1B all-atom co-folding · {OPENDDE_WEIGHTS_LICENSE} (internal R&amp;D only; excluded from public guest surfaces).
                            </p>
                        </div>
                        {schema && (
                            <span className="text-[11px] text-slate-400">
                                Native contract: {schema.schema_name} v{schema.schema_version}
                            </span>
                        )}
                    </div>

                    <OpenDDERuntimeControls
                        settings={settings}
                        onSettingsChange={onSettingsChange}
                        disabled={disabled}
                    />
                </>
            )}

            {onImportStructure && (
                <OpenDDEStructureImportSection
                    onImportStructure={onImportStructure}
                    disabled={disabled}
                />
            )}

            <OpenDDEEntityChemistrySection
                components={components}
                onComponentChange={onComponentChange}
                bonds={bonds}
                onBondsChange={onBondsChange}
                disabled={disabled}
            />

            <OpenDDEDistanceConstraintsSection
                componentCount={components.length}
                distanceConstraint={distanceConstraint}
                onDistanceConstraintChange={onDistanceConstraintChange}
                disabled={disabled}
            />

            <OpenDDETfgGuidanceSection
                settings={settings}
                onSettingsChange={onSettingsChange}
                componentCount={components.length}
                tfgConstraint={tfgConstraint}
                onTfgConstraintChange={onTfgConstraintChange}
                disabled={disabled}
            />

            {!hideValidationAlerts && validationErrors.length > 0 && (
                <div className="space-y-1">
                    {validationErrors.map((error) => (
                        <p key={error} role="alert" className="rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                            {error}
                        </p>
                    ))}
                </div>
            )}
        </section>
    );
}
