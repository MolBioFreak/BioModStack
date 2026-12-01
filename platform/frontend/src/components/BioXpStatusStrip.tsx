import type { ReactNode } from 'react';
import type { BioXpOperatorDashboard } from '../lib/bioxpClient';
import { useBioXpUiLayout, type BioXpUiLayout } from '../lib/bioxpUiLayout';

export interface BioXpStatusStripProps {
    connected: boolean;
    data: BioXpOperatorDashboard | undefined;
    stale?: boolean;
    uiLayout?: BioXpUiLayout;
    connectedLabel?: string;
    motionControlsAvailable?: boolean | null;
    motionLabel?: string;
    observedAt?: string | null;
    hardwareFresh?: boolean | null;
    /** Time of the robot's last hardware reading; it is only refreshed by moves and explicit reads. */
    hardwareObservedAt?: string | null;
    ownershipLabel?: string;
    connectionControls?: ReactNode;
    connectionMessages?: ReactNode;
    /** Motion cell (Enable / Disable motion). */
    motion?: ReactNode;
    controllerControls?: ReactNode;
    restart?: ReactNode;
}

const ageText = (iso: string) => { const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000)); return s < 90 ? `${s} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`; };
const Led = ({ state }: { state: 'ok' | 'warn' | 'off' }) => <i className="bx-led" data-led={state} aria-hidden="true" />;
const axisBadgeLabel = (axis: string) => axis.toLowerCase() === 'door' ? 'D' : axis.toUpperCase();
const axisBadgeState = (reference: string): 'ok' | 'warn' | 'off' => {
    if (reference === 'referenced' || reference === 'homed') return 'ok';
    if (!reference || reference === 'unknown' || reference === 'not reported') return 'off';
    return 'warn';
};

/** A projection of existing observations, never an admission or polling owner. */
export function BioXpStatusStrip({ connected, data, stale = false, uiLayout: uiLayoutProp, connectedLabel, motionControlsAvailable = data?.motion.enabled, motionLabel, observedAt, hardwareFresh, hardwareObservedAt, ownershipLabel = 'Unavailable', connectionControls, connectionMessages, motion, controllerControls, restart }: BioXpStatusStripProps) {
    const contextLayout = useBioXpUiLayout();
    const uiLayout = uiLayoutProp ?? contextLayout;
    const isBeta = uiLayout === 'beta';
    const enclosureLabel = (value: boolean | null | undefined) => value === true ? 'Closed' : value === false ? 'Open' : '—';
    const references = data?.axes ?? [];
    const unreferenced = references.filter(axis => !['referenced', 'homed'].includes(axis.reference));
    const homing = !references.length ? 'not reported' : (unreferenced.length ? unreferenced : references).map(axis => `${axis.axis.toUpperCase()} ${axis.reference}`).join(' · ');
    const homingFullTitle = !references.length ? 'Homing not reported' : references.map(axis => `${axis.axis.toUpperCase()}: ${axis.reference}`).join(' · ');
    const reason = motionControlsAvailable === false ? data?.motion.reason ?? null : null;
    const hardware = hardwareFresh === true ? 'Hardware reading current' : hardwareObservedAt ? `Hardware read ${ageText(hardwareObservedAt)} ago · refreshed on the next move or deck-readiness refresh` : 'Hardware not read since connect · refreshed on the next move or deck-readiness refresh';
    const label = connectedLabel ?? (connected ? 'Connected' : 'Disconnected');
    return <section className={`bx-ui bx-status${isBeta ? ' bx-status-beta' : ''}`} aria-label="Robot state and recovery">
        <div className="bx-status-cell bx-connection"><Led state={label === 'Connected' ? 'ok' : connected ? 'warn' : 'off'} /><div><small>Robot</small><strong>{label}</strong></div><div className="bx-status-actions">{connectionControls}</div></div>
        {motion}
        <div className="bx-status-cell bx-controllers" aria-label="Controller preparation and recovery"><Led state={motionControlsAvailable === true ? 'ok' : motionControlsAvailable === false ? 'warn' : 'off'} /><div><small>Controllers</small><strong title={motionLabel}>{motionControlsAvailable === true ? 'Enabled' : motionControlsAvailable === false ? 'Blocked' : 'Unknown'}</strong></div>{reason && <span className="bx-why" title={reason}>{reason}</span>}<div className="bx-status-actions">{controllerControls}</div></div>
        {isBeta ? (
            <div className="bx-status-cell bx-homing-compact" title={homingFullTitle}>
                <Led state={!references.length ? 'off' : unreferenced.length ? 'warn' : 'ok'} />
                <div>
                    <small>Homing</small>
                    {references.length ? (
                        <div className="bx-homing-badges" aria-label="Axis homing states">
                            {references.map(axis => (
                                <span
                                    key={axis.axis}
                                    className="bx-homing-badge"
                                    data-axis={axis.axis}
                                    data-state={axisBadgeState(axis.reference)}
                                    title={`${axis.axis.toUpperCase()}: ${axis.reference}`}
                                >
                                    {axisBadgeLabel(axis.axis)}
                                </span>
                            ))}
                        </div>
                    ) : (
                        <span className="bx-homing-empty">not reported</span>
                    )}
                </div>
            </div>
        ) : (
            <div className="bx-status-cell"><Led state={!references.length ? 'off' : unreferenced.length ? 'warn' : 'ok'} /><div><small>Homing</small><strong>{homing}</strong></div></div>
        )}
        <div className="bx-status-cell bx-enclosure"><div><small>Door · Latch</small><strong>{enclosureLabel(data?.enclosure.door_closed)} · {enclosureLabel(data?.enclosure.latch_closed)}</strong></div></div>
        <div className={`bx-status-cell bx-report ${stale ? 'bx-warning' : ''}`} title={`${hardware} · ${ownershipLabel} · Snapshot ${data?.snapshot.freshness?.state ?? 'missing'} · Age ${data?.snapshot.freshness?.age_s ?? 'unknown'} s`}><Led state={hardwareFresh === true && !stale ? 'ok' : 'warn'} /><div><small>Last report</small><strong>{observedAt ? new Date(observedAt).toLocaleTimeString() : '—'}</strong><span className="bx-sr-only bx-hardware-age">{hardware}</span></div>{restart}</div>
        {connectionMessages && <div className="bx-status-messages">{connectionMessages}</div>}
    </section>;
}
