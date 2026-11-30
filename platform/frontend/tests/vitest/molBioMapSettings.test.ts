// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { DEFAULT_MAP_SETTINGS, MAP_SETTING_LIMITS, normalizeMapSettings } from '../../src/components/MolBioToolkit/mapSettings';
import { applyCircularMapSettings, computeCircularFeatureLabelFontSize } from '../../src/components/MolBioToolkit/circularMapGeometry';

const NS = 'http://www.w3.org/2000/svg';

function fixture(): SVGSVGElement {
    const svg = document.createElementNS(NS, 'svg') as SVGSVGElement;
    svg.innerHTML = `
      <g class="la-vz-circular-root"><g transform="rotate(0, 100, 100)">
        <path class="la-vz-index-line" d="M 100 -17.64 A 117.64 117.64 0 1 1 99.9 -17.64"/>
        <g class="la-vz-circular-annotations">
          <path class="la-vz-annotation" d="M 100 30 A 70 70 0 0 1 170 100 L 150 100 A 50 50 0 0 0 100 50 Z"/>
          <path class="la-vz-annotation" d="M 100 12 A 88 88 0 0 1 188 100 L 168 100 A 68 68 0 0 0 100 32 Z"/>
        </g>
        <g class="la-vz-circular-labels">
          <path class="la-vz-label-line" d="M0 0 L1 1"/><text class="la-vz-circular-label">+2</text>
          <path class="la-vz-label-line" d="M0 0 L1 1"/><text class="la-vz-circular-label">EcoRI</text>
        </g>
        <path class="la-vz-index-tick" d="M0 0 L1 1"/><text class="la-vz-index-tick-label">40</text>
      </g></g>`;
    return svg;
}

function seqVizInlinedLabelFixture(): SVGSVGElement {
    const svg = document.createElementNS(NS, 'svg') as SVGSVGElement;
    svg.innerHTML = `
      <g class="la-vz-circular-root"><g transform="rotate(0, 250, 250)">
        <path class="la-vz-index-line" d="M 250 16 A 234 234 0 1 1 249.9 16"/>
        <g class="la-vz-circular-annotations">
          <g id="la-vz-f0-annotation-circular" transform="rotate(0, 250, 250)">
            <path id="la-vz-f0-circular" fill="transparent" stroke="transparent" d="M 439 250 A 189 189, 0, 0, 0, 250 61 L 250 61 L 250 61 A 189 189, 0, 0, 1, 439 250 Z"/>
            <path class="f0 la-vz-annotation" d="M 453 250 A 203 203, 0, 0, 0, 250 47 L 250 61 A 189 189, 0, 0, 1, 439 250 Z"/>
            <text dy="-5.6" id="f0"><textPath class="la-vz-annotation-label" dominant-baseline="middle" font-size="12" startOffset="75%" xlink:href="#la-vz-f0-circular">lacIq</textPath></text>
          </g>
          <g id="la-vz-f1-annotation-circular" transform="rotate(90, 250, 250)">
            <path id="la-vz-f1-circular" fill="transparent" stroke="transparent" d="M 436 250 A 186 186, 0, 0, 0, 250 64 L 250 64 L 250 64 A 186 186, 0, 0, 1, 436 250 Z"/>
            <path class="f1 la-vz-annotation" d="M 436 250 A 186 186, 0, 0, 0, 250 64 L 250 78 A 172 172, 0, 0, 1, 422 250 Z"/>
            <text dy="-5.6" id="f1"><textPath class="la-vz-annotation-label" dominant-baseline="middle" font-size="12" startOffset="25%" xlink:href="#la-vz-f1-circular">bla</textPath></text>
          </g>
        </g>
      </g></g>`;
    return svg;
}

const radii = (svg: SVGSVGElement) => Array.from(svg.querySelectorAll('.la-vz-annotation')).map(p => {
    const nums = (p.getAttribute('d') ?? '').match(/-?\d+\.?\d*/g)!.map(Number);
    return nums;
});

const arcRadii = (el: Element) => Array.from((el.getAttribute('d') ?? '').matchAll(/A\s+([\d.]+)/g)).map(m => Number(m[1]));

describe('map settings', () => {
    it('clamps bad stored values to defaults and limits', () => {
        const s = normalizeMapSettings({ mapScale: 99, featureThickness: 'x', showFrameTags: 'yes', linearZoom: -5 });
        expect(s.mapScale).toBe(1.5);
        expect(s.featureThickness).toBe(DEFAULT_MAP_SETTINGS.featureThickness);
        expect(s.showFrameTags).toBe(true);
        expect(s.linearZoom).toBe(20);
        expect(normalizeMapSettings(null)).toEqual(DEFAULT_MAP_SETTINGS);
        expect(normalizeMapSettings({ featureThickness: 50 }).featureThickness).toBe(MAP_SETTING_LIMITS.featureThickness.max);
    });
});

describe('circular map geometry', () => {
    it('moves feature tracks inside the tick band, thinner, and is idempotent', () => {
        const svg = fixture();
        applyCircularMapSettings(svg, DEFAULT_MAP_SETTINGS);
        const first = svg.querySelector('.la-vz-annotation')!.getAttribute('d');
        applyCircularMapSettings(svg, DEFAULT_MAP_SETTINGS);
        expect(svg.querySelector('.la-vz-annotation')!.getAttribute('d')).toBe(first);
        for (const nums of radii(svg)) expect(nums.length).toBeGreaterThan(4);
        // A 3px setting re-derives from the original path, not the already-moved one.
        applyCircularMapSettings(svg, { ...DEFAULT_MAP_SETTINGS, featureThickness: 3 });
        expect(svg.querySelector('.la-vz-annotation')!.getAttribute('d')).not.toBe(first);
        applyCircularMapSettings(svg, DEFAULT_MAP_SETTINGS);
        expect(svg.querySelector('.la-vz-annotation')!.getAttribute('d')).toBe(first);
    });

    it('hides only frame tags, ticks on request, and scales the map', () => {
        const svg = fixture();
        applyCircularMapSettings(svg, { ...DEFAULT_MAP_SETTINGS, showFrameTags: false, showTickNumbers: false, mapScale: 0.8 });
        const labels = Array.from(svg.querySelectorAll('.la-vz-circular-label')) as SVGElement[];
        expect(labels[0].style.display).toBe('none');
        expect(labels[1].style.display).toBe('');
        expect((svg.querySelector('.la-vz-index-tick-label') as SVGElement).style.display).toBe('none');
        expect(svg.style.transform).toBe('scale(0.8)');
    });

    it('leaves an unparseable path exactly as SeqViz drew it', () => {
        const svg = fixture();
        const odd = svg.querySelector('.la-vz-annotation')!;
        odd.setAttribute('d', 'M 1 2 C 3 4 5 6 7 8');
        applyCircularMapSettings(svg, DEFAULT_MAP_SETTINGS);
        expect(odd.getAttribute('d')).toBe('M 1 2 C 3 4 5 6 7 8');
    });

    it('aligns inlined feature namePaths to remapped track centerlines and scales label font size with featureThickness', () => {
        const svg = seqVizInlinedLabelFixture();
        const f0NamePath = svg.querySelector('#la-vz-f0-circular')!;
        const f1NamePath = svg.querySelector('#la-vz-f1-circular')!;
        const f0Text = svg.querySelector('#la-vz-f0-annotation-circular text')!;
        const f0TextPath = svg.querySelector('#la-vz-f0-annotation-circular textPath') as SVGElement;
        const f1TextPath = svg.querySelector('#la-vz-f1-annotation-circular textPath') as SVGElement;

        // Default: lineRadius=234, TICK_BAND=25, TRACK_OFFSET=4 => innerEdge=205
        // Track 0 (thickness=5): outer=205, inner=200 => mid=202.5
        // Track 1 (spacing=2, step=7): outer=198, inner=193 => mid=195.5
        applyCircularMapSettings(svg, { ...DEFAULT_MAP_SETTINGS, featureThickness: 5, featureSpacing: 2 });
        expect(arcRadii(f0NamePath)[0]).toBeCloseTo(202.5, 2);
        expect(arcRadii(f1NamePath)[0]).toBeCloseTo(195.5, 2);
        expect(f0Text.getAttribute('dy')).toBe('0');
        expect(f0TextPath.getAttribute('dominant-baseline')).toBe('central');
        const fs5 = Number(f0TextPath.getAttribute('font-size'));
        expect(fs5).toBeCloseTo(4.1, 1);

        // Scaling featureThickness up to 14px moves track 1 and scales label font up proportionally.
        applyCircularMapSettings(svg, { ...DEFAULT_MAP_SETTINGS, featureThickness: 14, featureSpacing: 3 });
        expect(arcRadii(f0NamePath)[0]).toBeCloseTo(205 - 7, 2);
        expect(arcRadii(f1NamePath)[0]).toBeCloseTo(205 - 17 - 7, 2);
        const fs14 = Number(f0TextPath.getAttribute('font-size'));
        expect(fs14).toBeGreaterThan(fs5 * 2);
        expect(fs14).toBeCloseTo(11.48, 1);
        expect(Number(f1TextPath.getAttribute('font-size'))).toBeCloseTo(11.48, 1);

        // Hiding tick numbers shifts both arcs and label namePaths outward by 25px.
        applyCircularMapSettings(svg, { ...DEFAULT_MAP_SETTINGS, featureThickness: 10, featureSpacing: 2, showTickNumbers: false });
        expect(arcRadii(f0NamePath)[0]).toBeCloseTo(234 - 4 - 5, 2);
        const dAfterOnce = f0NamePath.getAttribute('d');
        applyCircularMapSettings(svg, { ...DEFAULT_MAP_SETTINGS, featureThickness: 10, featureSpacing: 2, showTickNumbers: false });
        expect(f0NamePath.getAttribute('d')).toBe(dAfterOnce);
    });

    it('clamps feature label font size by arc length so long names never spill past short arcs', () => {
        const unconstrained = computeCircularFeatureLabelFontSize(16, 400, 4);
        const constrained = computeCircularFeatureLabelFontSize(16, 80, 14);
        expect(unconstrained).toBeCloseTo(13.12, 2);
        expect(constrained).toBeLessThan(unconstrained);
        expect(constrained * 14 * 0.62).toBeLessThanOrEqual(80);
    });
});
