import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
    Button,
    Dialog,
    DialogContent,
    DialogFooter,
    DialogHeader,
    DialogTitle,
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
} from './ui';
import { formatExecutionTargetPoolLabel, type Job } from '../lib/api';
import { formatBmsBlobRefSummary, isBmsBlobRef } from '../lib/blobRefs';

export interface ExecutionPlanPreview {
    schema: 'bms.job.execution-preview.v1';
    approval_digest: string;
    admissible: boolean;
    request: Partial<Job> & { model_id: string; mode: string };
    plan: {
        requested_json: Record<string, unknown>;
        effective_json: Record<string, unknown>;
        source_identity: { revision: string; tree: string };
        metadata: {
            static_components: Array<{ component_key: string }>;
            dynamic_templates: Array<{ component_key: string }>;
            external_services: Array<{ logical_id: string; provider: string | null; state: string }>;
        };
    };
    deferred_preparation: string[];
    declared_expansions?: Array<{
        authority: string;
        child_model: string;
        child_mode: string;
        max_children: number;
        selection_rule: string;
        root: { params: Record<string, unknown> };
        child_static_params?: Record<string, unknown>;
        trigger: { param_overrides: Record<string, unknown> };
    }>;
    blockers: Array<{ reason: string }>;
}

const settingsRows = (value: unknown, prefix = ''): Array<[string, string]> => {
    if (isBmsBlobRef(value)) {
        return [[prefix, formatBmsBlobRefSummary(value)]];
    }
    if (value !== null && typeof value === 'object') {
        const entries = Object.entries(value);
        if (!entries.length) return [[prefix, Array.isArray(value) ? '(empty list)' : '(empty object)']];
        return entries.flatMap(([key, item]) => settingsRows(item, prefix ? `${prefix}.${key}` : key));
    }
    return [[prefix, value === undefined ? '—' : value === null ? 'None' : String(value)]];
};

function ExecutionPlanDetails({ preview }: { preview: ExecutionPlanPreview }) {
    const [showAll, setShowAll] = useState(false);
    const staticComponents = preview.plan?.metadata?.static_components ?? [];
    const dynamicTemplates = preview.plan?.metadata?.dynamic_templates ?? [];
    const externalServices = preview.plan?.metadata?.external_services ?? [];
    const deferredPreparation = preview.deferred_preparation ?? [];
    const blockers = preview.blockers ?? [];
    const requested = new Map(settingsRows(preview.plan?.requested_json ?? {}));
    const effective = new Map(settingsRows(preview.plan?.effective_json ?? {}));
    const keys = [...new Set([...requested.keys(), ...effective.keys()])].sort();
    const changed = keys.filter((key) => requested.get(key) !== effective.get(key));
    return (
        <section className='space-y-2.5 text-xs text-content-primary'>
            <p>
                <strong>{preview.request.model_id} / {preview.request.mode}</strong> → {formatExecutionTargetPoolLabel(preview.request.execution_target_id) ?? preview.request.execution_target_id ?? 'Local'}
            </p>
            <p>
                Selected components: {[...staticComponents, ...dynamicTemplates]
                    .map((row) => row.component_key)
                    .join(', ')}
            </p>
            {externalServices.map((service) => (
                <p key={service.logical_id}>
                    {service.logical_id}: {service.provider ?? 'No provider'} ({service.state})
                </p>
            ))}
            {deferredPreparation.length > 0 && (
                <p>
                    Input preparation remains required before execution: {deferredPreparation.join(', ')}. This preview does not contact an MSA provider.
                </p>
            )}
            {!preview.admissible && blockers.length === 0 && (
                <p role='alert' className='rounded-md border border-error/40 bg-error/10 px-2.5 py-1.5 text-error'>
                    The selected execution plan is incomplete and cannot be submitted.
                </p>
            )}
            {(preview.declared_expansions ?? []).map((expansion) => (
                <section key={expansion.authority} className='space-y-1.5 rounded-lg border border-border-primary bg-surface/60 p-3'>
                    <h4 className='font-semibold text-content-primary'>Automatic follow-on included in this approval</h4>
                    <p>
                        Up to {expansion.max_children} {expansion.child_model} / {expansion.child_mode} job: {expansion.selection_rule}.
                        Seed structures and fixed positions are derived from those exact results. No additional launch approval will be requested.
                    </p>
                    <details>
                        <summary className='cursor-pointer font-medium text-content-secondary'>
                            Review bound parent settings and follow-on overrides
                        </summary>
                        <div className='mt-2 overflow-x-auto'>
                            <Table>
                                <TableHeader>
                                    <TableRow>
                                        <TableHead>Setting</TableHead>
                                        <TableHead>Value</TableHead>
                                    </TableRow>
                                </TableHeader>
                                <TableBody>
                                    {settingsRows({
                                        parent: expansion.root.params,
                                        overrides: expansion.trigger.param_overrides,
                                        child_static_settings: expansion.child_static_params,
                                    }).map(([key, value]) => (
                                        <TableRow key={key}>
                                            <TableCell>{key}</TableCell>
                                            <TableCell>{value}</TableCell>
                                        </TableRow>
                                    ))}
                                </TableBody>
                            </Table>
                        </div>
                    </details>
                </section>
            ))}
            {blockers.map((blocker, index) => (
                <p role='alert' key={index} className='rounded-md border border-error/40 bg-error/10 px-2.5 py-1.5 text-error'>
                    {blocker.reason}
                </p>
            ))}
            <div className='flex items-center justify-between gap-2 pt-1'>
                <h4 className='font-semibold text-content-primary'>Compiled settings ({changed.length} additions or changes)</h4>
                <Button size='xs' variant='outline' onClick={() => setShowAll(!showAll)}>
                    {showAll ? 'Show changes only' : 'Show all settings'}
                </Button>
            </div>
            <div className='max-h-[40vh] overflow-auto rounded-lg border border-border-primary'>
                <Table className='break-words'>
                    <TableHeader>
                        <TableRow>
                            <TableHead>Setting</TableHead>
                            <TableHead>Requested</TableHead>
                            <TableHead>Effective</TableHead>
                        </TableRow>
                    </TableHeader>
                    <TableBody>
                        {(showAll ? keys : changed).map((key) => (
                            <TableRow key={key}>
                                <TableCell>{key}</TableCell>
                                <TableCell>{requested.get(key) ?? '—'}</TableCell>
                                <TableCell>{effective.get(key) ?? '—'}</TableCell>
                            </TableRow>
                        ))}
                    </TableBody>
                </Table>
            </div>
            <p className='text-content-muted'>Source: <code>{preview.plan.source_identity.revision}</code></p>
            <p className='text-content-muted'>Approval: <code className='break-all'>{preview.approval_digest}</code></p>
        </section>
    );
}

export function ExecutionPlanApproval({ preview, previews, finish }: {
    preview?: ExecutionPlanPreview;
    previews?: Record<string, ExecutionPlanPreview>;
    finish: (approved: boolean) => void;
}) {
    const plans = previews ? Object.entries(previews) : preview ? [['', preview] as const] : [];
    return (
        <Dialog open onOpenChange={(open) => { if (!open) finish(false); }}>
            <DialogContent className='max-w-3xl'>
                <DialogHeader>
                    <DialogTitle>Review remote execution plan</DialogTitle>
                </DialogHeader>
                <div className='mt-3 space-y-4'>
                    {plans.map(([id, plan]) => (
                        <section key={id} className='space-y-2'>
                            {id && <h3 className='text-sm font-semibold text-content-primary'>{id}</h3>}
                            <ExecutionPlanDetails preview={plan} />
                        </section>
                    ))}
                </div>
                <DialogFooter>
                    <Button variant='secondary' onClick={() => finish(false)}>Cancel</Button>
                    <Button
                        variant='primary'
                        disabled={!plans.length || plans.some(([, plan]) => !plan.admissible)}
                        onClick={() => finish(true)}
                    >
                        Approve and submit
                    </Button>
                </DialogFooter>
            </DialogContent>
        </Dialog>
    );
}

/** One explicit review for every existing browser submitJob caller. */
// eslint-disable-next-line react-refresh/only-export-components
export function reviewExecutionPlan(preview: ExecutionPlanPreview): Promise<boolean> {
    if (typeof document === 'undefined') return Promise.reject(new Error('Explicit execution-plan approval is required'));
    return new Promise((resolve) => {
        const host = document.createElement('div');
        document.body.appendChild(host);
        const root = createRoot(host);
        const finish = (approved: boolean) => {
            root.unmount();
            host.remove();
            resolve(approved);
        };
        root.render(<ExecutionPlanApproval preview={preview} finish={finish} />);
    });
}
