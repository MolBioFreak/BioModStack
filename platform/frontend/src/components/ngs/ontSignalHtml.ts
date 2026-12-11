const HEAD_SCAN_LIMIT = 65_536;
const META_CSP_PATTERN = /<meta\b[^>]*http-equiv\s*=\s*(?:"content-security-policy"|'content-security-policy'|content-security-policy)\b[^>]*>/gi;
const HEAD_OPEN_PATTERN = /<head\b[^>]*>/i;

function escapeHtmlAttribute(value: string): string {
    return value
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
}

/**
 * Wrap a governed native Bokeh HTML report in a single authoritative opaque-origin
 * sandbox CSP without parsing the multi-megabyte HTML body through DOMParser.
 *
 * Only the leading `<head>` preamble (up to `</head>`, capped at 64 KiB) is scanned
 * to strip any legacy intersecting CSP `<meta>` before inserting `csp`.
 */
export function secureOntSignalHtml(source: string, csp: string): Blob {
    const metaTag = `<meta http-equiv="Content-Security-Policy" content="${escapeHtmlAttribute(csp)}">`;
    const headSlice = source.slice(0, HEAD_SCAN_LIMIT);
    const headCloseIdx = headSlice.search(/<\/head>/i);
    if (headCloseIdx >= 0) {
        const prefix = source.slice(0, headCloseIdx).replace(META_CSP_PATTERN, '');
        const suffix = source.slice(headCloseIdx);
        const headOpen = HEAD_OPEN_PATTERN.exec(prefix);
        if (headOpen) {
            const insertAt = headOpen.index + headOpen[0].length;
            return new Blob(
                [prefix.slice(0, insertAt), metaTag, prefix.slice(insertAt), suffix],
                { type: 'text/html;charset=utf-8' },
            );
        }
        return new Blob([metaTag, prefix, suffix], { type: 'text/html;charset=utf-8' });
    }
    const prefix = headSlice.replace(META_CSP_PATTERN, '');
    const rest = source.slice(HEAD_SCAN_LIMIT);
    return new Blob([metaTag, prefix, rest], { type: 'text/html;charset=utf-8' });
}
