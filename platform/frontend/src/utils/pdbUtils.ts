/**
 * Structure Parsing Utilities (PDB & native mmCIF)
 * Extract chain information, sequences, residue numbering mappings, and model-aware structure slices.
 */

export type StructureFormat = 'pdb' | 'cif';

const AA3TO1: Record<string, string> = {
    ALA: 'A', ARG: 'R', ASN: 'N', ASP: 'D', CYS: 'C',
    GLN: 'Q', GLU: 'E', GLY: 'G', HIS: 'H', ILE: 'I',
    LEU: 'L', LYS: 'K', MET: 'M', PHE: 'F', PRO: 'P',
    SER: 'S', THR: 'T', TRP: 'W', TYR: 'Y', VAL: 'V',
    MSE: 'M', HYP: 'P', PYL: 'O', SEC: 'U',
};

const HEADER_PREFIXES = [
    'HEADER',
    'TITLE ',
    'COMPND',
    'SOURCE',
    'KEYWDS',
    'EXPDTA',
    'AUTHOR',
    'REMARK',
    'CRYST1',
    'ORIGX1',
    'ORIGX2',
    'ORIGX3',
    'SCALE1',
    'SCALE2',
    'SCALE3',
    'MTRIX1',
    'MTRIX2',
    'MTRIX3',
] as const;

const ATOMISH_PREFIXES = ['ATOM  ', 'HETATM', 'ANISOU'] as const;
const BODY_PREFIXES = [...ATOMISH_PREFIXES, 'TER'] as const;

export interface Residue {
    chainId: string;
    resNum: number;
    iCode?: string;
    resName: string;
    aa: string;
    seqIndex?: number;
    labelSeqId?: number;
    authAsymId?: string;
    labelAsymId?: string;
}

export interface Chain {
    id: string;
    name?: string;
    sequence: string;
    residues: Residue[];
    length: number;
}

export interface PDBModel {
    index: number;
    modelNumber: number;
    label: string;
    chains: Chain[];
    content: string;
}

export interface ParsedPDB {
    chains: Chain[];
    models: PDBModel[];
    title?: string;
    format?: StructureFormat;
    chainNames?: Record<string, string>;
}

export interface FormatResidueDisplayOptions {
    includeChain?: boolean;
    includeSeqIndex?: boolean | 'diff';
}

interface AltRank {
    rank: number;
    value: string;
}

interface ResidueEntry {
    residue: Residue;
    alt: AltRank;
}

function altIdRank(rawAlt: string | undefined): AltRank {
    const value = (rawAlt ?? '').trim();
    if (!value || value === '.' || value === '?') {
        return { rank: 0, value: '' };
    }
    if (value === 'A') {
        return { rank: 1, value: 'A' };
    }
    return { rank: 2, value };
}

function isBetterAlt(candidate: AltRank, existing: AltRank): boolean {
    if (candidate.rank !== existing.rank) {
        return candidate.rank < existing.rank;
    }
    if (candidate.rank === 2 && candidate.value !== existing.value) {
        return candidate.value < existing.value;
    }
    return false;
}

function compareICodes(a?: string, b?: string): number {
    const left = a || '';
    const right = b || '';
    if (left === right) return 0;
    return left < right ? -1 : 1;
}

function finalizeChains(
    chainMap: Map<string, Map<string, ResidueEntry>>,
    chainNames?: ReadonlyMap<string, string>,
): Chain[] {
    const chains: Chain[] = [];
    for (const [id, entryMap] of chainMap.entries()) {
        const residues = Array.from(entryMap.values(), (entry) => entry.residue);
        residues.sort((a, b) => {
            if (a.resNum !== b.resNum) return a.resNum - b.resNum;
            return compareICodes(a.iCode, b.iCode);
        });
        const indexedResidues = residues.map((residue, idx) => ({
            ...residue,
            seqIndex: idx + 1,
        }));
        const name = chainNames?.get(id)?.trim();
        chains.push({
            id,
            ...(name ? { name } : {}),
            sequence: indexedResidues.map((r) => r.aa).join(''),
            residues: indexedResidues,
            length: indexedResidues.length,
        });
    }
    chains.sort((a, b) => a.id.localeCompare(b.id));
    return chains;
}

const WATER_RESNAMES = new Set(['HOH', 'WAT', 'DOD', 'H2O']);

function normalizeChainDescription(raw: string | undefined): string | undefined {
    if (!raw) return undefined;
    const cleaned = raw.replace(/\s+/g, ' ').replace(/;+\s*$/, '').trim();
    if (!cleaned || cleaned === '.' || cleaned === '?' || cleaned.toLowerCase() === 'water') return undefined;
    return cleaned;
}

function extractPdbChainNames(lines: string[]): Map<string, string> {
    const chainNames = new Map<string, string>();
    const compndParts: string[] = [];
    const hetNames = new Map<string, string>();
    const hetChainResNames = new Map<string, string>();

    for (const rawLine of lines) {
        const line = rawLine.replace(/\r$/, '');
        if (line.startsWith('COMPND')) {
            const text = line.slice(10).trim();
            if (text) compndParts.push(text);
            continue;
        }
        if (line.startsWith('HETNAM')) {
            const hetId = line.slice(11, 14).trim().toUpperCase();
            const desc = line.slice(15).trim();
            if (hetId && desc && !WATER_RESNAMES.has(hetId)) {
                const prev = hetNames.get(hetId);
                hetNames.set(hetId, prev ? `${prev} ${desc}` : desc);
            }
            continue;
        }
        if (line.startsWith('HETATM')) {
            const resName = line.slice(17, 20).trim().toUpperCase();
            const chainId = line.slice(21, 22).trim();
            if (chainId && resName && !AA3TO1[resName] && !WATER_RESNAMES.has(resName) && !hetChainResNames.has(chainId)) {
                hetChainResNames.set(chainId, resName);
            }
        }
    }

    if (compndParts.length > 0) {
        const joined = compndParts.join(' ');
        const directives = joined.split(';');
        let currentMolecule = '';
        let currentChains: string[] = [];
        let lastKey = '';

        const flushMol = () => {
            const molecule = normalizeChainDescription(currentMolecule);
            if (molecule && currentChains.length > 0) {
                for (const cid of currentChains) {
                    if (cid && !chainNames.has(cid)) chainNames.set(cid, molecule);
                }
            }
            currentMolecule = '';
            currentChains = [];
            lastKey = '';
        };

        for (const rawDirective of directives) {
            const piece = rawDirective.trim();
            if (!piece) continue;
            const match = /^(MOL_ID|MOLECULE|CHAIN|FRAGMENT|SYNONYM|EC|ENGINEERED|MUTATION|BIOLOGICAL_UNIT|OTHER_DETAILS)\s*:\s*(.*)$/i.exec(piece);
            if (!match) {
                if (lastKey === 'MOLECULE') {
                    currentMolecule = currentMolecule ? `${currentMolecule}; ${piece}` : piece;
                }
                continue;
            }
            const key = match[1].toUpperCase();
            const value = match[2].trim();
            lastKey = key;
            if (key === 'MOL_ID') {
                flushMol();
                lastKey = key;
            } else if (key === 'MOLECULE') {
                currentMolecule = value;
            } else if (key === 'CHAIN') {
                const parsed = value
                    .split(',')
                    .map((token) => token.trim())
                    .filter((token) => Boolean(token) && token.toUpperCase() !== 'NULL');
                currentChains.push(...parsed);
            }
        }
        flushMol();
    }

    for (const [chainId, resName] of hetChainResNames.entries()) {
        if (chainNames.has(chainId)) continue;
        const desc = normalizeChainDescription(hetNames.get(resName));
        if (desc) chainNames.set(chainId, desc);
    }

    return chainNames;
}

function upsertChainResidue(
    chainMap: Map<string, Map<string, ResidueEntry>>,
    residue: Residue,
    alt: AltRank,
): void {
    let entryMap = chainMap.get(residue.chainId);
    if (!entryMap) {
        entryMap = new Map<string, ResidueEntry>();
        chainMap.set(residue.chainId, entryMap);
    }
    const internalKey = `${residue.resNum}|${residue.iCode || ''}`;
    const existing = entryMap.get(internalKey);
    if (!existing || isBetterAlt(alt, existing.alt)) {
        entryMap.set(internalKey, { residue, alt });
    }
}

function parseChainsFromLines(lines: string[], chainNames?: ReadonlyMap<string, string>): Chain[] {
    const chainMap = new Map<string, Map<string, ResidueEntry>>();

    for (const line of lines) {
        if (!line.startsWith('ATOM  ') && !line.startsWith('HETATM')) continue;

        const alt = altIdRank(line.slice(16, 17));
        const resName = line.slice(17, 20).trim().toUpperCase();
        const chainId = line.slice(21, 22).trim() || 'A';
        const resNum = Number.parseInt(line.slice(22, 26).trim(), 10);
        const iCode = line.slice(26, 27).trim() || undefined;
        const aa = AA3TO1[resName];

        if (!aa || !Number.isFinite(resNum)) continue;

        upsertChainResidue(
            chainMap,
            {
                chainId,
                resNum,
                iCode,
                resName,
                aa,
                authAsymId: chainId,
            },
            alt,
        );
    }

    return finalizeChains(chainMap, chainNames);
}

function buildModelContent(headerLines: string[], bodyLines: string[]): string {
    const merged = [...headerLines, ...bodyLines];
    if (merged.length === 0 || merged[merged.length - 1].trim() !== 'END') {
        merged.push('END');
    }
    return `${merged.join('\n')}\n`;
}

function createModel(
    index: number,
    modelNumber: number,
    headerLines: string[],
    bodyLines: string[],
    chainNames?: ReadonlyMap<string, string>,
): PDBModel | null {
    if (bodyLines.length === 0) return null;
    return {
        index,
        modelNumber,
        label: `Model ${modelNumber}`,
        chains: parseChainsFromLines(bodyLines, chainNames),
        content: buildModelContent(headerLines, bodyLines),
    };
}

export function parsePDB(pdbContent: string): ParsedPDB & { format: 'pdb' } {
    const lines = pdbContent.split(/\r?\n/);
    const chainNames = extractPdbChainNames(lines);
    const headerLines: string[] = [];
    const defaultBodyLines: string[] = [];
    const models: PDBModel[] = [];
    let title = '';

    let currentModelLines: string[] = [];
    let currentModelNumber: number | null = null;
    let insideModel = false;
    let modelIndex = 0;

    const pushCurrentModel = () => {
        if (!insideModel || currentModelNumber == null) return;
        const model = createModel(modelIndex, currentModelNumber, headerLines, currentModelLines, chainNames);
        if (model) {
            models.push(model);
        }
        currentModelLines = [];
        currentModelNumber = null;
        insideModel = false;
    };

    for (const rawLine of lines) {
        const line = rawLine.replace(/\r$/, '');

        if (!line) continue;

        if (line.startsWith('TITLE')) {
            title += `${line.slice(10).trim()} `;
        }

        if (line.startsWith('MODEL')) {
            pushCurrentModel();
            insideModel = true;
            modelIndex += 1;
            const parsedNumber = Number.parseInt(line.slice(10).trim(), 10);
            currentModelNumber = Number.isFinite(parsedNumber) ? parsedNumber : modelIndex;
            currentModelLines = [];
            continue;
        }

        if (line.startsWith('ENDMDL')) {
            pushCurrentModel();
            continue;
        }

        if (HEADER_PREFIXES.some((prefix) => line.startsWith(prefix))) {
            if (!insideModel) {
                headerLines.push(line);
            }
            continue;
        }

        if (BODY_PREFIXES.some((prefix) => line.startsWith(prefix))) {
            if (insideModel) {
                currentModelLines.push(line);
            } else {
                defaultBodyLines.push(line);
            }
        }
    }

    pushCurrentModel();

    if (models.length === 0) {
        const fallbackModel = createModel(1, 1, headerLines, defaultBodyLines, chainNames);
        if (fallbackModel) {
            models.push(fallbackModel);
        }
    }

    const chainNamesRecord = chainNames.size > 0 ? Object.fromEntries(chainNames.entries()) : undefined;
    return {
        chains: models[0]?.chains ?? [],
        models,
        title: title.trim() || undefined,
        format: 'pdb',
        ...(chainNamesRecord ? { chainNames: chainNamesRecord } : {}),
    };
}

interface CifToken {
    value: string;
    quoted: boolean;
}

function isWhitespaceChar(ch: string): boolean {
    return ch === ' ' || ch === '\t' || ch === '\r' || ch === '\n';
}

function tokenizeCifLine(line: string): CifToken[] {
    const tokens: CifToken[] = [];
    const len = line.length;
    let i = 0;

    while (i < len) {
        while (i < len && isWhitespaceChar(line[i])) i += 1;
        if (i >= len) break;

        const ch = line[i];
        if (ch === '#') break;

        if (ch === "'" || ch === '"') {
            const quote = ch;
            i += 1;
            const start = i;
            let end = len;
            while (i < len) {
                if (line[i] === quote && (i + 1 >= len || isWhitespaceChar(line[i + 1]))) {
                    end = i;
                    i += 1;
                    break;
                }
                i += 1;
            }
            tokens.push({ value: line.slice(start, end), quoted: true });
            continue;
        }

        const start = i;
        while (i < len && !isWhitespaceChar(line[i])) i += 1;
        tokens.push({ value: line.slice(start, i), quoted: false });
    }

    return tokens;
}

function formatCifToken(token: CifToken): string {
    const val = token.value;
    if (
        !token.quoted &&
        val.length > 0 &&
        !/[\s'"]/.test(val) &&
        !val.startsWith('_') &&
        !val.startsWith('#') &&
        !val.startsWith(';') &&
        !val.startsWith('$') &&
        !val.startsWith('[') &&
        !val.startsWith(']')
    ) {
        return val;
    }
    if (!val.includes("'")) return `'${val}'`;
    if (!val.includes('"')) return `"${val}"`;
    return `'${val.replace(/'/g, '')}'`;
}

function mmCifValue(value: string | undefined): string | undefined {
    if (value === undefined) return undefined;
    const trimmed = value.trim();
    if (!trimmed || trimmed === '.' || trimmed === '?') return undefined;
    return trimmed;
}

function normalizeCifTitle(raw: string | undefined): string | undefined {
    const cleaned = mmCifValue(raw);
    if (!cleaned) return undefined;
    const collapsed = cleaned.replace(/\s+/g, ' ').trim();
    return collapsed || undefined;
}

function extractStructTitle(lines: string[]): string | undefined {
    let inSemicolon = false;
    let seenDataBlock = false;

    for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (inSemicolon) {
            if (line.startsWith(';')) {
                inSemicolon = false;
            }
            continue;
        }
        if (line.startsWith(';')) {
            inSemicolon = true;
            continue;
        }

        const tokens = tokenizeCifLine(line);
        if (tokens.length === 0) continue;

        const first = tokens[0];
        if (!first.quoted && /^data_/i.test(first.value)) {
            if (seenDataBlock) break;
            seenDataBlock = true;
            continue;
        }

        if (!first.quoted && first.value === '_struct.title') {
            if (tokens.length >= 2) {
                return normalizeCifTitle(tokens[1].value);
            }
            for (let j = i + 1; j < lines.length; j += 1) {
                const nextLine = lines[j];
                if (nextLine.startsWith(';')) {
                    const parts: string[] = [nextLine.slice(1)];
                    for (let k = j + 1; k < lines.length; k += 1) {
                        if (lines[k].startsWith(';')) {
                            return normalizeCifTitle(parts.join(' '));
                        }
                        parts.push(lines[k]);
                    }
                    return normalizeCifTitle(parts.join(' '));
                }
                const nextTokens = tokenizeCifLine(nextLine);
                if (nextTokens.length === 0) continue;
                if (!nextTokens[0].quoted && (nextTokens[0].value.startsWith('_') || nextTokens[0].value === 'loop_' || /^data_/i.test(nextTokens[0].value))) {
                    return undefined;
                }
                return normalizeCifTitle(nextTokens[0].value);
            }
            return undefined;
        }

        if (!first.quoted && first.value === 'loop_') {
            const headers: string[] = [];
            let cursor = i + 1;
            while (cursor < lines.length) {
                const hTokens = tokenizeCifLine(lines[cursor]);
                if (hTokens.length === 0) {
                    cursor += 1;
                    continue;
                }
                if (!hTokens[0].quoted && hTokens[0].value.startsWith('_')) {
                    headers.push(hTokens[0].value);
                    cursor += 1;
                    continue;
                }
                break;
            }
            const titleCol = headers.indexOf('_struct.title');
            if (titleCol !== -1) {
                const rowTokens: CifToken[] = [];
                while (cursor < lines.length && rowTokens.length <= titleCol) {
                    const rLine = lines[cursor];
                    if (rLine.startsWith(';')) {
                        const parts: string[] = [rLine.slice(1)];
                        cursor += 1;
                        while (cursor < lines.length && !lines[cursor].startsWith(';')) {
                            parts.push(lines[cursor]);
                            cursor += 1;
                        }
                        rowTokens.push({ value: parts.join(' '), quoted: true });
                        cursor += 1;
                        continue;
                    }
                    const lineTokens = tokenizeCifLine(rLine);
                    if (lineTokens.length > 0 && !lineTokens[0].quoted && (lineTokens[0].value === 'loop_' || lineTokens[0].value.startsWith('_') || /^data_/i.test(lineTokens[0].value))) {
                        break;
                    }
                    rowTokens.push(...lineTokens);
                    cursor += 1;
                }
                if (rowTokens.length > titleCol) {
                    return normalizeCifTitle(rowTokens[titleCol].value);
                }
            }
            i = cursor - 1;
        }
    }

    return undefined;
}

function extractMmCifCategoryRows(lines: string[], categoryPrefix: string): Array<Record<string, string>> {
    const rows: Array<Record<string, string>> = [];
    const kvRow: Record<string, string> = {};
    let inSemicolon = false;
    let seenDataBlock = false;

    for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (inSemicolon) {
            if (line.startsWith(';')) inSemicolon = false;
            continue;
        }
        if (line.startsWith(';')) {
            inSemicolon = true;
            continue;
        }

        const tokens = tokenizeCifLine(line);
        if (tokens.length === 0) continue;

        const first = tokens[0];
        if (!first.quoted && /^data_/i.test(first.value)) {
            if (seenDataBlock) break;
            seenDataBlock = true;
            continue;
        }

        if (!first.quoted && first.value === 'loop_') {
            const headers: string[] = [];
            let cursor = i + 1;
            while (cursor < lines.length) {
                const hTokens = tokenizeCifLine(lines[cursor]);
                if (hTokens.length === 0) {
                    cursor += 1;
                    continue;
                }
                if (!hTokens[0].quoted && hTokens[0].value.startsWith('_')) {
                    headers.push(hTokens[0].value);
                    cursor += 1;
                    continue;
                }
                break;
            }
            const matchesCategory = headers.length > 0 && headers.every((h) => h.startsWith(categoryPrefix));
            if (matchesCategory) {
                const colNames = headers.map((h) => h.slice(categoryPrefix.length));
                const pending: CifToken[] = [];
                const flushRow = (rowTokens: CifToken[]) => {
                    const entry: Record<string, string> = {};
                    for (let c = 0; c < colNames.length; c += 1) {
                        const val = mmCifValue(rowTokens[c]?.value);
                        if (val !== undefined) entry[colNames[c]] = val;
                    }
                    if (Object.keys(entry).length > 0) rows.push(entry);
                };
                while (cursor < lines.length) {
                    const rLine = lines[cursor];
                    const trimmed = rLine.trim();
                    if (!trimmed) {
                        cursor += 1;
                        continue;
                    }
                    if (trimmed.startsWith('#')) {
                        break;
                    }
                    if (rLine.startsWith(';')) {
                        const parts: string[] = [rLine.slice(1)];
                        cursor += 1;
                        while (cursor < lines.length && !lines[cursor].startsWith(';')) {
                            parts.push(lines[cursor]);
                            cursor += 1;
                        }
                        pending.push({ value: parts.join(' '), quoted: true });
                        while (pending.length >= colNames.length) {
                            flushRow(pending.splice(0, colNames.length));
                        }
                        cursor += 1;
                        continue;
                    }
                    const rTokens = tokenizeCifLine(rLine);
                    if (rTokens.length === 0) {
                        cursor += 1;
                        continue;
                    }
                    const rFirst = rTokens[0];
                    if (!rFirst.quoted && (rFirst.value === 'loop_' || rFirst.value.startsWith('_') || /^data_/i.test(rFirst.value) || /^stop_/i.test(rFirst.value) || /^save_/i.test(rFirst.value))) {
                        break;
                    }
                    pending.push(...rTokens);
                    while (pending.length >= colNames.length) {
                        flushRow(pending.splice(0, colNames.length));
                    }
                    cursor += 1;
                }
            }
            i = cursor - 1;
            continue;
        }

        if (!first.quoted && first.value.startsWith(categoryPrefix)) {
            const colName = first.value.slice(categoryPrefix.length);
            if (tokens.length >= 2) {
                const val = mmCifValue(tokens[1].value);
                if (val !== undefined) kvRow[colName] = val;
                continue;
            }
            for (let j = i + 1; j < lines.length; j += 1) {
                const nextLine = lines[j];
                if (nextLine.startsWith(';')) {
                    const parts: string[] = [nextLine.slice(1)];
                    let k = j + 1;
                    while (k < lines.length && !lines[k].startsWith(';')) {
                        parts.push(lines[k]);
                        k += 1;
                    }
                    const val = mmCifValue(parts.join(' '));
                    if (val !== undefined) kvRow[colName] = val;
                    i = k;
                    break;
                }
                const nextTokens = tokenizeCifLine(nextLine);
                if (nextTokens.length === 0) continue;
                if (!nextTokens[0].quoted && (nextTokens[0].value.startsWith('_') || nextTokens[0].value === 'loop_' || /^data_/i.test(nextTokens[0].value))) {
                    i = j - 1;
                    break;
                }
                const val = mmCifValue(nextTokens[0].value);
                if (val !== undefined) kvRow[colName] = val;
                i = j;
                break;
            }
        }
    }

    if (Object.keys(kvRow).length > 0) rows.unshift(kvRow);
    return rows;
}

function extractMmCifNameCatalog(lines: string[]) {
    const entityDesc = new Map<string, string>();
    for (const row of extractMmCifCategoryRows(lines, '_entity.')) {
        const id = row.id;
        const desc = normalizeChainDescription(row.pdbx_description);
        if (id && desc && row.type?.toLowerCase() !== 'water') {
            entityDesc.set(id, desc);
        }
    }

    const nonpolyCompName = new Map<string, string>();
    for (const row of extractMmCifCategoryRows(lines, '_pdbx_entity_nonpoly.')) {
        const eid = row.entity_id;
        const compId = row.comp_id?.toUpperCase();
        const name = normalizeChainDescription(row.name) ?? (compId && !WATER_RESNAMES.has(compId) ? compId : undefined);
        if (eid && name && !entityDesc.has(eid)) {
            entityDesc.set(eid, name);
        }
        if (compId && name && !WATER_RESNAMES.has(compId) && !nonpolyCompName.has(compId)) {
            nonpolyCompName.set(compId, name);
        }
    }

    const chemCompName = new Map<string, string>();
    for (const row of extractMmCifCategoryRows(lines, '_chem_comp.')) {
        const compId = row.id?.toUpperCase();
        const name = normalizeChainDescription(row.name);
        if (compId && name && !WATER_RESNAMES.has(compId) && !chemCompName.has(compId)) {
            chemCompName.set(compId, name);
        }
    }

    const byAuthChain = new Map<string, string>();
    for (const row of extractMmCifCategoryRows(lines, '_entity_poly.')) {
        const eid = row.entity_id;
        const desc = eid ? entityDesc.get(eid) : undefined;
        if (!desc || !row.pdbx_strand_id) continue;
        for (const strand of row.pdbx_strand_id.split(',')) {
            const cid = strand.trim();
            if (cid && !byAuthChain.has(cid)) byAuthChain.set(cid, desc);
        }
    }

    const byLabelChain = new Map<string, string>();
    for (const row of extractMmCifCategoryRows(lines, '_struct_asym.')) {
        const asymId = row.id;
        const eid = row.entity_id;
        const desc = eid ? entityDesc.get(eid) : undefined;
        if (asymId && desc && !byLabelChain.has(asymId)) {
            byLabelChain.set(asymId, desc);
        }
    }

    return { entityDesc, nonpolyCompName, chemCompName, byAuthChain, byLabelChain };
}

export function parseMmCIF(cifContent: string): ParsedPDB & { format: 'cif' } {
    const lines = cifContent.split(/\r?\n/);
    const title = extractStructTitle(lines);
    const nameCatalog = extractMmCifNameCatalog(lines);

    let inSemicolon = false;
    let seenDataBlock = false;
    let hasDataHeader = false;

    for (let start = 0; start < lines.length; start += 1) {
        const startLine = lines[start];
        if (inSemicolon) {
            if (startLine.startsWith(';')) inSemicolon = false;
            continue;
        }
        if (startLine.startsWith(';')) {
            inSemicolon = true;
            continue;
        }

        const startTokens = tokenizeCifLine(startLine);
        if (startTokens.length === 0) continue;

        if (!startTokens[0].quoted && /^data_/i.test(startTokens[0].value)) {
            if (seenDataBlock) break;
            seenDataBlock = true;
            hasDataHeader = true;
            continue;
        }

        if (startTokens[0].quoted || startTokens[0].value !== 'loop_') continue;

        const headers: string[] = [];
        let cursor = start + 1;
        while (cursor < lines.length) {
            const headerLine = lines[cursor];
            const headerTokens = tokenizeCifLine(headerLine);
            if (headerTokens.length === 0) {
                cursor += 1;
                continue;
            }
            if (!headerTokens[0].quoted && headerTokens[0].value.startsWith('_')) {
                headers.push(headerTokens[0].value);
                cursor += 1;
                continue;
            }
            break;
        }

        if (headers.length === 0 || !headers.some((h) => h.startsWith('_atom_site.'))) {
            start = cursor - 1;
            continue;
        }

        const dataStartLine = cursor;
        const columnNames = headers.map((header) => header.slice('_atom_site.'.length));
        const numCols = columnNames.length;

        const colGroupPdb = columnNames.indexOf('group_PDB');
        const colLabelAltId = columnNames.indexOf('label_alt_id');
        const colLabelCompId = columnNames.indexOf('label_comp_id');
        const colAuthCompId = columnNames.indexOf('auth_comp_id');
        const colLabelAsymId = columnNames.indexOf('label_asym_id');
        const colAuthAsymId = columnNames.indexOf('auth_asym_id');
        const colLabelEntityId = columnNames.indexOf('label_entity_id');
        const colLabelSeqId = columnNames.indexOf('label_seq_id');
        const colAuthSeqId = columnNames.indexOf('auth_seq_id');
        const colInsCode = columnNames.indexOf('pdbx_PDB_ins_code');
        const colModelNum = columnNames.indexOf('pdbx_PDB_model_num');

        const modelChains = new Map<number, Map<string, Map<string, ResidueEntry>>>();
        const modelRawRows = new Map<number, string[]>();
        const resolvedChainNames = new Map<string, string>(nameCatalog.byAuthChain);

        const processAtomRow = (row: CifToken[], rawLineForRow: string | null) => {
            const rawModelNum = colModelNum >= 0 ? mmCifValue(row[colModelNum]?.value) : undefined;
            const parsedModel = rawModelNum !== undefined ? Number.parseInt(rawModelNum, 10) : 1;
            const modelNumber = Number.isFinite(parsedModel) ? parsedModel : 1;

            let rawRows = modelRawRows.get(modelNumber);
            if (!rawRows) {
                rawRows = [];
                modelRawRows.set(modelNumber, rawRows);
            }
            rawRows.push(rawLineForRow !== null ? rawLineForRow : row.map(formatCifToken).join(' '));

            let chainMap = modelChains.get(modelNumber);
            if (!chainMap) {
                chainMap = new Map<string, Map<string, ResidueEntry>>();
                modelChains.set(modelNumber, chainMap);
            }

            const group = colGroupPdb >= 0 ? (mmCifValue(row[colGroupPdb]?.value)?.toUpperCase() || 'ATOM') : 'ATOM';
            if (group !== 'ATOM' && group !== 'HETATM') return;

            const authAsymId = colAuthAsymId >= 0 ? mmCifValue(row[colAuthAsymId]?.value) : undefined;
            const labelAsymId = colLabelAsymId >= 0 ? mmCifValue(row[colLabelAsymId]?.value) : undefined;
            const labelEntityId = colLabelEntityId >= 0 ? mmCifValue(row[colLabelEntityId]?.value) : undefined;
            const chainId = authAsymId || labelAsymId || 'A';

            const authComp = colAuthCompId >= 0 ? mmCifValue(row[colAuthCompId]?.value)?.toUpperCase() : undefined;
            const labelComp = colLabelCompId >= 0 ? mmCifValue(row[colLabelCompId]?.value)?.toUpperCase() : undefined;
            const resName = (authComp && AA3TO1[authComp])
                ? authComp
                : (labelComp && AA3TO1[labelComp])
                    ? labelComp
                    : (authComp || labelComp);

            if (!resolvedChainNames.has(chainId)) {
                const candidate =
                    (labelEntityId ? nameCatalog.entityDesc.get(labelEntityId) : undefined)
                    ?? (authAsymId ? nameCatalog.byAuthChain.get(authAsymId) : undefined)
                    ?? (labelAsymId ? nameCatalog.byLabelChain.get(labelAsymId) : undefined)
                    ?? (group === 'HETATM' && resName && !WATER_RESNAMES.has(resName)
                        ? (nameCatalog.nonpolyCompName.get(resName) ?? nameCatalog.chemCompName.get(resName))
                        : undefined);
                if (candidate) resolvedChainNames.set(chainId, candidate);
            }

            if (!resName) return;
            const aa = AA3TO1[resName];
            if (!aa) return;

            const rawAuthSeq = colAuthSeqId >= 0 ? mmCifValue(row[colAuthSeqId]?.value) : undefined;
            const rawLabelSeq = colLabelSeqId >= 0 ? mmCifValue(row[colLabelSeqId]?.value) : undefined;
            const parsedLabelSeq = rawLabelSeq !== undefined ? Number.parseInt(rawLabelSeq, 10) : Number.NaN;
            const labelSeqId = Number.isFinite(parsedLabelSeq) ? parsedLabelSeq : undefined;
            const parsedAuthSeq = rawAuthSeq !== undefined ? Number.parseInt(rawAuthSeq, 10) : Number.NaN;
            const resNum = Number.isFinite(parsedAuthSeq) ? parsedAuthSeq : (labelSeqId ?? Number.NaN);
            if (!Number.isFinite(resNum)) return;

            const iCode = colInsCode >= 0 ? mmCifValue(row[colInsCode]?.value) : undefined;
            const alt = altIdRank(colLabelAltId >= 0 ? row[colLabelAltId]?.value : undefined);

            upsertChainResidue(
                chainMap,
                {
                    chainId,
                    resNum,
                    iCode,
                    resName,
                    aa,
                    labelSeqId,
                    authAsymId,
                    labelAsymId,
                },
                alt,
            );
        };

        let pending: CifToken[] = [];
        let dataEndLine = cursor;
        for (; cursor < lines.length; cursor += 1) {
            const rawLine = lines[cursor];
            const trimmed = rawLine.trim();
            if (!trimmed || trimmed.startsWith('#')) {
                if (pending.length > 0) {
                    dataEndLine = cursor;
                    break;
                }
                if (trimmed.startsWith('#')) {
                    dataEndLine = cursor;
                    break;
                }
                dataEndLine = cursor + 1;
                continue;
            }

            if (rawLine.startsWith(';')) {
                const parts: string[] = [rawLine.slice(1)];
                cursor += 1;
                while (cursor < lines.length && !lines[cursor].startsWith(';')) {
                    parts.push(lines[cursor]);
                    cursor += 1;
                }
                pending.push({ value: parts.join('\n'), quoted: true });
                while (pending.length >= numCols) {
                    processAtomRow(pending.splice(0, numCols), null);
                }
                dataEndLine = cursor + 1;
                continue;
            }

            const lineTokens = tokenizeCifLine(rawLine);
            if (lineTokens.length === 0) {
                dataEndLine = cursor + 1;
                continue;
            }

            const first = lineTokens[0];
            if (!first.quoted && (first.value === 'loop_' || first.value.startsWith('_') || /^data_/i.test(first.value) || /^stop_/i.test(first.value) || /^save_/i.test(first.value))) {
                dataEndLine = cursor;
                break;
            }

            if (pending.length === 0 && lineTokens.length === numCols) {
                processAtomRow(lineTokens, rawLine);
            } else {
                pending.push(...lineTokens);
                while (pending.length >= numCols) {
                    processAtomRow(pending.splice(0, numCols), null);
                }
            }
            dataEndLine = cursor + 1;
        }

        if (modelRawRows.size === 0) {
            return { chains: [], models: [], title, format: 'cif' };
        }

        const prefixLines = lines.slice(0, dataStartLine);
        const suffixLines = lines.slice(dataEndLine);
        const orderedModelNumbers = Array.from(modelRawRows.keys()).sort((a, b) => a - b);

        for (const [asymId, desc] of nameCatalog.byLabelChain.entries()) {
            if (!resolvedChainNames.has(asymId)) resolvedChainNames.set(asymId, desc);
        }

        const models: PDBModel[] = orderedModelNumbers.map((modelNumber, idx) => {
            const rows = modelRawRows.get(modelNumber) ?? [];
            const headerPrefix = hasDataHeader ? prefixLines : [`data_model_${modelNumber}`, ...prefixLines];
            const merged = [...headerPrefix, ...rows, ...suffixLines];
            const content = `${merged.join('\n').replace(/\n+$/, '')}\n`;
            const chains = finalizeChains(modelChains.get(modelNumber) ?? new Map(), resolvedChainNames);
            return {
                index: idx + 1,
                modelNumber,
                label: `Model ${modelNumber}`,
                chains,
                content,
            };
        });

        const chainNamesRecord = resolvedChainNames.size > 0 ? Object.fromEntries(resolvedChainNames.entries()) : undefined;
        return {
            chains: models[0]?.chains ?? [],
            models,
            title,
            format: 'cif',
            ...(chainNamesRecord ? { chainNames: chainNamesRecord } : {}),
        };
    }

    return { chains: [], models: [], title, format: 'cif' };
}

export function detectStructureFormat(content: string, filenameOrHint?: string | null): StructureFormat {
    if (/(?:^|\r?\n)\s*_atom_site\./.test(content)) {
        return 'cif';
    }
    if (/^\s*data_\S+/m.test(content) && /^\s*loop_\s*$/m.test(content)) {
        return 'cif';
    }
    if (/(?:^|\r?\n)(?:ATOM  |HETATM|HEADER|CRYST1|MODEL )/.test(content)) {
        return 'pdb';
    }

    const hint = String(filenameOrHint || '').trim().toLowerCase();
    if (hint) {
        if (hint === 'cif' || hint === 'mmcif' || hint.includes('chemical/x-mmcif') || hint.includes('chemical/x-cif')) {
            return 'cif';
        }
        const queryMatch = hint.match(/(?:^|[?&])format=([^&#]+)/);
        if (queryMatch) {
            const fmt = queryMatch[1].trim().toLowerCase();
            if (fmt === 'cif' || fmt === 'mmcif') return 'cif';
            if (fmt === 'pdb') return 'pdb';
        }
        const pathOnly = hint.split(/[?#]/, 1)[0];
        if (pathOnly.endsWith('.cif') || pathOnly.endsWith('.mmcif')) {
            return 'cif';
        }
    }

    return 'pdb';
}

export function parseStructureContent(
    content: string,
    filenameOrHint?: string | null,
): ParsedPDB & { format: StructureFormat } {
    const format = detectStructureFormat(content, filenameOrHint);
    return format === 'cif' ? parseMmCIF(content) : parsePDB(content);
}

export async function parseStructureFile(file: File): Promise<ParsedPDB & { format: StructureFormat }> {
    const content = await file.text();
    return parseStructureContent(content, file.name || file.type || undefined);
}

export async function parsePDBFile(file: File): Promise<ParsedPDB & { format: StructureFormat }> {
    return parseStructureFile(file);
}

export function getModelByNumber(parsed: ParsedPDB, modelNumber?: number | null): PDBModel | null {
    if (!parsed.models.length) return null;
    if (modelNumber == null) return parsed.models[0];
    return parsed.models.find((model) => model.modelNumber === modelNumber) ?? parsed.models[0];
}

export function residueKey(residue: Pick<Residue, 'chainId' | 'resNum' | 'iCode'>): string {
    return `${residue.chainId}${residue.resNum}${residue.iCode || ''}`;
}

export function findResidueByAuthorNumber(
    chain: Chain,
    resNum: number,
    iCode?: string,
): Residue | undefined {
    if (!Number.isFinite(resNum)) return undefined;
    const normalizedICode = mmCifValue(iCode) ?? '';
    return chain.residues.find(
        (r) => r.resNum === resNum && (r.iCode || '') === normalizedICode,
    );
}

export function findResidueBySeqIndex(chain: Chain, seqIndex: number): Residue | undefined {
    if (!Number.isInteger(seqIndex) || seqIndex < 1) return undefined;
    const direct = chain.residues[seqIndex - 1];
    if (direct && (direct.seqIndex ?? seqIndex) === seqIndex) {
        return direct;
    }
    return chain.residues.find((r, idx) => (r.seqIndex ?? idx + 1) === seqIndex);
}

export function formatResidueDisplay(
    residue: Pick<Residue, 'chainId' | 'resNum' | 'iCode' | 'aa' | 'seqIndex'>,
    options: FormatResidueDisplayOptions = {},
): string {
    const { includeChain = false, includeSeqIndex = 'diff' } = options;
    const authLabel = `${residue.aa}${residue.resNum}${residue.iCode || ''}`;
    const base = includeChain ? `${residue.chainId}:${authLabel}` : authLabel;
    const showSeq =
        residue.seqIndex !== undefined &&
        (includeSeqIndex === true ||
            (includeSeqIndex === 'diff' &&
                (residue.seqIndex !== residue.resNum || Boolean(residue.iCode))));
    return showSeq ? `${base} (seq ${residue.seqIndex})` : base;
}

export function formatSelectedResidues(residues: Residue[]): string {
    return residues.map((r) => residueKey(r)).join(',');
}

export function parseResidueString(str: string): Array<{ chain: string; resNum: number; iCode?: string }> {
    const results: Array<{ chain: string; resNum: number; iCode?: string }> = [];
    const parts = str.split(',').map((s) => s.trim()).filter(Boolean);

    for (const part of parts) {
        const colonMatch = part.match(/^([^:\s]+):(-?\d+)([A-Za-z]?)$/);
        if (colonMatch) {
            results.push({
                chain: colonMatch[1],
                resNum: Number.parseInt(colonMatch[2], 10),
                iCode: colonMatch[3] || undefined,
            });
            continue;
        }
        const match = part.match(/^([A-Za-z]+)(-?\d+)([A-Za-z]?)$/);
        if (!match) continue;
        results.push({
            chain: match[1],
            resNum: Number.parseInt(match[2], 10),
            iCode: match[3] || undefined,
        });
    }

    return results;
}
