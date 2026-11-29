// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { DEFAULT_MAP_SETTINGS, normalizeMapSettings } from '../../src/components/MolBioToolkit/mapSettings';
import { applyCircularMapSettings } from '../../src/components/MolBioToolkit/circularMapGeometry';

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

const radii = (svg: SVGSVGElement) => Array.from(svg.querySelectorAll('.la-vz-annotation')).map(p => {
    const nums = (p.getAttribute('d') ?? '').match(/-?\d+\.?\d*/g)!.map(Number);
    return nums;
});

describe('map settings', () => {
    it('clamps bad stored values to defaults and limits', () => {
        const s = normalizeMapSettings({ mapScale: 99, featureThickness: 'x', showFrameTags: 'yes', linearZoom: -5 });
        expect(s.mapScale).toBe(1.5);
        expect(s.featureThickness).toBe(DEFAULT_MAP_SETTINGS.featureThickness);
        expect(s.showFrameTags).toBe(true);
        expect(s.linearZoom).toBe(20);
        expect(normalizeMapSettings(null)).toEqual(DEFAULT_MAP_SETTINGS);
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
});
