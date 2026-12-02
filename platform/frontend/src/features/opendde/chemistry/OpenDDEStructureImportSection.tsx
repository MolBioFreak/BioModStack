import { useState } from 'react';
import { FileBrowser } from '../../../components/FileBrowser';
import { convertStructureToOpenDDEJson, type StructureToOpenDDEJsonResponse } from '../../../lib/api';
import {
    addButtonClass,
    checkboxClass,
    checkboxLabelClass,
    detailsClass,
    hintClass,
    inputClass,
    labelClass,
    summaryClass,
} from './styles';

interface OpenDDEStructureImportSectionProps {
    onImportStructure: (result: StructureToOpenDDEJsonResponse) => void;
    disabled?: boolean;
}

export function OpenDDEStructureImportSection({
    onImportStructure,
    disabled = false,
}: OpenDDEStructureImportSectionProps) {
    const [filePath, setFilePath] = useState('');
    const [altlocMode, setAltlocMode] = useState<'first' | 'local_largest' | 'all' | 'custom'>('first');
    const [customAltloc, setCustomAltloc] = useState('A');
    const [assemblyId, setAssemblyId] = useState('');
    const [includeDiscontBonds, setIncludeDiscontBonds] = useState(false);
    const [showBrowser, setShowBrowser] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [status, setStatus] = useState<string | null>(null);

    const handleConvert = async () => {
        const trimmed = filePath.trim();
        if (!trimmed) {
            setError('Select or enter a managed PDB or mmCIF file path first.');
            return;
        }
        const altloc = altlocMode === 'custom' ? (customAltloc.trim() || 'first') : altlocMode;
        setBusy(true);
        setError(null);
        setStatus(null);
        try {
            const result = await convertStructureToOpenDDEJson({
                file_path: trimmed,
                altloc,
                assembly_id: assemblyId.trim() || null,
                include_discont_poly_poly_bonds: includeDiscontBonds,
            });
            onImportStructure(result);
            setStatus(`Imported ${result.entity_count} entities and ${result.covalent_bond_count} covalent bonds from ${trimmed}.`);
        } catch (err: unknown) {
            const resp = (err as { response?: { data?: { detail?: string } }; message?: string })?.response?.data?.detail;
            const msg = typeof resp === 'string' ? resp : (err as { message?: string })?.message || 'Structure-to-JSON conversion failed.';
            setError(msg);
        } finally {
            setBusy(false);
        }
    };

    return (
        <details className={detailsClass} data-opendde-section="structure-import">
            <summary className={summaryClass}>
                Import Structure (PDB / mmCIF) via OpenDDE All-Atom Converter
            </summary>
            <p className={hintClass}>
                Uses OpenDDE&apos;s native pdb_to_cif / cif_to_input_json parser to populate protein chains + PTMs, nucleic acids + CCD modifications, ligands/ions, and covalent bonds.
            </p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className={`${labelClass} sm:col-span-2`}>
                    Managed Structure Path (.pdb / .cif / .mmcif)
                    <div className="flex gap-2">
                        <input
                            aria-label="OpenDDE import structure path"
                            type="text"
                            placeholder="inputs/complex.cif"
                            className={inputClass}
                            value={filePath}
                            disabled={disabled || busy}
                            onChange={(e) => setFilePath(e.target.value)}
                        />
                        <button
                            type="button"
                            className={addButtonClass}
                            disabled={disabled || busy}
                            onClick={() => setShowBrowser(true)}
                        >
                            Browse / Upload
                        </button>
                    </div>
                </label>
                <label className={labelClass}>
                    Altloc Policy
                    <select
                        aria-label="OpenDDE import altloc"
                        className={inputClass}
                        value={altlocMode}
                        disabled={disabled || busy}
                        onChange={(e) => setAltlocMode(e.target.value as 'first' | 'local_largest' | 'all' | 'custom')}
                    >
                        <option value="first">first (default)</option>
                        <option value="local_largest">local_largest</option>
                        <option value="all">all</option>
                        <option value="custom">Specific altloc ID</option>
                    </select>
                </label>
                {altlocMode === 'custom' && (
                    <label className={labelClass}>
                        Altloc ID (single char)
                        <input
                            aria-label="OpenDDE import custom altloc"
                            type="text"
                            maxLength={1}
                            className={inputClass}
                            value={customAltloc}
                            disabled={disabled || busy}
                            onChange={(e) => setCustomAltloc(e.target.value)}
                        />
                    </label>
                )}
                <label className={labelClass}>
                    Biological Assembly ID (optional)
                    <input
                        aria-label="OpenDDE import assembly ID"
                        type="text"
                        placeholder="e.g. 1"
                        className={inputClass}
                        value={assemblyId}
                        disabled={disabled || busy}
                        onChange={(e) => setAssemblyId(e.target.value)}
                    />
                </label>
            </div>
            <label className={checkboxLabelClass}>
                <input
                    aria-label="OpenDDE import discontinuous polymer bonds"
                    type="checkbox"
                    className={checkboxClass}
                    checked={includeDiscontBonds}
                    disabled={disabled || busy}
                    onChange={(e) => setIncludeDiscontBonds(e.target.checked)}
                />
                <span>Include discontinuous polymer-polymer covalent bonds</span>
            </label>
            <div className="flex items-center gap-3">
                <button
                    type="button"
                    className={addButtonClass}
                    disabled={disabled || busy || !filePath.trim()}
                    onClick={handleConvert}
                >
                    {busy ? 'Converting structure...' : 'Import Structure into OpenDDE Entities'}
                </button>
            </div>
            {status && <p role="status" className="text-xs text-emerald-300">{status}</p>}
            {error && <p role="alert" className="text-xs text-red-300">{error}</p>}
            {showBrowser && (
                <FileBrowser
                    title="Select PDB or mmCIF Structure"
                    accept=".pdb,.ent,.cif,.mmcif"
                    onSelect={(selectedPath) => {
                        setFilePath(selectedPath);
                        setShowBrowser(false);
                    }}
                    onCancel={() => setShowBrowser(false)}
                />
            )}
        </details>
    );
}
