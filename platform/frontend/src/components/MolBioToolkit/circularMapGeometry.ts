import type { MapSettings } from './mapSettings';

/**
 * Display-only post-processing of SeqViz's circular map. It re-draws feature arc paths as thin
 * tracks against SeqViz's own backbone line and toggles label groups. SeqViz is not modified and
 * sequence data is never read or written. Any unexpected path shape is left exactly as SeqViz drew it.
 */

const SRC = 'data-map-src';
const OUT = 'data-map-out';
const TICK_BAND = 25;
const TRACK_OFFSET = 4;
const FRAME_TAG = /^[+\u2212-]\d$/;

type Cmd = [string, number[]];

const ARITY: Record<string, number> = { M: 2, L: 2, A: 7, Z: 0 };

function parsePath(d: string): Cmd[] | null {
    const tokens = d.match(/[A-Za-z]|-?\d*\.?\d+(?:e[-+]?\d+)?/gi);
    if (!tokens) return null;
    const out: Cmd[] = [];
    let i = 0;
    while (i < tokens.length) {
        const letter = tokens[i++];
        const n = ARITY[letter];
        if (n === undefined) return null;
        const args = tokens.slice(i, i + n).map(Number);
        if (args.length !== n || args.some(v => !Number.isFinite(v))) return null;
        out.push([letter, args]);
        i += n;
    }
    return out.length > 0 ? out : null;
}

function circleCenter(svg: SVGSVGElement): { cx: number; cy: number } | null {
    const rotated = svg.querySelector('.la-vz-circular-root [transform*="rotate"]');
    const match = rotated?.getAttribute('transform')?.match(/rotate\(([-\d.]+)[ ,]+([-\d.]+)[ ,]+([-\d.]+)\)/);
    if (!match) return null;
    const cx = Number(match[2]);
    const cy = Number(match[3]);
    return Number.isFinite(cx) && Number.isFinite(cy) ? { cx, cy } : null;
}

function setHidden(element: Element, hidden: boolean) {
    (element as SVGElement).style.display = hidden ? 'none' : '';
}

export function applyCircularMapSettings(svg: SVGSVGElement, settings: MapSettings): void {
    const center = circleCenter(svg);
    const line = svg.querySelector('path.la-vz-index-line');
    const lineRadius = Number(line?.getAttribute('d')?.match(/A\s*([\d.]+)/)?.[1]);

    // Toggles that need no geometry.
    svg.querySelectorAll('.la-vz-index-tick, .la-vz-index-tick-label').forEach(el => setHidden(el, !settings.showTickNumbers));
    const labelGroup = svg.querySelector('.la-vz-circular-labels');
    if (labelGroup) {
        const labels = Array.from(labelGroup.querySelectorAll('.la-vz-circular-label'));
        const lines = Array.from(labelGroup.querySelectorAll('.la-vz-label-line'));
        labels.forEach((label, index) => {
            if (!FRAME_TAG.test((label.textContent ?? '').trim())) return;
            setHidden(label, !settings.showFrameTags);
            if (lines.length === labels.length) setHidden(lines[index], !settings.showFrameTags);
        });
    }

    svg.style.transformOrigin = 'center';
    svg.style.transform = settings.mapScale === 1 ? '' : `scale(${settings.mapScale})`;

    if (!center || !Number.isFinite(lineRadius)) return;
    const { cx, cy } = center;
    const radiusOf = (x: number, y: number) => Math.hypot(x - cx, y - cy);
    const thickness = settings.featureThickness;
    const step = thickness + settings.featureSpacing;

    // Features sit just inside the tick numbers, or just inside the line when numbers are hidden.
    const innerEdge = lineRadius - (settings.showTickNumbers ? TICK_BAND : 0) - TRACK_OFFSET;

    const items: { el: Element; cmds: Cmd[]; rmax: number; rmin: number }[] = [];
    svg.querySelectorAll('.la-vz-circular-annotations path.la-vz-annotation').forEach(el => {
        const current = el.getAttribute('d') ?? '';
        const source = el.getAttribute(OUT) === current && el.hasAttribute(SRC) ? el.getAttribute(SRC)! : current;
        const cmds = parsePath(source);
        if (!cmds) return;
        const radii: number[] = [];
        cmds.forEach(([c, a]) => {
            if (c === 'M' || c === 'L') radii.push(radiusOf(a[0], a[1]));
            if (c === 'A') radii.push(radiusOf(a[5], a[6]));
        });
        el.setAttribute(SRC, source);
        items.push({ el, cmds, rmax: Math.max(...radii), rmin: Math.min(...radii) });
    });

    const tracks = Array.from(new Set(items.map(item => Math.round(item.rmax)))).sort((a, b) => b - a);
    items.forEach(item => {
        const track = tracks.indexOf(Math.round(item.rmax));
        const outer = innerEdge - track * step;
        const span = Math.max(item.rmax - item.rmin, 1);
        const remap = (r: number) => outer - (item.rmax - r) * (thickness / span);
        const move = (x: number, y: number): [number, number] => {
            const r = radiusOf(x, y);
            if (r === 0) return [x, y];
            const scale = remap(r) / r;
            return [cx + (x - cx) * scale, cy + (y - cy) * scale];
        };
        let d = '';
        item.cmds.forEach(([c, a]) => {
            if (c === 'M' || c === 'L') {
                const [x, y] = move(a[0], a[1]);
                d += `${c} ${x} ${y} `;
            } else if (c === 'A') {
                const [x, y] = move(a[5], a[6]);
                const r = remap(radiusOf(a[5], a[6]));
                d += `A ${r} ${r} ${a[2]} ${a[3]} ${a[4]} ${x} ${y} `;
            } else {
                d += 'Z ';
            }
        });
        item.el.setAttribute('d', d);
        item.el.setAttribute(OUT, d);
    });
}
