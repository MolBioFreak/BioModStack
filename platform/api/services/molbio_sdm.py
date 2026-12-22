"""Site-Directed Mutagenesis (SDM) design engine (NEB Q5 back-to-back & QuikChange)."""
from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from pydantic import BaseModel, ConfigDict, Field

from services.assembly.feature_mapping import map_stored_features
from services.assembly.types import AssemblyError
from services.molbio_ops import IUPAC_BASES, clean_sequence, reverse_complement
from services.molbio_primers import (
    PrimerTmSettings,
    calculate_gc_percent,
    calculate_primer_tm_result,
)
from services.primer_thermo import (
    PrimerThermoPair,
    PrimerThermoPrimer,
    PrimerThermoRequest,
    PrimerThermoSettings,
    analyze_primer_thermo,
)
from services.restriction_catalog import (
    ACTIVE_CATALOG_PATH,
    ACTIVE_MANIFEST_PATH,
    CATALOG_SCHEMA_PATH,
    CatalogAuthority,
    CatalogUnavailable,
    RestrictionRecord,
)

# ---------------------------------------------------------------------------
# Genetic code & host codon usage tables (relative frequency per amino acid)
# ---------------------------------------------------------------------------

CODON_TABLE: Dict[str, str] = {
    "TTT": "F", "TTC": "F", "TTA": "L", "TTG": "L",
    "CTT": "L", "CTC": "L", "CTA": "L", "CTG": "L",
    "ATT": "I", "ATC": "I", "ATA": "I", "ATG": "M",
    "GTT": "V", "GTC": "V", "GTA": "V", "GTG": "V",
    "TCT": "S", "TCC": "S", "TCA": "S", "TCG": "S",
    "CCT": "P", "CCC": "P", "CCA": "P", "CCG": "P",
    "ACT": "T", "ACC": "T", "ACA": "T", "ACG": "T",
    "GCT": "A", "GCC": "A", "GCA": "A", "GCG": "A",
    "TAT": "Y", "TAC": "Y", "TAA": "*", "TAG": "*",
    "CAT": "H", "CAC": "H", "CAA": "Q", "CAG": "Q",
    "AAT": "N", "AAC": "N", "AAA": "K", "AAG": "K",
    "GAT": "D", "GAC": "D", "GAA": "E", "GAG": "E",
    "TGT": "C", "TGC": "C", "TGA": "*", "TGG": "W",
    "CGT": "R", "CGC": "R", "CGA": "R", "CGG": "R",
    "AGT": "S", "AGC": "S", "AGA": "R", "AGG": "R",
    "GGT": "G", "GGC": "G", "GGA": "G", "GGG": "G",
}

AA_TO_CODONS: Dict[str, List[str]] = {}
for _codon, _aa in CODON_TABLE.items():
    AA_TO_CODONS.setdefault(_aa, []).append(_codon)

HOST_CODON_FREQ: Dict[str, Dict[str, float]] = {
    "ecoli": {
        "TTT": 0.58, "TTC": 0.42, "TTA": 0.14, "TTG": 0.13,
        "CTT": 0.12, "CTC": 0.10, "CTA": 0.04, "CTG": 0.47,
        "ATT": 0.49, "ATC": 0.39, "ATA": 0.11, "ATG": 1.00,
        "GTT": 0.28, "GTC": 0.20, "GTA": 0.17, "GTG": 0.35,
        "TCT": 0.17, "TCC": 0.15, "TCA": 0.14, "TCG": 0.14,
        "AGT": 0.16, "AGC": 0.25,
        "CCT": 0.18, "CCC": 0.13, "CCA": 0.20, "CCG": 0.49,
        "ACT": 0.19, "ACC": 0.40, "ACA": 0.17, "ACG": 0.25,
        "GCT": 0.18, "GCC": 0.26, "GCA": 0.23, "GCG": 0.33,
        "TAT": 0.59, "TAC": 0.41, "TAA": 0.61, "TAG": 0.09, "TGA": 0.30,
        "CAT": 0.57, "CAC": 0.43, "CAA": 0.34, "CAG": 0.66,
        "AAT": 0.49, "AAC": 0.51, "AAA": 0.74, "AAG": 0.26,
        "GAT": 0.63, "GAC": 0.37, "GAA": 0.68, "GAG": 0.32,
        "TGT": 0.46, "TGC": 0.54, "TGG": 1.00,
        "CGT": 0.36, "CGC": 0.36, "CGA": 0.07, "CGG": 0.11, "AGA": 0.07, "AGG": 0.04,
        "GGT": 0.35, "GGC": 0.37, "GGA": 0.13, "GGG": 0.15,
    },
    "human": {
        "TTT": 0.46, "TTC": 0.54, "TTA": 0.08, "TTG": 0.13,
        "CTT": 0.13, "CTC": 0.20, "CTA": 0.07, "CTG": 0.40,
        "ATT": 0.36, "ATC": 0.47, "ATA": 0.17, "ATG": 1.00,
        "GTT": 0.18, "GTC": 0.24, "GTA": 0.12, "GTG": 0.46,
        "TCT": 0.19, "TCC": 0.22, "TCA": 0.15, "TCG": 0.05,
        "AGT": 0.15, "AGC": 0.24,
        "CCT": 0.29, "CCC": 0.32, "CCA": 0.28, "CCG": 0.11,
        "ACT": 0.25, "ACC": 0.36, "ACA": 0.28, "ACG": 0.11,
        "GCT": 0.27, "GCC": 0.40, "GCA": 0.23, "GCG": 0.11,
        "TAT": 0.44, "TAC": 0.56, "TAA": 0.30, "TAG": 0.24, "TGA": 0.47,
        "CAT": 0.42, "CAC": 0.58, "CAA": 0.27, "CAG": 0.73,
        "AAT": 0.47, "AAC": 0.53, "AAA": 0.43, "AAG": 0.57,
        "GAT": 0.46, "GAC": 0.54, "GAA": 0.42, "GAG": 0.58,
        "TGT": 0.46, "TGC": 0.54, "TGG": 1.00,
        "CGT": 0.08, "CGC": 0.18, "CGA": 0.11, "CGG": 0.20, "AGA": 0.21, "AGG": 0.21,
        "GGT": 0.16, "GGC": 0.34, "GGA": 0.25, "GGG": 0.25,
    },
    "yeast": {
        "TTT": 0.59, "TTC": 0.41, "TTA": 0.28, "TTG": 0.29,
        "CTT": 0.13, "CTC": 0.06, "CTA": 0.14, "CTG": 0.11,
        "ATT": 0.46, "ATC": 0.26, "ATA": 0.27, "ATG": 1.00,
        "GTT": 0.39, "GTC": 0.21, "GTA": 0.21, "GTG": 0.19,
        "TCT": 0.26, "TCC": 0.16, "TCA": 0.21, "TCG": 0.10,
        "AGT": 0.16, "AGC": 0.11,
        "CCT": 0.31, "CCC": 0.15, "CCA": 0.42, "CCG": 0.12,
        "ACT": 0.35, "ACC": 0.22, "ACA": 0.30, "ACG": 0.14,
        "GCT": 0.38, "GCC": 0.22, "GCA": 0.29, "GCG": 0.11,
        "TAT": 0.56, "TAC": 0.44, "TAA": 0.47, "TAG": 0.23, "TGA": 0.30,
        "CAT": 0.64, "CAC": 0.36, "CAA": 0.69, "CAG": 0.31,
        "AAT": 0.59, "AAC": 0.41, "AAA": 0.58, "AAG": 0.42,
        "GAT": 0.65, "GAC": 0.35, "GAA": 0.70, "GAG": 0.30,
        "TGT": 0.63, "TGC": 0.37, "TGG": 1.00,
        "CGT": 0.14, "CGC": 0.06, "CGA": 0.07, "CGG": 0.04, "AGA": 0.48, "AGG": 0.21,
        "GGT": 0.47, "GGC": 0.19, "GGA": 0.22, "GGG": 0.12,
    },
}

DEGENERATE_CODON_PRESETS = {"NNK", "NNS", "NDT", "DBK", "VNK", "NNC", "NNG", "NNN"}
GOLDEN_GATE_TYPE_IIS_IDS = frozenset({"BsaI", "BsmBI", "BbsI", "SapI", "Esp3I", "PaqCI", "BtgZI", "AarI"})

_CONCRETE_BASE_FOR_IUPAC: Dict[str, str] = {
    "A": "A", "C": "C", "G": "G", "T": "T", "U": "T",
    "R": "A", "Y": "C", "S": "G", "W": "A", "K": "G", "M": "A",
    "B": "C", "D": "A", "H": "A", "V": "A", "N": "G",
}

_CATALOG_AUTHORITY = CatalogAuthority(
    ACTIVE_CATALOG_PATH,
    ACTIVE_MANIFEST_PATH,
    CATALOG_SCHEMA_PATH,
)

_REBASE_PATTERNS_CACHE: Optional[List[Tuple[str, str, str, bool]]] = None


def _get_rebase_patterns() -> List[Tuple[str, str, str, bool]]:
    """Return cached (enzyme_id, motif, rc_motif, is_type_iis) tuples from verified REBASE catalog."""
    global _REBASE_PATTERNS_CACHE
    if _REBASE_PATTERNS_CACHE is not None:
        return _REBASE_PATTERNS_CACHE
    patterns: List[Tuple[str, str, str, bool]] = []
    try:
        view = _CATALOG_AUTHORITY.require()
        for rec in view.records:
            motif = rec.recognition.site_iupac.upper()
            if not motif or len(motif) < 4:
                continue
            rc_motif = rec.recognition.reverse_complement_iupac.upper()
            is_type_iis = bool(rec.golden_gate_compatible) or rec.enzyme_id in GOLDEN_GATE_TYPE_IIS_IDS
            patterns.append((rec.enzyme_id, motif, rc_motif, is_type_iis))
    except CatalogUnavailable:
        patterns = []
    _REBASE_PATTERNS_CACHE = patterns
    return patterns


# ---------------------------------------------------------------------------
# Pydantic schemas (verbatim match to CONTRACTS.md §3)
# ---------------------------------------------------------------------------

class SdmEditSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["substitution", "codon_swap", "degenerate_codon", "insertion", "deletion"]
    position_1based: Optional[int] = Field(default=None, ge=1)
    end_1based: Optional[int] = Field(default=None, ge=1)
    feature_name: Optional[str] = None
    codon_index_1based: Optional[int] = Field(default=None, ge=1)
    target_aa: Optional[str] = None
    target_codon: Optional[str] = None
    replacement_bases: Optional[str] = None
    insert_bases: Optional[str] = None


class SdmDesignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence_id: Optional[str] = None
    sequence: Optional[str] = None
    name: Optional[str] = None
    is_circular: Optional[bool] = None
    features: Optional[List[Dict[str, Any]]] = None
    strategy: Literal["q5", "quikchange"] = "q5"
    host_organism: Literal["ecoli", "human", "yeast"] = "ecoli"
    edits: List[SdmEditSpec] = Field(min_length=1, max_length=24)
    target_tm_c: float = Field(default=60.0, ge=45.0, le=80.0, allow_inf_nan=False)
    tm_settings: Optional[Dict[str, Any]] = None


class SdmCodonAlternative(BaseModel):
    codon: str
    aa: str
    host_freq: float
    mismatches: int
    created_sites: List[str] = Field(default_factory=list)
    destroyed_sites: List[str] = Field(default_factory=list)


class SdmEditSummary(BaseModel):
    index: int
    kind: str
    label: str
    position_1based: int
    end_1based: int
    wt_bases: str
    mut_bases: str
    mismatches: int
    cds_feature_name: Optional[str] = None
    cds_impact: Optional[str] = None
    wt_aa: Optional[str] = None
    mut_aa: Optional[str] = None
    codon_alternatives: List[SdmCodonAlternative] = Field(default_factory=list)


class SdmPrimerPair(BaseModel):
    site_label: str
    strategy: Literal["q5", "quikchange"]
    forward_name: str
    forward_sequence: str
    forward_anneal_sequence: str
    forward_tm_nn: float
    forward_length: int
    forward_gc_pct: float
    reverse_name: str
    reverse_sequence: str
    reverse_anneal_sequence: str
    reverse_tm_nn: float
    reverse_length: int
    reverse_gc_pct: float
    recommended_ta_c: float
    quikchange_tm_c: Optional[float] = None
    forward_hairpin_dg: Optional[float] = None
    reverse_hairpin_dg: Optional[float] = None
    forward_homodimer_dg: Optional[float] = None
    reverse_homodimer_dg: Optional[float] = None
    heterodimer_dg: Optional[float] = None
    off_target_sites: Dict[str, int] = Field(default_factory=lambda: {"forward": 0, "reverse": 0})
    warnings: List[str] = Field(default_factory=list)


class SdmRestrictionSiteDiff(BaseModel):
    enzyme_id: str
    motif: str
    positions_1based: List[int] = Field(default_factory=list)
    is_type_iis: bool = False


class SdmRestrictionDiff(BaseModel):
    sites_created: List[SdmRestrictionSiteDiff] = Field(default_factory=list)
    sites_destroyed: List[SdmRestrictionSiteDiff] = Field(default_factory=list)
    type_iis_created: List[SdmRestrictionSiteDiff] = Field(default_factory=list)


class SdmProtocolSummary(BaseModel):
    kit: str
    annealing_temp_c: float
    extension_time_s: int
    steps: List[str] = Field(default_factory=list)


class SdmDesignResponse(BaseModel):
    strategy: Literal["q5", "quikchange"]
    host_organism: Literal["ecoli", "human", "yeast"]
    mutant_sequence: str
    mutant_length: int
    mutant_name: str
    is_circular: bool
    remapped_features: List[Dict[str, Any]] = Field(default_factory=list)
    edit_summaries: List[SdmEditSummary] = Field(default_factory=list)
    primers: List[SdmPrimerPair] = Field(default_factory=list)
    restriction_diff: SdmRestrictionDiff = Field(default_factory=SdmRestrictionDiff)
    protocol_summary: SdmProtocolSummary
    idt_csv: str
    advisories: List[str] = Field(default_factory=list)


class SdmDesignError(ValueError):
    """Domain validation error for SDM requests."""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _concrete_probe(seq: str) -> Tuple[str, bool]:
    """Replace IUPAC ambiguity codes with concrete A/C/G/T bases for thermo/Tm probes."""
    has_degenerate = False
    out: List[str] = []
    for ch in seq.upper():
        if ch in "ACGT":
            out.append(ch)
        else:
            has_degenerate = True
            out.append(_CONCRETE_BASE_FOR_IUPAC.get(ch, "G"))
    return "".join(out), has_degenerate


def _calc_tm_nn(seq: str, tm_settings: PrimerTmSettings) -> float:
    probe, _ = _concrete_probe(seq)
    if len(probe) < 2:
        return 0.0
    result = calculate_primer_tm_result(probe, sequence_type="dna", settings=tm_settings)
    if result.tm is not None:
        return round(float(result.tm), 1)
    # Fallback Wallace rule for very short oligos
    gc = probe.count("G") + probe.count("C")
    at = len(probe) - gc
    return round(float(4 * gc + 2 * at), 1)


def _calc_quikchange_tm(seq: str, mismatches: int) -> float:
    """Agilent QuikChange empirical Tm: 81.5 + 0.41*(%GC) - 675/N - %mismatch."""
    probe, _ = _concrete_probe(seq)
    n = len(probe)
    if n == 0:
        return 0.0
    gc_pct = calculate_gc_percent(probe)
    mismatch_pct = (mismatches / n) * 100.0
    return round(81.5 + 0.41 * gc_pct - (675.0 / n) - mismatch_pct, 1)


def _circular_slice(seq: str, start0: int, length: int, is_circular: bool) -> str:
    n = len(seq)
    if length <= 0 or n == 0:
        return ""
    if is_circular:
        doubled = seq + seq
        s = start0 % n
        return doubled[s : s + min(length, n)]
    s = max(0, start0)
    e = min(n, start0 + length)
    return seq[s:e]


def _upstream_slice(seq: str, end0: int, length: int, is_circular: bool) -> str:
    """Return `length` bases immediately preceding 0-based `end0`."""
    n = len(seq)
    if length <= 0 or n == 0:
        return ""
    if is_circular:
        s = (end0 - length) % n
        return _circular_slice(seq, s, min(length, n), True)
    s = max(0, end0 - length)
    return seq[s:end0]


def _motif_matches_at(window: str, motif: str, offset: int) -> bool:
    for i, m_base in enumerate(motif):
        w_base = window[offset + i]
        w_set = IUPAC_BASES.get(w_base)
        m_set = IUPAC_BASES.get(m_base)
        if not w_set or not m_set:
            return False
        # Require definite match: all possible bases in window must be allowed by motif
        if not w_set.issubset(m_set):
            return False
    return True


def _find_motif_hits(window: str, motif: str, rc_motif: str) -> List[int]:
    m_len = len(motif)
    w_len = len(window)
    if m_len > w_len:
        return []
    hits: List[int] = []
    palindromic = motif == rc_motif
    for offset in range(w_len - m_len + 1):
        if _motif_matches_at(window, motif, offset) or (
            not palindromic and _motif_matches_at(window, rc_motif, offset)
        ):
            hits.append(offset)
    return hits


def _scan_window_restriction_diff(
    wt_window: str,
    mut_window: str,
    window_start_1based: int,
    *,
    only_six_cutters: bool = False,
) -> Tuple[List[SdmRestrictionSiteDiff], List[SdmRestrictionSiteDiff], List[SdmRestrictionSiteDiff]]:
    patterns = _get_rebase_patterns()
    created: List[SdmRestrictionSiteDiff] = []
    destroyed: List[SdmRestrictionSiteDiff] = []
    type_iis_created: List[SdmRestrictionSiteDiff] = []

    for enzyme_id, motif, rc_motif, is_type_iis in patterns:
        if only_six_cutters and (len(motif) != 6 or motif != rc_motif or any(b not in "ACGT" for b in motif)):
            continue
        wt_hits = _find_motif_hits(wt_window, motif, rc_motif)
        mut_hits = _find_motif_hits(mut_window, motif, rc_motif)
        if len(mut_hits) > len(wt_hits):
            wt_set = set(wt_hits)
            new_offsets = [h for h in mut_hits if h not in wt_set] or mut_hits
            diff = SdmRestrictionSiteDiff(
                enzyme_id=enzyme_id,
                motif=motif,
                positions_1based=[window_start_1based + off for off in new_offsets],
                is_type_iis=is_type_iis,
            )
            created.append(diff)
            if is_type_iis:
                type_iis_created.append(diff)
        elif len(wt_hits) > len(mut_hits):
            mut_set = set(mut_hits)
            lost_offsets = [h for h in wt_hits if h not in mut_set] or wt_hits
            destroyed.append(
                SdmRestrictionSiteDiff(
                    enzyme_id=enzyme_id,
                    motif=motif,
                    positions_1based=[window_start_1based + off for off in lost_offsets],
                    is_type_iis=is_type_iis,
                )
            )
    return created, destroyed, type_iis_created


def _find_cds_for_span(
    features: Sequence[Dict[str, Any]],
    start0: int,
    end0: int,
    feature_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Find a CDS feature matching feature_name (if provided) or overlapping [start0, end0)."""
    cds_features = [
        f for f in features
        if isinstance(f, dict) and str(f.get("type") or "").upper() == "CDS"
        and isinstance(f.get("start"), int) and isinstance(f.get("end"), int)
    ]
    if feature_name:
        target = feature_name.strip().lower()
        for f in cds_features:
            if str(f.get("name") or "").strip().lower() == target:
                return f
        # Fallback: match any feature by name
        for f in features:
            if isinstance(f, dict) and str(f.get("name") or "").strip().lower() == target:
                return f
    for f in cds_features:
        f_start = int(f["start"])
        f_end = int(f["end"])
        if f_start <= start0 and end0 <= f_end:
            return f
    return None


def _count_mismatches(a: str, b: str) -> int:
    mismatches = sum(1 for x, y in zip(a.upper(), b.upper()) if x != y)
    return mismatches + abs(len(a) - len(b))


def _sanitize_label(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_*+-]+", "_", text).strip("_") or "mut"


def _resolve_edit(
    edit: SdmEditSpec,
    index: int,
    wt_seq: str,
    is_circular: bool,
    features: Sequence[Dict[str, Any]],
    host_organism: str,
) -> Dict[str, Any]:
    """Validate and resolve one SdmEditSpec into concrete WT coordinates and mutant bases."""
    n = len(wt_seq)
    host_freq_table = HOST_CODON_FREQ[host_organism]

    if edit.kind in ("codon_swap", "degenerate_codon"):
        cds = _find_cds_for_span(
            features,
            (edit.position_1based - 1) if edit.position_1based else 0,
            (edit.end_1based or ((edit.position_1based + 2) if edit.position_1based else 3)),
            feature_name=edit.feature_name,
        )
        strand = int(cds.get("strand", 1)) if cds else 1
        cds_name = str(cds.get("name")) if cds and cds.get("name") else edit.feature_name

        if edit.position_1based is not None:
            pos1 = edit.position_1based
            end1 = edit.end_1based if edit.end_1based is not None else pos1 + 2
        elif cds is not None and edit.codon_index_1based is not None:
            f_start = int(cds["start"])
            f_end = int(cds["end"])
            if strand == -1:
                codon_end0 = f_end - (edit.codon_index_1based - 1) * 3
                codon_start0 = codon_end0 - 3
            else:
                codon_start0 = f_start + (edit.codon_index_1based - 1) * 3
                codon_end0 = codon_start0 + 3
            pos1 = codon_start0 + 1
            end1 = codon_end0
        else:
            raise SdmDesignError(
                f"Edit #{index}: {edit.kind} requires position_1based or (feature_name + codon_index_1based)."
            )

        if pos1 < 1 or end1 > n or (end1 - pos1 + 1) != 3:
            raise SdmDesignError(
                f"Edit #{index}: codon span {pos1}..{end1} must be a 3-bp window within 1..{n}."
            )
        start0 = pos1 - 1
        end0 = end1
        wt_top_codon = wt_seq[start0:end0]
        wt_coding_codon = reverse_complement(wt_top_codon) if strand == -1 else wt_top_codon
        wt_aa = CODON_TABLE.get(wt_coding_codon, "X")

        codon_num = edit.codon_index_1based
        if codon_num is None and cds is not None:
            f_start = int(cds["start"])
            f_end = int(cds["end"])
            if strand == -1 and f_end >= end0 and (f_end - end0) % 3 == 0:
                codon_num = (f_end - end0) // 3 + 1
            elif strand != -1 and start0 >= f_start and (start0 - f_start) % 3 == 0:
                codon_num = (start0 - f_start) // 3 + 1

        codon_alternatives: List[SdmCodonAlternative] = []

        if edit.kind == "degenerate_codon":
            raw_codon = (edit.target_codon or edit.replacement_bases or "NNK").strip().upper()
            if len(raw_codon) != 3 or any(ch not in IUPAC_BASES for ch in raw_codon):
                raise SdmDesignError(f"Edit #{index}: invalid degenerate codon '{raw_codon}'.")
            mut_coding_codon = raw_codon
            mut_top_bases = reverse_complement(mut_coding_codon) if strand == -1 else mut_coding_codon
            mut_aa = "X"
            cds_impact = "degenerate"
            short_label = f"{wt_aa}{codon_num or pos1}{mut_coding_codon}"
            label = f"{short_label} ({wt_coding_codon} -> {mut_coding_codon})"
        else:
            # codon_swap
            target_aa: Optional[str] = None
            chosen_coding_codon: Optional[str] = None
            if edit.target_codon:
                cand = edit.target_codon.strip().upper().replace("U", "T")
                if len(cand) != 3 or cand not in CODON_TABLE:
                    raise SdmDesignError(f"Edit #{index}: invalid target_codon '{edit.target_codon}'.")
                chosen_coding_codon = cand
                target_aa = CODON_TABLE[cand]
            elif edit.target_aa:
                aa_in = edit.target_aa.strip().upper()
                if aa_in == "STOP":
                    aa_in = "*"
                if aa_in not in AA_TO_CODONS:
                    raise SdmDesignError(f"Edit #{index}: invalid target_aa '{edit.target_aa}'.")
                target_aa = aa_in
            elif edit.replacement_bases:
                cand = clean_sequence(edit.replacement_bases)
                if len(cand) != 3 or cand not in CODON_TABLE:
                    raise SdmDesignError(f"Edit #{index}: invalid replacement_bases for codon_swap.")
                chosen_coding_codon = cand
                target_aa = CODON_TABLE[cand]
            else:
                raise SdmDesignError(f"Edit #{index}: codon_swap requires target_aa or target_codon.")

            # Evaluate all synonymous codons for target_aa
            flank = 12
            wt_local = _upstream_slice(wt_seq, start0, flank, is_circular) + wt_top_codon + _circular_slice(wt_seq, end0, flank, is_circular)
            win_start_1 = max(1, pos1 - flank)
            ranked_codons = sorted(
                AA_TO_CODONS[target_aa],
                key=lambda c: (_count_mismatches(wt_coding_codon, c), -host_freq_table.get(c, 0.0), c),
            )
            for cand_codon in ranked_codons:
                cand_top = reverse_complement(cand_codon) if strand == -1 else cand_codon
                cand_local = _upstream_slice(wt_seq, start0, flank, is_circular) + cand_top + _circular_slice(wt_seq, end0, flank, is_circular)
                c_sites, d_sites, _ = _scan_window_restriction_diff(
                    wt_local, cand_local, win_start_1, only_six_cutters=True
                )
                codon_alternatives.append(
                    SdmCodonAlternative(
                        codon=cand_codon,
                        aa=target_aa,
                        host_freq=round(host_freq_table.get(cand_codon, 0.0), 3),
                        mismatches=_count_mismatches(wt_coding_codon, cand_codon),
                        created_sites=[s.enzyme_id for s in c_sites[:8]],
                        destroyed_sites=[s.enzyme_id for s in d_sites[:8]],
                    )
                )
            mut_coding_codon = chosen_coding_codon or ranked_codons[0]
            mut_top_bases = reverse_complement(mut_coding_codon) if strand == -1 else mut_coding_codon
            mut_aa = target_aa
            if mut_aa == "*":
                cds_impact = "nonsense"
            elif mut_aa == wt_aa:
                cds_impact = "synonymous"
            else:
                cds_impact = "missense"
            short_label = f"{wt_aa}{codon_num or pos1}{mut_aa}"
            label = f"{short_label} ({wt_coding_codon} -> {mut_coding_codon})"

        return {
            "index": index,
            "kind": edit.kind,
            "start0": start0,
            "end0": end0,
            "wraps_origin": False,
            "position_1based": pos1,
            "end_1based": end1,
            "wt_bases": wt_top_codon,
            "mut_bases": mut_top_bases,
            "mismatches": _count_mismatches(wt_top_codon, mut_top_bases),
            "cds_feature_name": cds_name,
            "cds_impact": cds_impact,
            "wt_aa": wt_aa,
            "mut_aa": mut_aa,
            "short_label": short_label,
            "label": label,
            "codon_alternatives": codon_alternatives,
        }

    if edit.kind == "substitution":
        if edit.position_1based is None:
            raise SdmDesignError(f"Edit #{index}: substitution requires position_1based.")
        repl = clean_sequence(edit.replacement_bases or edit.target_codon or "")
        if not repl:
            raise SdmDesignError(f"Edit #{index}: substitution requires replacement_bases.")
        pos1 = edit.position_1based
        end1 = edit.end_1based if edit.end_1based is not None else (pos1 + len(repl) - 1)
        if pos1 < 1 or end1 > n or end1 < pos1:
            raise SdmDesignError(f"Edit #{index}: substitution range {pos1}..{end1} out of bounds 1..{n}.")
        start0 = pos1 - 1
        end0 = end1
        wt_bases = wt_seq[start0:end0]
        cds = _find_cds_for_span(features, start0, end0, feature_name=edit.feature_name)
        cds_name = str(cds.get("name")) if cds and cds.get("name") else None
        wt_aa = mut_aa = None
        cds_impact = "non_coding" if cds is None else "substitution"
        if cds is not None and len(wt_bases) == len(repl) and isinstance(cds.get("start"), int):
            f_start = int(cds["start"])
            strand = int(cds.get("strand", 1))
            if strand == 1 and len(repl) == 1:
                offset_in_cds = start0 - f_start
                codon_start0 = f_start + (offset_in_cds // 3) * 3
                if codon_start0 >= 0 and codon_start0 + 3 <= n:
                    wt_c = wt_seq[codon_start0 : codon_start0 + 3]
                    mut_c_list = list(wt_c)
                    mut_c_list[offset_in_cds % 3] = repl
                    mut_c = "".join(mut_c_list)
                    wt_aa = CODON_TABLE.get(wt_c)
                    mut_aa = CODON_TABLE.get(mut_c)
                    if wt_aa and mut_aa:
                        cds_impact = "nonsense" if mut_aa == "*" else ("synonymous" if wt_aa == mut_aa else "missense")
        short_label = f"{wt_bases}{pos1}{repl}" if len(repl) <= 3 else f"sub_{pos1}_{end1}"
        label = f"{pos1}..{end1} ({wt_bases} -> {repl})" if pos1 != end1 else f"{wt_bases}{pos1}{repl}"
        return {
            "index": index,
            "kind": "substitution",
            "start0": start0,
            "end0": end0,
            "wraps_origin": False,
            "position_1based": pos1,
            "end_1based": end1,
            "wt_bases": wt_bases,
            "mut_bases": repl,
            "mismatches": _count_mismatches(wt_bases, repl),
            "cds_feature_name": cds_name,
            "cds_impact": cds_impact,
            "wt_aa": wt_aa,
            "mut_aa": mut_aa,
            "short_label": short_label,
            "label": label,
            "codon_alternatives": [],
        }

    if edit.kind == "insertion":
        if edit.position_1based is None:
            raise SdmDesignError(f"Edit #{index}: insertion requires position_1based.")
        ins = clean_sequence(edit.insert_bases or edit.replacement_bases or "")
        if not ins:
            raise SdmDesignError(f"Edit #{index}: insertion requires non-empty insert_bases.")
        pos1 = edit.position_1based
        if pos1 < 1 or pos1 > n + 1:
            raise SdmDesignError(f"Edit #{index}: insertion position {pos1} out of bounds 1..{n + 1}.")
        start0 = pos1 - 1
        cds = _find_cds_for_span(features, min(start0, n - 1), min(start0 + 1, n), feature_name=edit.feature_name)
        cds_name = str(cds.get("name")) if cds and cds.get("name") else None
        cds_impact = (
            "non_coding" if cds is None
            else ("in_frame_insertion" if len(ins) % 3 == 0 else "frameshift")
        )
        short_label = f"ins{pos1}_{len(ins)}bp"
        label = f"ins@{pos1} (+{len(ins)} bp)"
        return {
            "index": index,
            "kind": "insertion",
            "start0": start0,
            "end0": start0,
            "wraps_origin": False,
            "position_1based": pos1,
            "end_1based": pos1,
            "wt_bases": "",
            "mut_bases": ins,
            "mismatches": len(ins),
            "cds_feature_name": cds_name,
            "cds_impact": cds_impact,
            "wt_aa": None,
            "mut_aa": None,
            "short_label": short_label,
            "label": label,
            "codon_alternatives": [],
        }

    if edit.kind == "deletion":
        if edit.position_1based is None:
            raise SdmDesignError(f"Edit #{index}: deletion requires position_1based.")
        pos1 = edit.position_1based
        end1 = edit.end_1based if edit.end_1based is not None else pos1
        if pos1 < 1 or pos1 > n or end1 < 1 or end1 > n:
            raise SdmDesignError(f"Edit #{index}: deletion span {pos1}..{end1} out of bounds 1..{n}.")
        wraps_origin = end1 < pos1
        if wraps_origin and not is_circular:
            raise SdmDesignError(f"Edit #{index}: origin-wrapping deletion {pos1}..{end1} requires a circular template.")
        start0 = pos1 - 1
        end0 = end1
        if wraps_origin:
            wt_bases = wt_seq[start0:] + wt_seq[:end0]
        else:
            wt_bases = wt_seq[start0:end0]
        if len(wt_bases) >= n:
            raise SdmDesignError(f"Edit #{index}: cannot delete the entire sequence.")
        cds = _find_cds_for_span(features, start0, end0 if not wraps_origin else n, feature_name=edit.feature_name)
        cds_name = str(cds.get("name")) if cds and cds.get("name") else None
        cds_impact = (
            "non_coding" if cds is None
            else ("in_frame_deletion" if len(wt_bases) % 3 == 0 else "frameshift")
        )
        short_label = f"del{pos1}_{end1}"
        label = f"del {pos1}..{end1} (-{len(wt_bases)} bp)"
        return {
            "index": index,
            "kind": "deletion",
            "start0": start0,
            "end0": end0,
            "wraps_origin": wraps_origin,
            "position_1based": pos1,
            "end_1based": end1,
            "wt_bases": wt_bases,
            "mut_bases": "",
            "mismatches": len(wt_bases),
            "cds_feature_name": cds_name,
            "cds_impact": cds_impact,
            "wt_aa": None,
            "mut_aa": None,
            "short_label": short_label,
            "label": label,
            "codon_alternatives": [],
        }

    raise SdmDesignError(f"Unsupported edit kind: {edit.kind}")


def _grow_annealing_arm(
    seq: str,
    anchor0: int,
    direction: Literal["forward", "reverse"],
    is_circular: bool,
    target_tm_c: float,
    tm_settings: PrimerTmSettings,
    min_len: int = 15,
    max_len: int = 32,
) -> Tuple[str, float]:
    """Grow a 3' template-annealing sequence from anchor0 until Tm_NN >= target_tm_c."""
    max_allowed = min(max_len, len(seq))
    best_arm = ""
    best_tm = 0.0
    best_diff = 999.0

    for length in range(min(min_len, max_allowed), max_allowed + 1):
        if direction == "forward":
            arm = _circular_slice(seq, anchor0, length, is_circular)
        else:
            raw = _upstream_slice(seq, anchor0, length, is_circular)
            arm = reverse_complement(raw)
        if len(arm) < min(min_len, max_allowed):
            continue
        tm = _calc_tm_nn(arm, tm_settings)
        diff = abs(tm - target_tm_c)
        # Prefer first arm reaching target_tm_c (bonus for 3' G/C clamp)
        gc_clamp_bonus = -0.3 if arm[-1] in ("G", "C") else 0.0
        if tm >= target_tm_c:
            if not best_arm or (best_tm < target_tm_c) or (diff + gc_clamp_bonus < best_diff):
                best_arm = arm
                best_tm = tm
                best_diff = diff + gc_clamp_bonus
            if tm >= target_tm_c + 2.0 and arm[-1] in ("G", "C"):
                break
            if tm >= target_tm_c + 4.0:
                break
        elif diff < best_diff:
            best_arm = arm
            best_tm = tm
            best_diff = diff

    if not best_arm:
        if direction == "forward":
            best_arm = _circular_slice(seq, anchor0, min(min_len, len(seq)), is_circular)
        else:
            best_arm = reverse_complement(_upstream_slice(seq, anchor0, min(min_len, len(seq)), is_circular))
        best_tm = _calc_tm_nn(best_arm, tm_settings)
    return best_arm, best_tm


def _count_off_target_hits(primer_seq: str, wt_seq: str, is_circular: bool) -> int:
    """Count extra 3' 12-nt seed hits on either strand of WT template beyond the primary site."""
    probe, _ = _concrete_probe(primer_seq)
    seed_len = min(12, len(probe))
    if seed_len < 8 or len(wt_seq) < seed_len:
        return 0
    seed = probe[-seed_len:]
    rc_seed = reverse_complement(seed)
    search_space = (wt_seq + wt_seq[: seed_len - 1]) if is_circular else wt_seq
    max_start = len(wt_seq) if is_circular else (len(wt_seq) - seed_len + 1)

    hits = 0
    for i in range(max_start):
        sub = search_space[i : i + seed_len]
        if sub == seed or sub == rc_seed:
            hits += 1
    return max(0, hits - 1)


def _design_primers_for_edit(
    resolved: Dict[str, Any],
    wt_seq: str,
    is_circular: bool,
    strategy: Literal["q5", "quikchange"],
    target_tm_c: float,
    tm_settings: PrimerTmSettings,
    prefix_name: str,
) -> SdmPrimerPair:
    start0: int = resolved["start0"]
    end0: int = resolved["end0"]
    mut_bases: str = resolved["mut_bases"]
    kind: str = resolved["kind"]
    short_label: str = resolved["short_label"]
    mismatches: int = resolved["mismatches"]
    warnings: List[str] = []

    safe_prefix = _sanitize_label(prefix_name)[:24]
    safe_site = _sanitize_label(short_label)[:20]

    if strategy == "q5":
        fwd_anchor = end0 % len(wt_seq) if is_circular else end0
        rev_anchor = start0
        fwd_anneal, fwd_tm = _grow_annealing_arm(
            wt_seq, fwd_anchor, "forward", is_circular, target_tm_c, tm_settings
        )
        rev_anneal, rev_tm = _grow_annealing_arm(
            wt_seq, rev_anchor, "reverse", is_circular, target_tm_c, tm_settings
        )

        if kind == "insertion" and len(mut_bases) > 30:
            # Split long insertion across 5' tails of forward and reverse primers
            split = len(mut_bases) // 2
            fwd_tail = mut_bases[split:]
            rev_tail = reverse_complement(mut_bases[:split])
            fwd_seq = fwd_tail + fwd_anneal
            rev_seq = rev_tail + rev_anneal
        elif kind == "deletion":
            fwd_seq = fwd_anneal
            rev_seq = rev_anneal
        else:
            # Substitution, codon_swap, degenerate_codon, or short insertion: mutation on 5' end of fwd
            fwd_seq = mut_bases + fwd_anneal
            rev_seq = rev_anneal

        recommended_ta = round(min(min(fwd_tm, rev_tm) + 1.0, 72.0), 1)
        quikchange_tm = None
        fwd_name = f"{safe_prefix}_{safe_site}_Q5_F"
        rev_name = f"{safe_prefix}_{safe_site}_Q5_R"
    else:
        # QuikChange overlapping complementary primers centered on edit
        if kind in ("insertion", "deletion") and max(len(mut_bases), len(resolved["wt_bases"])) > 12:
            warnings.append(
                "Indel exceeds 12 bp; NEB Q5 back-to-back strategy is recommended over QuikChange for large indels."
            )
        left_len = 15
        right_len = 15
        fwd_seq = ""
        qc_tm = 0.0
        fwd_tm = 0.0
        for flank in range(15, 28):
            left_len = flank
            right_len = flank
            left_arm = _upstream_slice(wt_seq, start0, left_len, is_circular)
            right_arm = _circular_slice(wt_seq, end0 % len(wt_seq) if is_circular else end0, right_len, is_circular)
            cand = left_arm + mut_bases + right_arm
            qc_tm = _calc_quikchange_tm(cand, mismatches)
            fwd_tm = _calc_tm_nn(cand, tm_settings)
            fwd_seq = cand
            if qc_tm >= 78.0 and fwd_tm >= target_tm_c:
                break
        rev_seq = reverse_complement(fwd_seq)
        fwd_anneal = fwd_seq
        rev_anneal = rev_seq
        rev_tm = _calc_tm_nn(rev_seq, tm_settings)
        quikchange_tm = qc_tm
        recommended_ta = round(max(55.0, min(min(fwd_tm, rev_tm) - 2.0, 68.0)), 1)
        fwd_name = f"{safe_prefix}_{safe_site}_QC_F"
        rev_name = f"{safe_prefix}_{safe_site}_QC_R"

    if abs(fwd_tm - rev_tm) > 5.0:
        warnings.append(f"Primer annealing Tm difference is {abs(fwd_tm - rev_tm):.1f} °C (>5 °C).")
    if len(fwd_seq) > 60 or len(rev_seq) > 60:
        warnings.append("One or more primers exceed 60 nt; PAGE purification is recommended.")

    fwd_probe, fwd_deg = _concrete_probe(fwd_seq)
    rev_probe, rev_deg = _concrete_probe(rev_seq)
    if fwd_deg or rev_deg:
        warnings.append("Contains degenerate IUPAC bases; Tm and thermodynamic QC are estimated from a concrete representative.")

    return SdmPrimerPair(
        site_label=short_label,
        strategy=strategy,
        forward_name=fwd_name,
        forward_sequence=fwd_seq,
        forward_anneal_sequence=fwd_anneal,
        forward_tm_nn=fwd_tm,
        forward_length=len(fwd_seq),
        forward_gc_pct=round(calculate_gc_percent(fwd_probe), 1),
        reverse_name=rev_name,
        reverse_sequence=rev_seq,
        reverse_anneal_sequence=rev_anneal,
        reverse_tm_nn=rev_tm,
        reverse_length=len(rev_seq),
        reverse_gc_pct=round(calculate_gc_percent(rev_probe), 1),
        recommended_ta_c=recommended_ta,
        quikchange_tm_c=quikchange_tm,
        off_target_sites={
            "forward": _count_off_target_hits(fwd_seq, wt_seq, is_circular),
            "reverse": _count_off_target_hits(rev_seq, wt_seq, is_circular),
        },
        warnings=warnings,
    )


@dataclass(frozen=True)
class _ConstructSpan:
    """One ordered wild-type or synthesized mutant span in the SDM product."""

    sequence: str
    wt_start: Optional[int] = None
    wt_end: Optional[int] = None

    def parent_positions(self) -> List[Optional[int]]:
        if self.wt_start is not None and self.wt_end is not None:
            return list(range(self.wt_start, self.wt_end))
        return [None] * len(self.sequence)


def _apply_edits_to_sequence(
    wt_seq: str,
    resolved_edits: List[Dict[str, Any]],
) -> Tuple[str, List[Optional[int]]]:
    """Apply resolved non-overlapping edits to WT sequence.

    Models the mutated construct as ordered unchanged wild-type spans interleaved
    with synthesized mutant spans, returning (mutant_sequence, parent_positions)
    where parent_positions maps each output index to its 0-based WT coordinate
    (or None for inserted/substituted bases) for assembly.feature_mapping.
    """
    n = len(wt_seq)
    wrapping = [e for e in resolved_edits if e["wraps_origin"]]
    linear = [e for e in resolved_edits if not e["wraps_origin"]]

    if len(wrapping) > 1:
        raise SdmDesignError("Only one origin-wrapping deletion is supported per design request.")

    # Check linear overlaps
    sorted_linear = sorted(linear, key=lambda e: (e["start0"], e["end0"]))
    for prev, curr in zip(sorted_linear, sorted_linear[1:]):
        if curr["start0"] < prev["end0"]:
            raise SdmDesignError(
                f"Overlapping edits at {prev['position_1based']}..{prev['end_1based']} "
                f"and {curr['position_1based']}..{curr['end_1based']}."
            )

    spans: List[_ConstructSpan] = []
    if wrapping:
        wrap_edit = wrapping[0]
        # Keep only linear edits strictly inside [wrap_edit.end0, wrap_edit.start0)
        trimmed_start = wrap_edit["end0"]
        trimmed_end = wrap_edit["start0"]
        for le in sorted_linear:
            if le["start0"] < trimmed_start or le["end0"] > trimmed_end:
                raise SdmDesignError("Edit overlaps origin-wrapping deletion.")
        cursor = trimmed_start
        for le in sorted_linear:
            if le["start0"] > cursor:
                spans.append(_ConstructSpan(wt_seq[cursor : le["start0"]], cursor, le["start0"]))
            if le["mut_bases"]:
                spans.append(_ConstructSpan(le["mut_bases"]))
            cursor = le["end0"]
        if trimmed_end > cursor:
            spans.append(_ConstructSpan(wt_seq[cursor:trimmed_end], cursor, trimmed_end))
    else:
        cursor = 0
        for le in sorted_linear:
            if le["start0"] > cursor:
                spans.append(_ConstructSpan(wt_seq[cursor : le["start0"]], cursor, le["start0"]))
            if le["mut_bases"]:
                spans.append(_ConstructSpan(le["mut_bases"]))
            cursor = le["end0"]
        if n > cursor:
            spans.append(_ConstructSpan(wt_seq[cursor:n], cursor, n))

    mutant_seq = "".join(span.sequence for span in spans)
    positions: List[Optional[int]] = [pos for span in spans for pos in span.parent_positions()]
    return mutant_seq, positions


def _normalize_sdm_feature(
    feature: Dict[str, Any],
    *,
    is_circular: bool,
) -> Optional[Dict[str, Any]]:
    """Normalize one stored feature dict before delegating to assembly.feature_mapping."""
    raw_segments = feature.get("segments")
    if isinstance(raw_segments, list) and raw_segments:
        norm_segs: List[Dict[str, Any]] = []
        for seg in raw_segments:
            if not isinstance(seg, dict):
                continue
            s_start = seg.get("start")
            s_end = seg.get("end")
            if not isinstance(s_start, int) or not isinstance(s_end, int):
                continue
            wraps = bool(seg.get("wraps_origin", False)) or (is_circular and s_start > s_end)
            entry: Dict[str, Any] = {"start": s_start, "end": s_end}
            if wraps:
                entry["wraps_origin"] = True
            if seg.get("strand") in (-1, 1):
                entry["strand"] = int(seg["strand"])
            norm_segs.append(entry)
        if not norm_segs:
            return None
        return {**feature, "segments": norm_segs}
    f_start = feature.get("start")
    f_end = feature.get("end")
    if isinstance(f_start, int) and isinstance(f_end, int):
        wraps = bool(feature.get("wraps_origin", False)) or (is_circular and f_start > f_end)
        seg: Dict[str, Any] = {"start": f_start, "end": f_end}
        if wraps:
            seg["wraps_origin"] = True
        return {**feature, "segments": [seg]}
    return None


def _map_mixed_strand_feature(
    feature: Dict[str, Any],
    wt_seq: str,
    topology: Literal["circular", "linear"],
    positions: Sequence[Optional[int]],
) -> Optional[Dict[str, Any]]:
    """Map a mixed-strand compound feature segment-by-segment via feature_mapping."""
    mapped_segments: List[Dict[str, Any]] = []
    statuses: List[str] = []
    dropped_any = False
    for seg in feature["segments"]:
        seg_strand = int(seg.get("strand", feature.get("strand", 1)))
        seg_feature = {
            **feature,
            "strand": seg_strand,
            "segments": [{k: v for k, v in seg.items() if k != "strand"}],
        }
        mapped_part = map_stored_features([seg_feature], wt_seq, topology, positions, strand=1)
        if not mapped_part:
            dropped_any = True
            continue
        part = mapped_part[0]
        part_status = (part.get("provenance") or {}).get("mapping_status", "intact")
        statuses.append(str(part_status))
        for out_seg in part["segments"]:
            mapped_segments.append({"start": out_seg["start"], "end": out_seg["end"], "strand": seg_strand})
    if not mapped_segments:
        return None
    record: Dict[str, Any] = {
        "id": feature.get("id", ""),
        "name": feature.get("name") or "",
        "type": feature.get("type") or "misc_feature",
        "start": min(s["start"] for s in mapped_segments),
        "end": max(s["end"] for s in mapped_segments),
        "strand": -1 if feature.get("strand", 1) == -1 else 1,
        "segments": mapped_segments,
        "qualifiers": dict(feature.get("qualifiers") or {}),
    }
    for key in ("color", "description", "notes", "provenance"):
        if feature.get(key) is not None:
            record[key] = feature[key]
    overall_status = (
        "disrupted"
        if "disrupted" in statuses
        else "truncated"
        if dropped_any or "truncated" in statuses
        else "intact"
    )
    if overall_status != "intact":
        provenance = dict(record.get("provenance") or {})
        provenance["mapping_status"] = overall_status
        record["provenance"] = provenance
        if record["type"] == "CDS":
            record["qualifiers"].pop("translation", None)
    return record


def _remap_features(
    features: Sequence[Dict[str, Any]],
    wt_seq: str,
    is_circular: bool,
    positions: Sequence[Optional[int]],
) -> List[Dict[str, Any]]:
    """Remap template features onto the mutant construct via assembly.feature_mapping."""
    if not features:
        return []
    topology: Literal["circular", "linear"] = "circular" if is_circular else "linear"
    remapped: List[Dict[str, Any]] = []
    for idx, raw_feat in enumerate(features):
        if not isinstance(raw_feat, dict):
            continue
        normalized = _normalize_sdm_feature(raw_feat, is_circular=is_circular)
        if normalized is None:
            continue
        if normalized.get("id") is None:
            normalized = {**normalized, "id": str(idx)}
        seg_strands = {
            seg["strand"]
            for seg in normalized["segments"]
            if seg.get("strand") in (-1, 1)
        }
        try:
            if len(seg_strands) > 1:
                mapped_mixed = _map_mixed_strand_feature(normalized, wt_seq, topology, positions)
                if mapped_mixed is not None:
                    remapped.append(mapped_mixed)
            else:
                remapped.extend(map_stored_features([normalized], wt_seq, topology, positions, strand=1))
        except (AssemblyError, ValueError, KeyError, TypeError):
            # Never turn an unreadable annotation into a refusal gate.
            continue
    return remapped


def _populate_thermo_qc(
    primers: List[SdmPrimerPair],
    tm_settings: PrimerTmSettings,
    advisories: List[str],
) -> None:
    if not primers:
        return
    thermo_primers: List[PrimerThermoPrimer] = []
    thermo_pairs: List[PrimerThermoPair] = []
    for idx, pair in enumerate(primers):
        fwd_probe, _ = _concrete_probe(pair.forward_sequence)
        rev_probe, _ = _concrete_probe(pair.reverse_sequence)
        f_idx = len(thermo_primers)
        thermo_primers.append(PrimerThermoPrimer(id=f"f{idx}", name=pair.forward_name, sequence=fwd_probe))
        r_idx = len(thermo_primers)
        thermo_primers.append(PrimerThermoPrimer(id=f"r{idx}", name=pair.reverse_name, sequence=rev_probe))
        thermo_pairs.append(PrimerThermoPair(left=f_idx, right=r_idx))

    try:
        thermo_req = PrimerThermoRequest(
            primers=thermo_primers,
            pairs=thermo_pairs,
            settings=PrimerThermoSettings(
                temperature_c=37.0,
                na_mM=tm_settings.na_mM,
                k_mM=tm_settings.k_mM,
                tris_mM=tm_settings.tris_mM,
                mg_mM=tm_settings.mg_mM,
                dntps_mM=tm_settings.dntps_mM,
            ),
        )
        thermo_res = analyze_primer_thermo(thermo_req)
        pair_map = {(p.left, p.right): p for p in thermo_res.pairs}
        for idx, pair in enumerate(primers):
            f_entry = thermo_res.primers[idx * 2]
            r_entry = thermo_res.primers[idx * 2 + 1]
            if f_entry.hairpin is not None:
                pair.forward_hairpin_dg = round(float(f_entry.hairpin.dg_kcal_mol), 2)
            if r_entry.hairpin is not None:
                pair.reverse_hairpin_dg = round(float(r_entry.hairpin.dg_kcal_mol), 2)
            if f_entry.self_dimer is not None:
                pair.forward_homodimer_dg = round(float(f_entry.self_dimer.dg_kcal_mol), 2)
            if r_entry.self_dimer is not None:
                pair.reverse_homodimer_dg = round(float(r_entry.self_dimer.dg_kcal_mol), 2)
            het = pair_map.get((idx * 2, idx * 2 + 1))
            if het is not None:
                pair.heterodimer_dg = round(float(het.dg_kcal_mol), 2)
            if pair.forward_hairpin_dg is not None and pair.forward_hairpin_dg <= -5.0:
                pair.warnings.append(f"Forward primer predicted hairpin ΔG = {pair.forward_hairpin_dg} kcal/mol.")
            if pair.reverse_hairpin_dg is not None and pair.reverse_hairpin_dg <= -5.0:
                pair.warnings.append(f"Reverse primer predicted hairpin ΔG = {pair.reverse_hairpin_dg} kcal/mol.")
    except Exception as exc:
        advisories.append(f"Thermodynamic secondary-structure QC unavailable: {exc}")


def _build_idt_csv(primers: Sequence[SdmPrimerPair]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Name", "Sequence", "Scale", "Purification"])
    for p in primers:
        for name, seq in ((p.forward_name, p.forward_sequence), (p.reverse_name, p.reverse_sequence)):
            scale = "100nm" if len(seq) > 60 else "25nm"
            purif = "PAGE" if len(seq) > 60 else "STD"
            writer.writerow([name, seq, scale, purif])
    return buf.getvalue()


def _build_protocol_summary(
    strategy: Literal["q5", "quikchange"],
    mutant_length: int,
    primers: Sequence[SdmPrimerPair],
) -> SdmProtocolSummary:
    ta = round(min((p.recommended_ta_c for p in primers), default=60.0), 1)
    if strategy == "q5":
        ext_s = max(30, int(math.ceil((mutant_length / 1000.0) * 30.0)))
        return SdmProtocolSummary(
            kit="NEB Q5 Site-Directed Mutagenesis (KLD)",
            annealing_temp_c=ta,
            extension_time_s=ext_s,
            steps=[
                f"1. Exponential PCR (25 cycles): 98 °C 10 s, {ta:.1f} °C 20 s, 72 °C {ext_s} s (30 s/kb) with Q5 Hot Start High-Fidelity 2X Master Mix.",
                "2. KLD Enzyme Mix reaction: combine 1 µL PCR product + 5 µL 2X KLD Reaction Buffer + 1 µL 10X KLD Enzyme Mix + 3 µL water; incubate 5 min at room temperature.",
                "3. Transform 5 µL of KLD reaction into 50 µL NEB 5-alpha competent E. coli and plate on selective agar.",
            ],
        )
    ext_s = max(60, int(math.ceil((mutant_length / 1000.0) * 60.0)))
    return SdmProtocolSummary(
        kit="QuikChange Overlapping Site-Directed Mutagenesis (DpnI)",
        annealing_temp_c=ta,
        extension_time_s=ext_s,
        steps=[
            f"1. Thermal cycling (18 cycles): 95 °C 30 s, {ta:.1f} °C 60 s, 68 °C {ext_s} s (1 min/kb) with high-fidelity Pfu/Phusion polymerase.",
            "2. DpnI digestion: add 1 µL DpnI (10 U/µL) directly to the amplification reaction and incubate 1 h at 37 °C to digest methylated parental template.",
            "3. Transform 2–5 µL of DpnI-treated DNA into competent E. coli and verify clones by sequencing.",
        ],
    )


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------

def design_sdm(
    request: SdmDesignRequest,
    *,
    resolved_sequence: Optional[str] = None,
    resolved_name: Optional[str] = None,
    resolved_is_circular: Optional[bool] = None,
    resolved_features: Optional[List[Dict[str, Any]]] = None,
) -> SdmDesignResponse:
    """Design site-directed mutagenesis primers, mutant sequence, and QC advisories."""
    raw_seq = resolved_sequence if resolved_sequence is not None else (request.sequence or "")
    wt_seq = clean_sequence(raw_seq)
    if len(wt_seq) < 30:
        raise SdmDesignError("Template sequence must be at least 30 nt of valid DNA.")

    is_circular = (
        request.is_circular
        if request.is_circular is not None
        else (resolved_is_circular if resolved_is_circular is not None else True)
    )
    base_name = (request.name or resolved_name or "Construct").strip() or "Construct"
    features = request.features if request.features is not None else (resolved_features or [])
    tm_settings = (
        PrimerTmSettings.model_validate(request.tm_settings)
        if request.tm_settings
        else PrimerTmSettings()
    )

    advisories: List[str] = []
    resolved_edits: List[Dict[str, Any]] = [
        _resolve_edit(edit, idx, wt_seq, is_circular, features, request.host_organism)
        for idx, edit in enumerate(request.edits)
    ]

    # Multi-site proximity advisory (strictly non-blocking!)
    if len(resolved_edits) > 1:
        n = len(wt_seq)
        for i in range(len(resolved_edits)):
            for j in range(i + 1, len(resolved_edits)):
                a = resolved_edits[i]
                b = resolved_edits[j]
                raw_dist = abs(a["start0"] - b["start0"])
                dist = min(raw_dist, n - raw_dist) if is_circular else raw_dist
                if dist <= 15:
                    advisories.append(
                        f"Edits '{a['short_label']}' and '{b['short_label']}' are within {dist} bp (<=15 bp); "
                        "consider combining them into a single primer pair."
                    )

    mutant_seq, positions = _apply_edits_to_sequence(wt_seq, resolved_edits)
    remapped_features = _remap_features(features, wt_seq, is_circular, positions)

    primers: List[SdmPrimerPair] = [
        _design_primers_for_edit(
            re_item,
            wt_seq,
            is_circular,
            request.strategy,
            request.target_tm_c,
            tm_settings,
            base_name,
        )
        for re_item in resolved_edits
    ]

    # Thermo QC via BMS's isolated ViennaRNA worker (strictly advisory)
    _populate_thermo_qc(primers, tm_settings, advisories)

    # Full 1,092-enzyme REBASE differential restriction check around each edit window
    all_created: Dict[str, SdmRestrictionSiteDiff] = {}
    all_destroyed: Dict[str, SdmRestrictionSiteDiff] = {}
    all_type_iis: Dict[str, SdmRestrictionSiteDiff] = {}
    flank = 20
    for re_item in resolved_edits:
        s0 = re_item["start0"]
        e0 = re_item["end0"]
        wt_win = (
            _upstream_slice(wt_seq, s0, flank, is_circular)
            + re_item["wt_bases"]
            + _circular_slice(wt_seq, e0 % len(wt_seq) if is_circular else e0, flank, is_circular)
        )
        mut_win = (
            _upstream_slice(wt_seq, s0, flank, is_circular)
            + re_item["mut_bases"]
            + _circular_slice(wt_seq, e0 % len(wt_seq) if is_circular else e0, flank, is_circular)
        )
        win_start_1 = max(1, re_item["position_1based"] - flank)
        c_list, d_list, iis_list = _scan_window_restriction_diff(wt_win, mut_win, win_start_1)
        for item in c_list:
            if item.enzyme_id in all_created:
                all_created[item.enzyme_id].positions_1based = sorted(
                    set(all_created[item.enzyme_id].positions_1based + item.positions_1based)
                )
            else:
                all_created[item.enzyme_id] = item
        for item in d_list:
            if item.enzyme_id in all_destroyed:
                all_destroyed[item.enzyme_id].positions_1based = sorted(
                    set(all_destroyed[item.enzyme_id].positions_1based + item.positions_1based)
                )
            else:
                all_destroyed[item.enzyme_id] = item
        for item in iis_list:
            if item.enzyme_id in all_type_iis:
                all_type_iis[item.enzyme_id].positions_1based = sorted(
                    set(all_type_iis[item.enzyme_id].positions_1based + item.positions_1based)
                )
            else:
                all_type_iis[item.enzyme_id] = item

    if all_type_iis:
        names = ", ".join(sorted(all_type_iis))
        advisories.append(f"Mutagenesis introduces Type IIS restriction site(s): {names}.")

    edit_summaries = [
        SdmEditSummary(
            index=item["index"],
            kind=item["kind"],
            label=item["label"],
            position_1based=item["position_1based"],
            end_1based=item["end_1based"],
            wt_bases=item["wt_bases"],
            mut_bases=item["mut_bases"],
            mismatches=item["mismatches"],
            cds_feature_name=item["cds_feature_name"],
            cds_impact=item["cds_impact"],
            wt_aa=item["wt_aa"],
            mut_aa=item["mut_aa"],
            codon_alternatives=item["codon_alternatives"],
        )
        for item in resolved_edits
    ]

    suffix = "_".join(_sanitize_label(item["short_label"]) for item in resolved_edits[:3])
    if len(resolved_edits) > 3:
        suffix += f"_plus{len(resolved_edits) - 3}"
    mutant_name = f"{base_name}_{suffix}"[:255]

    return SdmDesignResponse(
        strategy=request.strategy,
        host_organism=request.host_organism,
        mutant_sequence=mutant_seq,
        mutant_length=len(mutant_seq),
        mutant_name=mutant_name,
        is_circular=is_circular,
        remapped_features=remapped_features,
        edit_summaries=edit_summaries,
        primers=primers,
        restriction_diff=SdmRestrictionDiff(
            sites_created=sorted(all_created.values(), key=lambda s: s.enzyme_id),
            sites_destroyed=sorted(all_destroyed.values(), key=lambda s: s.enzyme_id),
            type_iis_created=sorted(all_type_iis.values(), key=lambda s: s.enzyme_id),
        ),
        protocol_summary=_build_protocol_summary(request.strategy, len(mutant_seq), primers),
        idt_csv=_build_idt_csv(primers),
        advisories=advisories,
    )
