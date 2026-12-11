import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { ExecutionTargetPicker } from './ExecutionTargetPicker';
import { ModelDocumentationLinks } from './ModelDocumentationLinks';
import { nativeActionDefaults, type BC2ActionField, type BC2Actions } from '../lib/bindcraft2Lifecycle';
import { submitNativeBinderRequest } from '../lib/nativeBinderAuthoring';
import type { Job } from '../lib/api';
import { sanitizeDisplayValue } from '../lib/blobRefs';
import type { BC2CampaignPreview } from '../lib/bindcraft2AuthoringApi';
import type { BC2Request, BC2Section } from './BindCraft2Settings';

/** Shared typed native action fields, including explicit false/zero/empty values. */
export function BindCraft2ActionField({ name, field, value, onChange }: {
    name: string; field: BC2ActionField; value: unknown; onChange: (value: unknown) => void;
}) {
    if (field.type === 'array') {
        const rows = Array.isArray(value) ? value : [];
        return <fieldset className="space-y-2 rounded border p-3"><legend>{name}</legend>{rows.map((row, index) => <div key={index}>
            <BindCraft2ActionField name={`${name} ${index + 1}`} field={field.items ?? { type: 'string' }} value={row} onChange={next => onChange(rows.map((entry, i) => i === index ? next : entry))} />
            <button type="button" onClick={() => onChange(rows.filter((_, i) => i !== index))}>Remove {name} {index + 1}</button>
        </div>)}<button type="button" onClick={() => onChange([...rows, field.items?.type === 'object' ? {} : ''])}>Add {name}</button></fieldset>;
    }
    if (field.type === 'object') {
        const object = value && typeof value === 'object' ? value as Record<string, unknown> : {};
        return <fieldset className="space-y-2 rounded border p-3"><legend>{name}</legend>{Object.entries(field.properties ?? {}).map(([key, child]) =>
            <BindCraft2ActionField key={key} name={`${name} ${key}`} field={child} value={object[key]} onChange={next => onChange({ ...object, [key]: next })} />)}</fieldset>;
    }
    if (field.type === 'boolean') return <label className="flex gap-2"><input aria-label={name} type="checkbox" checked={value === true} onChange={event => onChange(event.target.checked)} />{name}</label>;
    if (field.enum) return <label>{name}<select aria-label={name} value={String(value ?? '')} onChange={event => onChange(event.target.value)}><option value="">Choose {name}</option>{field.enum.map(option => <option key={option}>{option}</option>)}</select></label>;
    const numeric = field.type === 'number' || field.type === 'integer';
    return <label className="block">{name}<input className="ml-2 rounded border p-2" aria-label={name} type={numeric ? 'number' : 'text'} step={field.type === 'integer' ? 1 : 'any'} value={value == null ? '' : String(value)} onChange={event => onChange(numeric && event.target.value !== '' ? Number(event.target.value) : event.target.value)} /></label>;
}

/** Receiving editor for native action drafts; never reinterpret them as campaigns. */
export function BindCraft2LifecycleDraft({ initialValues, onDraftChange, onSubmitRequest, onBack }: {
    initialValues: Record<string, UntypedApiValue>;
    onDraftChange?: (draft: Record<string, UntypedApiValue>) => void;
    onSubmitRequest?: (request: Partial<Job>, draft: Record<string, UntypedApiValue>) => ReturnType<typeof submitNativeBinderRequest>;
    onBack: () => void;
}) {
    const navigate = useNavigate();
    const [operation, setOperation] = useState(String(initialValues.mode));
    const [source, setSource] = useState(String(initialValues.bc2_source_job_id ?? ''));
    const [name, setName] = useState(String(initialValues.job_name ?? `BindCraft2 ${initialValues.mode}`));
    const [drafts, setDrafts] = useState<Record<string, Record<string, unknown>>>(() => ({ ...initialValues.bc2_action_drafts,
        [String(initialValues.mode)]: structuredClone(initialValues.bc2_action_options ?? {}) }));
    const [target, setTarget] = useState<string | null>(initialValues.execution_target_id ?? null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const discovery = useQuery<BC2Actions>({ queryKey: ['bindcraft2-native-actions'], queryFn: async () => {
        const response = await fetch('/api/models/bindcraft2/native-settings');
        if (!response.ok) throw new Error('Native action metadata unavailable');
        return (await response.json()).settings.native_actions;
    } });
    const descriptor = discovery.data?.[operation];
    const options = { ...(descriptor ? nativeActionDefaults(descriptor) : {}), ...drafts[operation] };
    const draft = { ...initialValues, model_id: 'bindcraft2', mode: operation, job_name: name, bc2_source_job_id: source,
        bc2_action_options: options, bc2_action_drafts: { ...drafts, [operation]: options }, execution_target_id: target };
    const serialized = JSON.stringify(draft);
    const reported = useRef('');
    useEffect(() => { if (reported.current !== serialized) { reported.current = serialized; onDraftChange?.(JSON.parse(serialized)); } }, [serialized, onDraftChange]);
    const request: Partial<Job> = { name, model_id: 'bindcraft2', mode: operation, execution_target_id: target,
        params: { bc2_source_job_id: source, bc2_action_options: options } };
    return <section aria-label="BindCraft2 lifecycle draft" className="space-y-4 rounded-xl border p-5" style={surface}>
        <button type="button" onClick={onBack}>Back to workflows</button><h2 className="text-xl font-semibold">BindCraft2 native action</h2>
        <p>Continue or review a snapshot of an existing campaign. The source Job remains unchanged; this is not a new generation campaign.</p>
        <label>Action name<input aria-label="Native action name" value={name} onChange={event => setName(event.target.value)} /></label>
        <label>Source campaign Job<input aria-label="Source campaign Job" value={source} onChange={event => setSource(event.target.value)} /></label>
        <label>Native operation<select aria-label="Native operation" value={operation} onChange={event => setOperation(event.target.value)}>
            {!discovery.data?.[operation] && <option value={operation}>{operation}</option>}{Object.keys(discovery.data ?? {}).map(key => <option key={key}>{key}</option>)}
        </select></label>
        {descriptor && Object.entries(descriptor.properties).map(([key, field]) => <BindCraft2ActionField key={`${operation}:${key}`} name={key} field={field} value={options[key]} onChange={value => setDrafts(previous => ({ ...previous, [operation]: { ...options, [key]: value } }))} />)}
        <ExecutionTargetPicker value={target} onChange={setTarget} disabled={busy} workflowRequest={request} />
        <button type="button" disabled={busy} onClick={async () => {
            setBusy(true); setError(null);
            try { const response = await (onSubmitRequest ? onSubmitRequest(request, draft) : submitNativeBinderRequest(request));
                navigate(response.data.return_uri ?? `/jobs/${encodeURIComponent(response.data.id)}`); }
            catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
            finally { setBusy(false); }
        }}>Run native operation</button>
        {(error || discovery.error) && <p role="alert">{error ?? discovery.error?.message}</p>}
    </section>;
}

interface BindCraft2CampaignProps {
    name: string;
    onNameChange: (name: string) => void;
    onBack: () => void;
    generatorChooser: ReactNode;
    roundSettings?: ReactNode;
    children: ReactNode;
    section?: BC2Section;
    onSectionChange?: (section: BC2Section) => void;
    requestedSettings: BC2Request;
    preview: BC2CampaignPreview | null;
    previewBusy: boolean;
    submitting: boolean;
    launchAvailable?: boolean;
    error?: string | null;
    onPreview: () => void;
    onLaunch: () => void;
    onOpenLibrary: () => void;
    onSaveCampaign?: () => void;
    inheritedSettings?: Record<string, unknown>;
    inheritedOrigins?: Record<string, string>;
    executionTarget: ReactNode;
    library: ReactNode;
}

const surface: CSSProperties = {
    background: 'var(--bg-secondary)',
    borderColor: 'var(--border-primary)',
    color: 'var(--text-primary)',
};
const inset: CSSProperties = {
    background: 'var(--surface-control)',
    borderColor: 'var(--border-primary)',
    color: 'var(--text-primary)',
};
const action: CSSProperties = {
    background: 'var(--accent-primary)',
    borderColor: 'var(--accent-primary)',
    color: 'var(--text-on-accent)',
};
const buttonClass = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border px-4 py-2 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 disabled:cursor-not-allowed disabled:opacity-50';

function shortValue(value: unknown, fallback = 'Inherited value unavailable'): string {
    if (value === undefined) return fallback;
    if (value === null) return 'Native automatic';
    if (Array.isArray(value)) return value.length ? value.map(String).join(' · ') : 'Explicit empty selection';
    if (typeof value === 'object') return 'Custom settings';
    return String(value);
}

function messageText(value: unknown): string {
    if (typeof value === 'string') return value;
    if (value && typeof value === 'object' && 'message' in value) return String(value.message);
    return JSON.stringify(value);
}

/** Campaign composition only. All scientific values and native resolution remain model-owned. */
export function BindCraft2Campaign({
    name, onNameChange, onBack, generatorChooser, children, requestedSettings,
    preview, previewBusy, submitting, launchAvailable, error, onPreview, onLaunch,
    onOpenLibrary, onSaveCampaign, inheritedSettings, inheritedOrigins, executionTarget, library, section, onSectionChange, roundSettings,
}: BindCraft2CampaignProps) {
    const display = { ...inheritedSettings, ...preview?.effective_settings, ...requestedSettings };
    const attempt = requestedSettings.max_trajectories;
    const missingAttempt = !(typeof attempt === 'number' && Number.isInteger(attempt) && attempt > 0);
    const focusAttempt = () => {
        onSectionChange?.('campaign');
        requestAnimationFrame(() => {
            const card = document.querySelector<HTMLElement>('[data-bc2-field="max_trajectories"]');
            for (let node: HTMLElement | null = card; node; node = node.parentElement) if (node instanceof HTMLDetailsElement) node.open = true;
            card?.scrollIntoView?.({ block: 'nearest' }); card?.querySelector<HTMLElement>('input,select')?.focus();
        });
    };
    const sources = Array.isArray(display.targets) ? display.targets : [];
    const targetNames = sources.map((target: unknown, index: number) => {
        if (target && typeof target === 'object' && 'name' in target && target.name) return String(target.name).split('/').pop()!;
        return `Target ${index + 1}`;
    });
    const modality = shortValue(display.modality);
    const messages = [...(preview?.warnings ?? []), ...(preview?.blockers ?? [])];
    return (
        <section aria-label="BindCraft2 campaign" className="min-w-0 space-y-5 [overflow-wrap:anywhere]">
            <header className="relative overflow-hidden rounded-2xl border p-5 sm:p-6" style={{
                ...surface,
                background: 'linear-gradient(125deg, color-mix(in srgb, var(--accent-primary) 12%, var(--bg-secondary)), var(--bg-secondary) 70%)',
            }}>
                <div className="absolute inset-y-0 left-0 w-1" style={{ background: 'var(--accent-primary)' }} />
                <div className="flex flex-wrap items-start justify-between gap-4">
                    <div className="min-w-0 space-y-2">
                        <button type="button" onClick={onBack} className="inline-flex items-center gap-2 rounded px-1 py-1 text-sm hover:underline" style={{ color: 'var(--text-secondary)' }}>
                            <span aria-hidden="true">←</span> Back to workflows
                        </button>
                        <div className="flex flex-wrap items-center gap-3">
                            <h2 className="text-2xl font-semibold tracking-tight">BindCraft2 campaign</h2>
                            <span className="rounded-full border px-3 py-1 text-xs font-medium" style={{ borderColor: 'var(--accent-primary)', color: 'var(--accent-primary)' }}>Binder design</span>
                        </div>
                        <p className="max-w-2xl text-sm leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
                            Prepare your targets, shape the binder and configure the native campaign. Structure selection and model settings stay together.
                        </p>
                    </div>
                    <button type="button" onClick={onOpenLibrary} className={buttonClass} style={inset}>Saved campaigns</button>
                </div>
                <ModelDocumentationLinks
                    topics={['bindcraft2', 'alphafold2', 'proteinmpnn']}
                    summary="BindCraft2 native campaign using AlphaFold2 structure feedback and ProteinMPNN sequence design."
                    compact
                    className="mt-4"
                />
                <details className="mt-4 rounded-xl border px-4 py-3" style={{ borderColor: 'var(--border-primary)', background: 'var(--bg-secondary)' }}>
                    <summary className="cursor-pointer text-sm font-medium">Change generation engine</summary>
                    <div className="mt-3">{generatorChooser}</div>
                </details>
            </header>

            <div className="grid min-w-0 items-start gap-5 xl:grid-cols-[minmax(0,1fr)_18rem]">
                <div className="min-w-0 space-y-4">
                    {onSectionChange && <nav aria-label="Campaign workspace sections" className="flex flex-wrap gap-2 rounded-xl border p-2" style={surface}>
                        {([['sources', 'Sources'], ['binder', 'Binder design'], ['campaign', 'Generation'], ['objectives', 'Objectives'], ['expert', 'Expert']] as const).map(([key, label]) =>
                            <button type="button" key={key} aria-pressed={section === key} onClick={() => onSectionChange(key)} className={`${buttonClass} flex-1`} style={section === key ? action : inset}>{label}</button>)}
                    </nav>}
                    {children}
                    {roundSettings}
                </div>
                <aside aria-label="Campaign review and launch" className="min-w-0 space-y-4 xl:sticky xl:top-5">
                    <section className="rounded-xl border p-4" style={surface}>
                        <h3 className="text-base font-semibold">Your campaign</h3>
                        <label className="mt-4 block text-sm font-medium">
                            Campaign name
                            <input aria-label="Draft name" value={name} onChange={event => onNameChange(event.currentTarget.value)}
                                className="mt-2 w-full min-w-0 rounded-lg border px-3 py-2 font-normal focus-visible:outline-2 focus-visible:outline-offset-2" style={inset} />
                        </label>
                        <dl className="mt-4 space-y-3 text-sm">
                            <div><dt style={{ color: 'var(--text-secondary)' }}>Binder modality</dt><dd className="mt-0.5 font-medium">{modality}</dd></div>
                            <div><dt style={{ color: 'var(--text-secondary)' }}>Targets</dt><dd className="mt-0.5 font-medium">{targetNames.length ? targetNames.join(' · ') : shortValue(display.target, 'Choose sources or a native target preset')}</dd></div>
                            {sources.map((source, index) => { const target = (source && typeof source === 'object' ? source : {}) as Record<string, unknown>; return <div key={index}><dt style={{ color: 'var(--text-secondary)' }}>{targetNames[index]} · binding site</dt><dd className="mt-0.5">Chains: {shortValue(target.chains, 'native selection')} · Hotspots: {shortValue(target.hotspots, 'not specified')}</dd></div>; })}
                            <div><dt style={{ color: 'var(--text-secondary)' }}>Binder lengths (residues)</dt><dd className="mt-0.5 font-medium">{shortValue(display.binder_lengths)}</dd></div>
                            <div className="grid grid-cols-2 gap-3">
                                <div><dt style={{ color: 'var(--text-secondary)' }}>Attempt budget</dt><dd className="mt-0.5 font-medium">{missingAttempt ? 'Required: explicit positive integer; no default' : shortValue(attempt)}</dd></div>
                                <div><dt style={{ color: 'var(--text-secondary)' }}>Retained designs</dt><dd className="mt-0.5 font-medium">{shortValue(display.number_of_final_designs)}</dd></div>
                            </div>
                        </dl>
                        {missingAttempt && <button type="button" onClick={focusAttempt} className="mt-3 text-sm underline">Set required attempt limit</button>}
                        <details className="mt-3 text-xs"><summary>Value sources</summary>
                            <p>Requested: explicit operator settings</p><pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(sanitizeDisplayValue(requestedSettings), null, 2)}</pre>
                            <p>Inherited: {inheritedSettings ? 'selected native profile' : 'Inherited value unavailable'}</p><pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(sanitizeDisplayValue({ values: inheritedSettings, origins: inheritedOrigins }), null, 2)}</pre>
                            <p>Current effective: {preview ? 'matching native preview' : 'not previewed'}</p>{preview && <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(sanitizeDisplayValue(preview.effective_settings), null, 2)}</pre>}
                        </details>
                        <p className="mt-4 text-xs leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{preview ? 'Showing the native compiler’s resolved settings.' : 'Preview resolves your choices against the native profiles.'}</p>
                    </section>

                    {launchAvailable === true && <section className="rounded-xl border p-4" style={surface}>
                        <h3 className="mb-3 text-base font-semibold">Execution</h3>
                        {executionTarget}
                    </section>}

                    <section className="space-y-3 rounded-xl border p-4" style={surface}>
                        <h3 className="text-base font-semibold">Review and launch</h3>
                        <button type="button" disabled={previewBusy} onClick={onPreview} className={`${buttonClass} w-full`} style={preview ? inset : action}>
                            {previewBusy ? 'Compiling native preview…' : 'Preview native campaign'}
                        </button>
                        {launchAvailable === true && <button type="button" disabled={submitting || !preview} onClick={onLaunch} className={`${buttonClass} w-full`} style={action}>
                            {submitting ? 'Submitting campaign…' : 'Launch BindCraft2 campaign'}
                        </button>}
                        <button type="button" onClick={onSaveCampaign ?? onOpenLibrary} className={`${buttonClass} w-full`} style={inset}>Save campaign draft</button>
                        {!preview && <p role="status" className="text-xs leading-relaxed" style={{ color: 'var(--text-secondary)' }}>Preview the current native settings before launch. Editing settings refreshes what needs to be previewed.</p>}
                        {launchAvailable === false && <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>Campaign execution is unavailable in this installation. You can still edit and save your settings.</p>}
                        {error && <p role="alert" className="rounded-lg border p-3 text-sm" style={{ color: 'var(--error)', borderColor: 'var(--error)' }}>{error}</p>}
                    </section>
                    <p className="px-1 text-xs leading-relaxed" style={{ color: 'var(--text-secondary)' }}>Native relaxation belongs to this campaign. Further selected-candidate operations are available from the results.</p>
                </aside>
            </div>

            {preview && <section aria-label="Compiled native campaign preview" className="min-w-0 space-y-3 rounded-xl border p-5" style={surface}>
                <h3 className="text-base font-semibold">Native campaign preview</h3>
                {preview.note && <p className="text-sm" style={{ color: 'var(--text-secondary)' }}>{preview.note}</p>}
                {messages.length > 0 && <ul className="list-disc space-y-1 pl-5 text-sm">{messages.map((message, index) => <li key={index}>{messageText(message)}</li>)}</ul>}
                <details className="rounded-lg border p-3" style={inset}>
                    <summary className="cursor-pointer text-sm font-medium">Full compiled configuration</summary>
                    <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap text-xs leading-relaxed">{JSON.stringify(sanitizeDisplayValue(preview.effective_settings), null, 2)}</pre>
                    <p className="mt-3 text-xs" style={{ color: 'var(--text-secondary)' }}>Configuration identity: <code>{preview.preview_digest}</code></p>
                </details>
            </section>}
            <details className="rounded-xl border px-4 py-3" style={surface}>
                <summary className="cursor-pointer text-sm font-medium">Requested native settings</summary>
                <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap text-xs leading-relaxed">{JSON.stringify(sanitizeDisplayValue(requestedSettings), null, 2)}</pre>
            </details>
            {library}
        </section>
    );
}
