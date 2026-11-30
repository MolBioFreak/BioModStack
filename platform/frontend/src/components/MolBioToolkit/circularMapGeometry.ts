import type { MapSettings } from './mapSettings';

/**
 * Display-only post-processing of SeqViz's circular map. It re-draws feature arc paths as
 * configurable tracks against SeqViz's own backbone line, aligns and scales each inlined
 * feature label path + text to its remapped track, and toggles label groups. SeqViz is not
 * modified and sequence data is never read or written. Any unexpected path shape is left
 * exactly as SeqViz drew it.
 */

const SRC = 'data-map-src';
const OUT = 'data-map-out';
const TICK_BAND = 25;
const TRACK_OFFSET = 4;
const FRAME_TAG = /^[+\u2212-]\d$/;
const LABEL_RADIAL_RATIO = 0.82;
const LABEL_CHAR_WIDTH_RATIO = 0.62;
const LABEL_MIN_FONT_PX = 1.5;
const LABEL_MAX_FONT_PX = 15;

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

function remapCommands(cmds: Cmd[], cx: number, cy: number, remapRadius: (r: number) => number): string {
    const radiusOf = (x: number, y: number) => Math.hypot(x - cx, y - cy);
    const move = (x: number, y: number): [number, number] => {
        const r = radiusOf(x, y);
        if (r === 0) return [x, y];
        const scale = remapRadius(r) / r;
        return [cx + (x - cx) * scale, cy + (y - cy) * scale];
    };
    let d = '';
    cmds.forEach(([c, a]) => {
        if (c === 'M' || c === 'L') {
            const [x, y] = move(a[0], a[1]);
            d += `${c} ${x} ${y} `;
        } else if (c === 'A') {
            const [x, y] = move(a[5], a[6]);
            const r = remapRadius(radiusOf(a[5], a[6]));
            d += `A ${r} ${r} ${a[2]} ${a[3]} ${a[4]} ${x} ${y} `;
        } else {
            d += 'Z ';
        }
    });
    return d;
}

function computeArcAngle(cmds: Cmd[], cx: number, cy: number): number | null {
    const moveCmd = cmds.find(([c]) => c === 'M');
    const arcCmd = cmds.find(([c]) => c === 'A');
    if (!moveCmd || !arcCmd) return null;
    const v0x = moveCmd[1][0] - cx;
    const v0y = moveCmd[1][1] - cy;
    const v1x = arcCmd[1][5] - cx;
    const v1y = arcCmd[1][6] - cy;
    const len0 = Math.hypot(v0x, v0y);
    const len1 = Math.hypot(v1x, v1y);
    if (len0 === 0 || len1 === 0) return null;
    const cos = Math.min(1, Math.max(-1, (v0x * v1x + v0y * v1y) / (len0 * len1)));
    const chordAngle = Math.acos(cos);
    return arcCmd[1][3] === 1 ? (2 * Math.PI - chordAngle) : chordAngle;
}

/** Compute an inline feature label font size that scales with track thickness and fits within the arc. */
export function computeCircularFeatureLabelFontSize(
    thickness: number,
    arcLength: number,
    labelLength: number,
): number {
    const safeThickness = Math.max(1, Number.isFinite(thickness) ? thickness : 1);
    const radialTarget = Math.min(LABEL_MAX_FONT_PX, Math.max(LABEL_MIN_FONT_PX, safeThickness * LABEL_RADIAL_RATIO));
    if (labelLength <= 0 || !Number.isFinite(arcLength) || arcLength <= 0) {
        return radialTarget;
    }
    const usableArc = Math.max(0, arcLength - safeThickness * 0.9) * 0.92;
    if (usableArc <= 0) return LABEL_MIN_FONT_PX;
    const arcFitMax = usableArc / (labelLength * LABEL_CHAR_WIDTH_RATIO);
    return Math.max(LABEL_MIN_FONT_PX, Math.min(radialTarget, arcFitMax));
}

function findGuideNamePath(group: Element, annEl: Element, textPath: Element | null): Element | null {
    const href = textPath?.getAttribute('href') ?? textPath?.getAttribute('xlink:href') ?? '';
    const targetId = href.startsWith('#') ? href.slice(1) : '';
    const siblingPaths = Array.from(group.children).filter(child => child.tagName.toLowerCase() === 'path' && child !== annEl);
    if (targetId) {
        const exact = siblingPaths.find(p => p.getAttribute('id') === targetId);
        if (exact) return exact;
    }
    return siblingPaths.find(p => !p.classList.contains('la-vz-annotation')) ?? null;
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
        const outer = Math.max(4, innerEdge - track * step);
        const inner = Math.max(2, outer - thickness);
        const effectiveThickness = Math.max(1, outer - inner);
        const span = Math.max(item.rmax - item.rmin, 1);
        const remap = (r: number) => outer - (item.rmax - r) * (effectiveThickness / span);
        const d = remapCommands(item.cmds, cx, cy, remap);
        item.el.setAttribute('d', d);
        item.el.setAttribute(OUT, d);

        // Keep each inlined feature label centered along its remapped track and scaled to fit.
        const group = item.el.parentElement;
        if (!group || group.classList.contains('la-vz-circular-annotations')) return;
        const textPath = group.querySelector('textPath.la-vz-annotation-label, textPath');
        const namePath = findGuideNamePath(group, item.el, textPath);
        const mid = (outer + inner) / 2;
        let arcLength = 0;

        if (namePath) {
            const currentNameD = namePath.getAttribute('d') ?? '';
            const sourceNameD = namePath.getAttribute(OUT) === currentNameD && namePath.hasAttribute(SRC)
                ? namePath.getAttribute(SRC)!
                : currentNameD;
            const nameCmds = parsePath(sourceNameD);
            if (nameCmds) {
                namePath.setAttribute(SRC, sourceNameD);
                const remappedNameD = remapCommands(nameCmds, cx, cy, () => mid);
                namePath.setAttribute('d', remappedNameD);
                namePath.setAttribute(OUT, remappedNameD);
                const angle = computeArcAngle(nameCmds, cx, cy);
                if (angle !== null) {
                    arcLength = mid * angle;
                }
            }
        }

        if (textPath) {
            const labelText = (textPath.textContent ?? '').trim();
            const fontSize = computeCircularFeatureLabelFontSize(effectiveThickness, arcLength, labelText.length);
            const haloWidth = Math.max(0.4, Math.min(2.4, fontSize * 0.2));
            const fontSizeStr = fontSize.toFixed(2);
            const haloStr = `${haloWidth.toFixed(2)}px`;
            const textEl = textPath.parentElement?.tagName.toLowerCase() === 'text'
                ? textPath.parentElement
                : group.querySelector('text');
            if (textEl) {
                textEl.setAttribute('dy', '0');
                (textEl as SVGElement).style.strokeWidth = haloStr;
            }
            textPath.setAttribute('dominant-baseline', 'central');
            textPath.setAttribute('font-size', fontSizeStr);
            (textPath as SVGElement).style.fontSize = `${fontSizeStr}px`;
            (textPath as SVGElement).style.strokeWidth = haloStr;
        }
    });
}
