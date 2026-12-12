import { themeFont } from '../../../lib/themeFont';

export function resolveThemeColor(cssVarName: string, fallback: string): string {
    const value = getComputedStyle(document.documentElement).getPropertyValue(cssVarName).trim();
    return value || fallback;
}

export function ensureIgvThemeStyles(container: HTMLDivElement | null): void {
    const shadowRoot = container?.shadowRoot;
    if (!shadowRoot) return;
    if (shadowRoot.querySelector('style[data-bms-igv-theme="true"]')) return;

    const style = document.createElement('style');
    style.setAttribute('data-bms-igv-theme', 'true');
    style.textContent = `
      .igv-container {
        background-color: var(--bg-primary) !important;
        color: var(--text-primary) !important;
      }
      .igv-navbar,
      .igv-navbar-left-container,
      .igv-navbar-right-container,
      .igv-navbar-header,
      .igv-trackgear-container,
      .igv-current-genome,
      .igv-locus-size-group,
      .igv-search-container,
      .igv-ruler-div,
      .igv-ruler-shim,
      .igv-ruler-label,
      .igv-whole-genome-container,
      .igv-track-label,
      .igv-track-label-name,
      .igv-ruler-tooltip,
      .igv-cytoband-tooltip,
      .igv-viewport-message {
        color: var(--text-primary) !important;
      }
      .igv-ruler-div svg text,
      .igv-ruler-div text {
        fill: var(--text-primary) !important;
      }
      .igv-ruler-div,
      .igv-ruler-shim,
      .igv-ruler-shim * {
        color: var(--text-primary) !important;
      }
      .igv-menu-popup *,
      .igv-ui-popover *,
      .igv-ui-dropdown *,
      .igv-track-menu-category {
        color: var(--text-primary) !important;
      }
      .igv-navbar,
      .igv-menu-popup,
      .igv-ui-popover,
      .igv-ui-dropdown,
      .igv-ui-dropdown > div,
      .igv-ui-dropdown > div > div,
      .igv-menu-popup > div:not(:first-child) > div,
      .igv-track-label {
        background-color: var(--bg-secondary) !important;
        border-color: var(--border-primary) !important;
      }
      .igv-search-input,
      .igv-current-genome,
      .igv-locus-size-group {
        color: var(--text-primary) !important;
        background-color: var(--bg-primary) !important;
        border-color: var(--border-primary) !important;
      }
      .igv-search-input::placeholder {
        color: var(--text-secondary) !important;
        opacity: 1;
      }
      .igv-navbar-button,
      .igv-navbar-text-button,
      .igv-navbar-icon-button {
        color: var(--text-primary) !important;
        border-color: var(--border-primary) !important;
        background-color: var(--bg-tertiary) !important;
      }
      .igv-navbar-button:hover,
      .igv-navbar-text-button:hover,
      .igv-navbar-icon-button:hover {
        background-color: var(--card-hover) !important;
      }
      .igv-ruler-tooltip > div,
      .igv-cytoband-tooltip > div {
        color: var(--text-primary) !important;
        background-color: color-mix(in srgb, var(--bg-secondary) 96%, transparent) !important;
        border: 1px solid var(--border-primary) !important;
      }
      .igv-navbar-text-button-svg-inactive rect,
      #igv-save-svg-group rect,
      #igv-save-png-group rect {
        fill: var(--bg-tertiary) !important;
        stroke: var(--border-secondary) !important;
      }
      .igv-navbar-text-button-svg-inactive text,
      #igv-save-svg-group text,
      #igv-save-png-group text {
        fill: var(--text-primary) !important;
      }
      .igv-navbar-text-button-svg-hover rect,
      #igv-save-svg-group:hover rect,
      #igv-save-png-group:hover rect {
        fill: var(--card-hover) !important;
        stroke: var(--border-secondary) !important;
      }
      .igv-navbar-text-button-svg-hover text,
      #igv-save-svg-group:hover text,
      #igv-save-png-group:hover text {
        fill: var(--text-primary) !important;
      }
      .igv-viewport-message {
        background-color: color-mix(in srgb, var(--bg-secondary) 90%, transparent) !important;
      }
    `;
    shadowRoot.appendChild(style);
}

export function patchIgvRulerContrast(browser: UntypedApiValue): void {
    if (!browser || typeof browser.findTracks !== 'function') return;
    const tracks = browser.findTracks((track: UntypedApiValue) => {
        if (!track) return false;
        const type = String(track.type || track.config?.type || '').toLowerCase();
        const idOrName = String(track.id || track.name || '').toLowerCase();
        return type === 'ruler' || idOrName.includes('ruler');
    });
    if (!Array.isArray(tracks)) return;

    for (const track of tracks) {
        if (!track || track.__bmsRulerContrastPatched) continue;
        if (typeof track.doDraw !== 'function') continue;
        if (typeof track.height === 'number' && track.height < 56) {
            track.height = 56;
        }

        const originalDoDraw = track.doDraw.bind(track);
        track.doDraw = (args: UntypedApiValue) => {
            const context = args?.context;
            if (!context || typeof context.save !== 'function' || typeof context.restore !== 'function') {
                return originalDoDraw(args);
            }

            const textColor = resolveThemeColor('--text-primary', '#e5e7eb');
            const lineColor = resolveThemeColor('--border-secondary', textColor);
            const bodyFont = themeFont('sans');
            const originalFillText = typeof context.fillText === 'function'
                ? context.fillText.bind(context)
                : null;
            const originalStrokeText = typeof context.strokeText === 'function'
                ? context.strokeText.bind(context)
                : null;

            context.save();
            context.fillStyle = textColor;
            context.strokeStyle = lineColor;
            context.lineWidth = 1.1;
            context.font = `600 13px ${bodyFont}`;
            context.shadowColor = 'rgba(0, 0, 0, 0.5)';
            context.shadowBlur = 1;
            if (originalFillText) {
                context.fillText = (...drawArgs: UntypedApiValue[]) => {
                    context.fillStyle = textColor;
                    context.font = `600 13px ${bodyFont}`;
                    return originalFillText(...drawArgs);
                };
            }
            if (originalStrokeText) {
                context.strokeText = (...drawArgs: UntypedApiValue[]) => {
                    context.strokeStyle = 'rgba(0, 0, 0, 0.55)';
                    context.lineWidth = 1.2;
                    return originalStrokeText(...drawArgs);
                };
            }
            try {
                return originalDoDraw(args);
            } finally {
                if (originalFillText) {
                    context.fillText = originalFillText;
                }
                if (originalStrokeText) {
                    context.strokeText = originalStrokeText;
                }
                context.restore();
            }
        };
        track.__bmsRulerContrastPatched = true;
    }
}

