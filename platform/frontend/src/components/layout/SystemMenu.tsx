import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
    type BmsFeatureKey,
    DEFAULT_BMS_DEV_FEATURES,
    setBmsFeature as putBmsFeature,
    useBmsFeatures,
} from '../../runtime/installFeatures';
import { Button } from '../ui';

export interface SystemMenuProps {
    showDevFeatures: boolean;
    onSetShowDevFeatures: (enabled: boolean) => void;
}

export function SystemMenu({
    showDevFeatures,
    onSetShowDevFeatures,
}: SystemMenuProps) {
    const [isOpen, setIsOpen] = useState(false);
    const [loading, setLoading] = useState<string | null>(null);
    const [result, setResult] = useState<string | null>(null);
    const [featureAction, setFeatureAction] = useState<string | null>(null);
    const queryClient = useQueryClient();
    const bmsFeatures = useBmsFeatures();

    const runCleanup = async (days: 7 | 30) => {
        const label = `${days}d`;
        setLoading(label);
        setResult(null);
        try {
            const res = await fetch(`/api/system/cleanup-work?days=${days}`, {
                method: 'POST',
            });
            const data = await res.json();
            if (data.success) {
                setResult(`✓ ${data.message}: ${data.files_before - data.files_after} files removed`);
            } else {
                setResult(`✗ ${data.message}`);
            }
        } catch (error) {
            setResult(`✗ Error: ${error}`);
        } finally {
            setLoading(null);
        }
    };

    const setBmsFeature = async (feature: BmsFeatureKey, enabled: boolean) => {
        const label = `${feature}-${enabled ? 'add' : 'remove'}`;
        setFeatureAction(label);
        setResult(null);
        try {
            const features = await putBmsFeature(feature, enabled);
            queryClient.setQueryData(['bms-install-features'], (previous: unknown) => {
                const prev = previous && typeof previous === 'object' ? previous as Record<string, unknown> : null;
                const devFeatures = prev?.devFeatures && typeof prev.devFeatures === 'object'
                    ? prev.devFeatures
                    : { ...DEFAULT_BMS_DEV_FEATURES };
                const configuredFeatures = prev?.configuredFeatures && typeof prev.configuredFeatures === 'object'
                    ? prev.configuredFeatures
                    : { ...features };
                return {
                    ...(prev ?? {}),
                    features,
                    configuredFeatures,
                    devFeatures,
                };
            });
            setResult(`✓ ${feature} ${enabled ? 'added' : 'removed'}; restart required`);
        } catch (error) {
            setResult(`✗ Add-on update failed: ${error instanceof Error ? error.message : String(error)}`);
        } finally {
            setFeatureAction(null);
        }
    };

    const actionButtonClass = 'h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-700';

    return (
        <div className="relative">
            <button
                type="button"
                onClick={() => setIsOpen(!isOpen)}
                className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-semibold uppercase tracking-wider transition-all border bg-slate-800 text-slate-300 border-slate-700 hover:border-slate-500 hover:bg-slate-700/50"
            >
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 6V4m0 2a2 2 0 100 4m0-4a2 2 0 110 4m-6 8a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4m6 6v10m6-2a2 2 0 100-4m0 4a2 2 0 110-4m0 4v2m0-6V4" />
                </svg>
                System
            </button>

            {isOpen && (
                <>
                    {/* Backdrop */}
                    <div
                        className="fixed inset-0 z-40"
                        data-bms-drag-scroll-ignore="true"
                        onClick={() => setIsOpen(false)}
                    />

                    {/* Dropdown */}
                    <div
                        className="absolute right-0 top-full mt-2 w-80 max-w-[calc(100vw-1rem)] bg-slate-800 border border-slate-700 rounded-lg shadow-xl z-50 py-2"
                        data-bms-drag-scroll-ignore="true"
                    >
                        <div className="px-3 py-2 border-b border-slate-700">
                            <Link
                                to="/tools"
                                onClick={() => setIsOpen(false)}
                                className="flex items-center justify-between rounded-lg px-2 py-1.5 text-sm font-medium text-slate-200 hover:bg-slate-700 transition-colors"
                            >
                                <span>Installed tools</span>
                                <span className="text-xs text-slate-400">→</span>
                            </Link>
                        </div>

                        <div className="px-3 py-2 border-b border-slate-700 space-y-2">
                            <div className="flex items-center justify-between gap-3">
                                <p className="text-xs font-semibold text-slate-400 uppercase tracking-wider">BioXP</p>
                                <span className="text-[10px] text-slate-500">restart required</span>
                            </div>
                            <div className="flex items-center justify-between gap-2">
                                <Button
                                    variant="outline"
                                    size="xs"
                                    onClick={() => void setBmsFeature('bioxp', !bmsFeatures.bioxp)}
                                    disabled={featureAction === 'bioxp-add' || featureAction === 'bioxp-remove'}
                                    className={actionButtonClass}
                                >
                                    {bmsFeatures.bioxp ? 'Remove BioXP' : 'Add BioXP'}
                                </Button>
                            </div>
                            <label className="flex items-center justify-between gap-3 px-2 py-1.5 rounded-lg hover:bg-slate-700/40 transition-colors">
                                <span>
                                    <span className="block text-sm text-slate-300">Show BioXP Handler link</span>
                                    <span className="block text-[11px] text-slate-500">Navigation link only; does not enable BioXP</span>
                                </span>
                                <input
                                    type="checkbox"
                                    checked={showDevFeatures}
                                    onChange={(event) => onSetShowDevFeatures(event.target.checked)}
                                    className="h-4 w-4"
                                />
                            </label>
                        </div>

                        <div className="px-3 py-2 space-y-2">
                            <div>
                                <p className="text-xs font-semibold text-slate-400 uppercase tracking-wider">Maintenance</p>
                                <p className="text-[11px] text-slate-500">Nextflow work files</p>
                            </div>
                            <div className="grid grid-cols-2 gap-2">
                                <Button
                                    variant="outline"
                                    size="xs"
                                    onClick={() => void runCleanup(7)}
                                    disabled={loading !== null}
                                    className={actionButtonClass}
                                >
                                    {loading === '7d' ? 'Cleaning…' : 'Clean 7+ days'}
                                </Button>
                                <Button
                                    variant="outline"
                                    size="xs"
                                    onClick={() => void runCleanup(30)}
                                    disabled={loading !== null}
                                    className={actionButtonClass}
                                >
                                    {loading === '30d' ? 'Cleaning…' : 'Clean 30+ days'}
                                </Button>
                            </div>
                        </div>

                        {result && (
                            <div className="px-3 py-2 border-t border-slate-700">
                                <p className={`text-xs ${result.startsWith('✓') ? 'text-green-400' : 'text-red-400'}`}>
                                    {result}
                                </p>
                            </div>
                        )}
                    </div>
                </>
            )}
        </div>
    );
}
