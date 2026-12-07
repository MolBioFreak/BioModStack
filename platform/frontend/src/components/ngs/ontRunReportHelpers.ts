export const ONT_REPORT_IFRAME_CSP =
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'";

export function buildSandboxedReportHtml(rawHtml: string): string {
    const metaTag = `<meta http-equiv="Content-Security-Policy" content="${ONT_REPORT_IFRAME_CSP}" />`;
    if (/<head\b[^>]*>/i.test(rawHtml)) {
        return rawHtml.replace(/<head\b[^>]*>/i, (match) => `${match}
    ${metaTag}`);
    }
    if (/<html\b[^>]*>/i.test(rawHtml)) {
        return rawHtml.replace(/<html\b[^>]*>/i, (match) => `${match}
  <head>${metaTag}</head>`);
    }
    return `<!doctype html><html><head>${metaTag}</head><body>${rawHtml}</body></html>`;
}
