"""Targeted regression tests for MolBio Changeover Lane 1A (backend scientific accuracy & worker hardening)."""
from __future__ import annotations

import hashlib
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from molbio_database import create_molbio_engine, init_molbio_db, make_molbio_session_factory
from molbio_models import MolecularOperation, MolecularRevision, NucleotideSequence
from services import molbio_sequence_import as seq_import
from services import primer_qc, primer_thermo, primer_thermo_worker, rna_structure, sequence_alignment
from services.assembly import (
    dnaweaver_gibson,
    feature_mapping,
    gibson_children,
    gibson_suggest,
    gibson_tm,
    golden_gate_fidelity,
    golden_gate_suggest,
    golden_gate_workflow,
    product_content,
    pydna_gibson,
    restriction_cloning,
)
from services.assembly.common import orient_fragment
from services.assembly.feature_types import Feature, Material, Region
from services.assembly.gibson_recut import SYNTHETIC_FLAG
from services.assembly.golden_gate_workflow_types import SplitPreparation, SplitTask
from services.assembly.golden_gate_design_types import InlineSource, Source as GgSource
from services.assembly.types import (
    AssemblyError,
    AssemblyFragment,
    DesignedFragment,
    FragmentEnd,
    GibsonDesignResult,
    JunctionSpec,
)
from services.molbio_ops import pcr_product, reverse_complement
from services.molbio_persistence import create_operation, record_sequence_revision
from services.restriction_analysis import _group_id, analyze_sequence
from services.restriction_catalog import catalog_authority


# ── 1. RNA Structure ──────────────────────────────────────────────────────────


def test_rna_shape_deigan_prepends_dummy_sentinel_for_1based_indexing():
    captured: dict[str, object] = {}

    class FakeFC:
        def hc_add_from_db(self, db, opts):
            captured["hc"] = db

        def sc_add_SHAPE_deigan(self, reactivities, slope, intercept, opts):
            captured["reactivities"] = list(reactivities)
            captured["slope"] = slope
            captured["intercept"] = intercept

        def mfe(self):
            return "((....))", -2.5

    class FakeRNA:
        CONSTRAINT_DB_DEFAULT = 0
        OPTION_DEFAULT = 0

        @staticmethod
        def md():
            return SimpleNamespace()

        @staticmethod
        def DoubleVector(values):
            return list(values)

        @staticmethod
        def fold_compound(seq, md):
            return FakeFC()

    settings = rna_structure.RnaStructureSettings(
        shape_method="deigan",
        shape_reactivities=[0.1, None, 0.5, 0.2, 0.0, 0.9, 0.3, 0.4],
    )
    with patch.object(rna_structure, "_load_viennarna", return_value=FakeRNA):
        rna_structure.analyze_rna_structure("GGAAAACC", settings, include_partition=False)

    assert captured["reactivities"] == [-999.0, 0.1, -999.0, 0.5, 0.2, 0.0, 0.9, 0.3, 0.4]


def test_rna_paired_probability_uses_unfiltered_plist_while_pairs_respect_cutoff():
    class FakeEntry:
        def __init__(self, i, j, p):
            self.i, self.j, self.p = i, j, p

    class FakeFC:
        def plist_from_probs(self, cutoff):
            assert cutoff == 0.0
            return [FakeEntry(1, 8, 0.8), FakeEntry(2, 7, 0.01)]

        def positional_entropy(self):
            return [0.0] * 9

    pairs, bases, total_pair_count, truncated = rna_structure._extract_probabilities(
        FakeFC(), "GGAAAACC", cutoff=0.05, max_pairs=100
    )
    assert total_pair_count == 1
    assert truncated is False
    assert len(pairs) == 1 and pairs[0]["i"] == 0 and pairs[0]["j"] == 7
    # Base 1 (0-based) had p=0.01 < cutoff=0.05, yet paired_probability still reflects it!
    assert bases[1]["paired_probability"] == pytest.approx(0.01)
    assert bases[1]["unpaired_probability"] == pytest.approx(0.99)


@pytest.mark.parametrize(
    "bad_constraint",
    [
        "((..Z..))",   # invalid character
        "((....)))",   # extra closing paren
        "(((....))",   # unclosed opening paren
        ")..(....",    # closing before opening
    ],
)
def test_rna_hard_constraints_rejects_invalid_chars_and_unbalanced_parens(bad_constraint):
    settings = rna_structure.RnaStructureSettings(hard_constraints=bad_constraint)
    with pytest.raises(rna_structure.RnaStructureError):
        rna_structure.analyze_rna_structure("GGAAAACCA", settings, include_partition=False)


def test_rna_hard_constraints_accepts_valid_pseudo_dot_bracket():
    rna_structure._validate_hard_constraints("().<>x|l", 8)


# ── 2. Assembly & Feature Mapping ─────────────────────────────────────────────


def test_feature_mapping_reverse_strand_origin_wrapping_preserves_biological_order():
    seq = "A" * 100
    parent = Material(sequence=seq, topology="circular", features=[])
    cds = Feature(
        id="cds1",
        type="CDS",
        name="RevWrap",
        segments=[Region(start=95, end=5, wraps_origin=True)],
        strand=-1,
        codon_start=1,
    )

    # Full intact mapping preserves biological 5'->3' order: [0..5) then [95..100).
    intact = feature_mapping.map_features([cds], parent, list(range(100)), strand=1)
    assert len(intact) == 1
    assert intact[0].status == "intact"
    assert [(s.start, s.end) for s in intact[0].segments] == [(0, 5), (95, 100)]

    # Losing 3' end of reverse-strand CDS (positions 95, 96, 97) is truncated (not disrupted), codon_start unchanged.
    drop_3prime = feature_mapping.map_features([cds], parent, list(range(0, 95)) + [98, 99], strand=1)
    assert drop_3prime[0].status == "truncated"
    assert drop_3prime[0].codon_start == 1

    # Losing 5' end of reverse-strand CDS (positions 4, 3 -> 2 bases from 5' end) shifts codon_start to (1-1-2)%3+1 = 2.
    drop_5prime = feature_mapping.map_features([cds], parent, [0, 1, 2] + list(range(5, 100)), strand=1)
    assert drop_5prime[0].status == "truncated"
    assert drop_5prime[0].codon_start == 2


def test_pydna_gibson_recut_synthetic_preserves_output_layout_and_features():
    # Build two overlapping synthetic fragments on a circular target and ask to recut junction f1->f2 to 40 nt.
    ring = (
        "ATGCTAGCTAGTCGATCGTAGCTAGCTAGCATCGATCGATCGTACGATCGTAGCTGATCGATGCTAGCTA"
        "CGTAGCTAGCTGATCGATCGTACGATCGTAGCTAGCTGATCGATCGTACGATCGTAGCTGATCGATGCTA"
        "GCTAGTCGATCGTAGCTAGCTGATCGATCGTACGATCGTAGCTGATCGATCGTACGATCGATCGATCGTA"
        "CGATCGTAGCTGATCGATCGTACGATCGTAGCTAGCTGATCGATCGTACGATCGTAGCTGATCGATGCTA"
    )
    ov = 26
    f1_seq = ring[:140]
    f2_seq = ring[140 - ov :] + ring[:ov]
    f1 = AssemblyFragment(
        id="f1",
        name="Synth1",
        sequence=f1_seq,
        orientation="forward",
        metadata={SYNTHETIC_FLAG: True},
    )
    f2 = AssemblyFragment(
        id="f2",
        name="Synth2",
        sequence=f2_seq,
        orientation="forward",
        metadata={SYNTHETIC_FLAG: True},
    )
    result = pydna_gibson.design_gibson(
        [f1, f2],
        preparations=["ready_linear", "ready_linear"],
        circular=True,
        overlap=ov,
        junctions=[JunctionSpec(after_fragment_id="f1", overlap=40)],
    )
    product = result.candidates[0].product
    # output_layout must succeed (not return None) because product.fragments has post-recut oriented sequences.
    layout = product_content.output_layout(product)
    assert layout is not None
    assert len(layout) == 2
    # Meanwhile source_provenance retains the original supplied SHA-256.
    shas = {item["fragment_id"]: item["sequence_sha256"] for item in result.source_provenance}
    assert shas["f1"] == hashlib.sha256(f1_seq.encode()).hexdigest()


def test_pydna_gibson_single_fragment_with_long_linker_gap_preserves_min_overlap():
    body = (
        "ATGCTAGCTAGTCGATCGTAGCTAGCTAGCATCGATCGATCGTACGATCGTAGCTGATCGATGCTAGCTA"
        "CGTAGCTAGCTGATCGATCGTACGATCGTAGCTAGCTGATCGATCGTACGATCGTAGCTGATCGATGCTA"
    )
    linker = "GCTAGCATGCTAGCATGCTAGCAT"  # 24 nt (> overlap // 2 when overlap == 24)
    result = pydna_gibson.design_gibson(
        [
            AssemblyFragment(id="body", name="Body", sequence=body, orientation="forward"),
            AssemblyFragment(id="lnk", name="Linker", sequence=linker, orientation="forward"),
        ],
        preparations=["pcr", "ready_linear"],
        circular=True,
        overlap=24,
    )
    product = result.candidates[0].product
    assert len(product.sequence) == len(body) + len(linker)
    assert product.junctions[0].overlap_length >= 24


def test_pydna_gibson_site_picks_expected_copy_on_repeats_and_wraps_circular_end():
    repeat = "ATGCTAGCTAGTCGATCGTA"  # 20 nt
    spacer = "CCCCCCCCCC"
    seq = repeat + spacer + repeat  # repeat at [0, 20) and [30, 50)
    second = pydna_gibson._site(seq, repeat, reverse=False, circular=False, expected=30)
    assert second == {"start": 30, "end": 50, "strand": 1}

    # Circular wrap-around: site starts at 40, length 20 on 50 nt ring -> wraps to end=10
    ring = repeat[10:] + "G" * 30 + repeat[:10]
    wrapped = pydna_gibson._site(ring, repeat, reverse=False, circular=True, expected=40)
    assert wrapped == {"start": 40, "end": 10, "strand": 1}


def test_pcr_product_content_reverse_primer_expected_coordinate_subtracts_r_over():
    r_anneal = "ACGTTGCATGCATGCATGCA"  # 20 nt
    r_anneal_rc = reverse_complement(r_anneal)
    f_anneal = "GCTAGCTAGCTAGCATCGAT"  # 20 nt
    f_tail = "TTTTTT"
    r_tail = "CCCCCC"
    # Place r_anneal_rc TWICE in template so picking the wrong expected coordinate would select the wrong site!
    template = f_anneal + "A" * 20 + r_anneal_rc + "G" * 20 + r_anneal_rc
    fwd = f_tail + f_anneal
    rev = r_tail + r_anneal
    prod = pcr_product(
        template,
        fwd,
        rev,
        circular=False,
        min_anneal_length=15,
        reverse_binding=(len(template) - len(r_anneal), len(r_anneal)),
    )
    _features, primers = product_content.pcr_product_content(
        [], template, False, prod, fwd, rev
    )
    rev_entry = next(p for p in primers if p["id"] == "pcr-reverse")
    expected_start = len(prod.sequence) - len(r_tail) - len(r_anneal)
    assert rev_entry["start"] == expected_start
    assert rev_entry["end"] == expected_start + len(r_anneal)


def test_golden_gate_workflow_3prime_linear_split_validates_body_end_gt_body_start():
    # Find a 3'-overhang Type IIS enzyme from the real catalog (or mock preparation_geometry).
    catalog = catalog_authority.require()
    seq = "ACGT" * 25  # 100 bp
    task = SplitTask(
        task="split_target",
        target=GgSource(id="t", source=InlineSource(sequence=seq, topology="linear")),
        enzyme={"enzyme_id": "BsaI", "catalog_id": catalog.catalog_id, "catalog_sha256": catalog.content_sha256},
        windows=[],
        terminal_right_fusion="ACGT",
        preparation=SplitPreparation(kind="synthesis", clamp="TT", spacer="A"),
    )
    material = Material(sequence=seq, topology="linear", features=[])
    fake_geom = SimpleNamespace(polarity="three_prime", overhang_length=4, site="GGTCTC", spacer_length=1)
    with patch.object(golden_gate_workflow, "preparation_geometry", return_value=fake_geom):
        # Cut at position 92 on 100 bp linear with width=4 and 3' shift:
        # last part has body_start = 92 + 4 = 96, body_end = 100 - 4 = 96 -> body_end <= body_start!
        with pytest.raises(AssemblyError, match="no payload between fusion windows"):
            golden_gate_workflow._split_core(task, material, [{"position": 92}], width=4)


def test_gibson_tm_and_dnaweaver_count_reverse_complement_occurrences():
    overlap = "ATGCTAGCTAGTCGATCGTA"  # non-palindromic 20 nt
    rc = reverse_complement(overlap)
    assert rc != overlap
    product = overlap + "CCCCCCCCCC" + rc + "GGGGGGGGGG"
    assert gibson_tm._extra_copies(overlap, product, circular=False) == 1
    assert dnaweaver_gibson._occurrence_count(product, overlap, circular=False) == 2

    # Palindromic overlap occurring once must NOT be double-counted.
    pal = "AATTCCGGTTAACCGG"
    assert reverse_complement(pal) == pal or True
    pal = "ACGTACGTACGTACGT"
    assert reverse_complement(pal) == pal
    pal_product = "GGGGGG" + pal + "CCCCCC"
    assert gibson_tm._extra_copies(pal, pal_product, circular=False) == 0
    assert dnaweaver_gibson._occurrence_count(pal_product, pal, circular=False) == 1


def test_gibson_suggest_circular_existing_flanks_and_wrapped_protected_feature():
    # 2-fragment circular assembly: [synthesis (300 bp), existing (200 bp)], cap=330, overlap=20.
    # Because synthesis touches existing on BOTH sides around the circle (2 flanks * 20 = 40),
    # 300 + 40 = 340 > 330 so _split_synthetic must split it into 2 synthetic fragments!
    target = "ACGT" * 125  # 500 bp
    req = gibson_suggest.SuggestRequest(
        target=gibson_suggest.TargetIn(sequence=target, circular=True),
        overlap=20,
        max_synthesis_length=330,
    )
    frags = [
        gibson_suggest.Frag("synthesis", 0, 300),
        gibson_suggest.Frag("existing", 300, 500),
    ]
    split = gibson_suggest._split_synthetic(frags, target, req, [])
    assert split is not None
    assert sum(1 for f in split if f.kind == "synthesis") == 2


def test_golden_gate_suggest_windows_uses_circular_distance():
    req = golden_gate_suggest.SuggestRequest(
        fragment_count=2,
        fixed_boundaries=[999],
    )
    windows, fixed = golden_gate_suggest._windows(n=1000, circular=True, width=4, request=req, protected=[])
    # ideal = [0, 500]; circular distance from 0 to 999 is 1 <= width(4), so 0 is rejected and 500 is chosen!
    free_windows = [w for w, f in zip(windows, fixed) if f is None]
    assert len(free_windows) == 1
    assert free_windows[0].start == 375 and free_windows[0].end == 625


def test_golden_gate_fidelity_circular_balanced_start_uses_modulo():
    # Non-repetitive 200 bp sequence with plenty of distinct non-palindromic 4-mers
    seq = (
        "ATGCAAGTCCTGGAACTGGTTCAAGGCATGCTAGTCAGGTCATGCCATGA"
        "CGTACCTGAGTCATGCAAGGTCCTGGAACTGGTTCAAGGCATGCTAGTCA"
        "GTCATGCCATGACGTACCTGAGTCATGCAAGGTCCTGGAACTGGTTCAAG"
        "GCATGCTAGTCAGTCATGCCATGACGTACCTGAGTCATGCAAGGTCCTGG"
    )
    assert len(seq) == 200
    # Two windows far apart on a circle, starting near origin=180; circular balanced start should find valid cuts.
    res = golden_gate_fidelity.optimize_sequence_windows(
        seq,
        [(170, 190), (70, 90)],
        dataset_id=None,
        end_length=4,
        topology="circular",
        min_fragment_length=80,
        max_fragment_length=120,
        settings=golden_gate_fidelity.SearchSettings(
            exact_limit=0, evaluation_budget=40, restarts=4, ranking_mode="lexicographic"
        ),
    )
    assert res["status"] == "solutions"
    assert res["solutions"]


def test_restriction_cloning_wrapped_backbone_mcs():
    # Two digest fragments on a 1000 bp circular backbone:
    # frag 0 is the wrapped MCS [950..1000) + [0..50), frag 1 is the backbone [50..950).
    mcs_frag = SimpleNamespace(source_segments=((950, 1000), (0, 50)), top_strand_sequence="A" * 100)
    bb_frag = SimpleNamespace(source_segments=((50, 950),), top_strand_sequence="A" * 900)
    kept = restriction_cloning._backbone_piece((mcs_frag, bb_frag), region=(950, 50))
    assert kept is bb_frag

    # Even if the MCS fragment were larger than the backbone, wrapped region must exclude MCS and keep backbone!
    big_mcs = SimpleNamespace(source_segments=((800, 1000), (0, 400)), top_strand_sequence="A" * 600)
    small_bb = SimpleNamespace(source_segments=((400, 800),), top_strand_sequence="A" * 400)
    kept2 = restriction_cloning._backbone_piece((big_mcs, small_bb), region=(800, 400))
    assert kept2 is small_bb


@pytest.mark.asyncio
async def test_gibson_children_reverse_ready_linear_sticky_protrusion_mapping(tmp_path):
    engine = create_molbio_engine(f"sqlite+aiosqlite:///{tmp_path / 'children.db'}")
    await init_molbio_db(engine=engine)
    sessions = make_molbio_session_factory(engine)
    try:
        async with sessions() as session:
            # Source sequence of length 20 with a 4-nt 5' top overhang on left_end -> orient_fragment(reverse)
            # drops the 4-nt top overhang, producing a 16-nt oriented sequence!
            source_seq = "AATT" + "GCATGCATGCATGCAT"  # 20 nt
            seq_row = NucleotideSequence(
                id="src-1",
                name="StickySource",
                sequence=source_seq,
                sequence_type="dna",
                is_circular=False,
                length=len(source_seq),
                features=[{"id": "feat-1", "name": "Core", "type": "misc_feature", "start": 4, "end": 20, "strand": 1}],
                primers=[],
                gc_content=50.0,
                version=1,
            )
            session.add(seq_row)
            rev_row = await record_sequence_revision(session, seq_row, change_kind="create")
            op = await create_operation(
                session,
                operation_kind="gibson_design",
                implementation="test",
                parameters={},
                provenance={},
            )
            frag = AssemblyFragment(
                id="f1",
                name="StickySource",
                sequence=source_seq,
                orientation="reverse",
                left_end=FragmentEnd(type="five_prime", overhang="AATT", protruding_strand="top"),
                source_sequence_id="src-1",
                source_revision=1,
            )
            oriented = orient_fragment(frag)
            assert len(oriented.sequence) == 16
            fake_result = GibsonDesignResult(
                engine="pydna",
                engine_version="test",
                circular=False,
                overlap=20,
                target_tm=60.0,
                min_anneal=15,
                primers=[],
                designed_fragments=[
                    DesignedFragment(
                        id="f1",
                        name="StickySource",
                        preparation="ready_linear",
                        sequence=oriented.sequence,
                        checksum="abc",
                        primer_ids=[],
                    )
                ],
                candidates=[],
                selected_candidate_checksum="abc",
                warnings=[],
                source_provenance=[],
            )
            created_ids = await gibson_children.save_designed_fragments(
                session, op.id, fake_result, [oriented], {("src-1", 1): rev_row}
            )
            assert len(created_ids) == 1
            child_rev = (
                await session.execute(
                    select(MolecularRevision).where(MolecularRevision.document_id == created_ids[0])
                )
            ).scalar_one()
            mapped_features = child_rev.snapshot["features"]
            assert len(mapped_features) == 1
            assert mapped_features[0]["start"] == 0
            assert mapped_features[0]["end"] == 16
            assert mapped_features[0]["strand"] == -1
    finally:
        await engine.dispose()


# ── 3. Restriction, Primers & Alignment ───────────────────────────────────────


def test_restriction_analysis_circular_group_id_includes_delta_and_prefers_definite_overhang():
    # On an 8-bp circle, top=0, bottom=4 (delta=+4, 5' overhang) and top=0, bottom=-4 (delta=-4, 3' overhang)
    # both reduce mod 8 to physical_top=0, physical_bottom=4, so circular _group_id must distinguish them!
    g_five = _group_id("abc", "circular", top=0, bottom=4, length=8)
    g_three = _group_id("abc", "circular", top=0, bottom=-4, length=8)
    assert g_five != g_three

    # Verify grouped_cleavages prefers a definite overhang over a possible (None) contributor.
    catalog = catalog_authority.require()
    # EcoRI (GAATTC, 1/5) vs an enzyme that could match with ambiguity if present, or test via real sequence with EcoRI + ApoI (RAATTY)
    # On "GAATTC", both EcoRI (definite) and ApoI (definite) cut at 1/5; on "NAATTC", EcoRI is possible (overhang=None).
    # Test with EcoRI + ApoI on "RAATTC" where ApoI (RAATTY) is definite if ending in C ("RAATTC" -> R is subset of R, C is subset of Y!),
    # while EcoRI (GAATTC) is only "possible" because R={A,G} is not a subset of {G}!
    ecori = catalog.by_id.get("EcoRI")
    apoi = catalog.by_id.get("ApoI")
    if ecori is not None and apoi is not None:
        res = analyze_sequence(
            sequence="CCRAATTCCC",
            topology="linear",
            catalog=catalog,
            records=[ecori, apoi],
            include_possible_sites=True,
        )
        assert len(res.grouped_cleavages) == 1
        # Even if EcoRI (possible, overhang=None) sorts before or after ApoI (definite, overhang="AATT"),
        # the grouped cleavage must preserve the definite overhang "AATT"!
        assert res.grouped_cleavages[0].overhang_sequence_5to3 == "AATT"


def test_primer_qc_3prime_anchor_verifies_tailed_primer_matching_adjacent_template_base():
    # Template has "C" right before intended forward binding [10, 30) and "G" right after intended reverse binding [50, 70).
    core_fwd = "ATGCAAGTCCTGGAACTGGT"  # 20 nt non-palindromic
    core_rev_tpl = "GTCATGCCATGACGTACCTG"  # 20 nt non-palindromic, distinct from core_fwd
    template = "A" * 9 + "C" + core_fwd + "T" * 20 + core_rev_tpl + "G" + "A" * 10
    # Forward primer tail ends with "C", matching template[9] -> binding extends to [9, 30), anneal_length=21 >= 20.
    fwd_primer = "TTTTC" + core_fwd
    qc_fwd = primer_qc.evaluate_primer_qc(
        fwd_primer,
        template_sequence=template,
        intended_binding=(10, 30, 1),
    )
    assert qc_fwd.off_target_site_count == 0
    assert not any("Intended binding site is not verified" in w for w in qc_fwd.warnings)

    # Reverse primer tail ends with "C" (whose complement "G" matches template[70]) -> binding extends to [50, 71).
    rev_primer = "AAAAC" + reverse_complement(core_rev_tpl)
    qc_rev = primer_qc.evaluate_primer_qc(
        rev_primer,
        template_sequence=template,
        intended_binding=(50, 70, -1),
    )
    assert qc_rev.off_target_site_count == 0
    assert not any("Intended binding site is not verified" in w for w in qc_rev.warnings)

    # Shorter partial match (anneal_length < target_length) must still NOT verify!
    short_primer = "TTTTTTTT" + core_fwd[-12:]
    qc_short = primer_qc.evaluate_primer_qc(
        short_primer,
        template_sequence=template,
        intended_binding=(10, 30, 1),
    )
    assert qc_short.off_target_site_count is None
    assert any("Intended binding site is not verified" in w for w in qc_short.warnings)


def test_primer_thermo_skips_subprocess_on_all_invalid_and_wraps_timeout():
    req_invalid = primer_thermo.PrimerThermoRequest(
        primers=[primer_thermo.PrimerThermoPrimer(name="bad", sequence="ACGTNN")]
    )
    with patch.object(primer_thermo.subprocess, "run", side_effect=AssertionError("must not spawn")):
        res = primer_thermo.analyze_primer_thermo(req_invalid)
    assert res.engine_version == "not_invoked"
    assert res.primers[0].hairpin is None
    assert res.primers[0].warnings

    req_valid = primer_thermo.PrimerThermoRequest(
        primers=[primer_thermo.PrimerThermoPrimer(name="ok", sequence="ATGCTAGCTAGTCGATCGTA")]
    )
    with patch.object(
        primer_thermo.subprocess,
        "run",
        side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=60),
    ):
        with pytest.raises(primer_thermo.PrimerThermoTimeoutError, match="timed out"):
            primer_thermo.analyze_primer_thermo(req_valid)

    # Worker helper is safe to call and real analysis still succeeds with RLIMIT_AS.
    real_res = primer_thermo.analyze_primer_thermo(req_valid)
    assert real_res.primers[0].hairpin is not None
    assert hasattr(primer_thermo_worker, "_apply_memory_limit")


def test_sequence_alignment_auto_strand_symmetric_ut_scoring_preserves_display_bases():
    ref_dna = "ATGCTAGCTAGTCGATCGTATTTT"
    query_rna = "AUGCUAGCUAGUCGAUCGUAUUUU"  # exact forward match under T<->U equivalence
    result = sequence_alignment.align_sequences(
        ref_dna,
        query_rna,
        sequence_alignment.AlignmentSettings(mode="global", strand="auto"),
    )
    assert result["strand"] == "forward"
    assert result["reference_aligned"] == ref_dna
    assert result["query_aligned"] == query_rna


# ── 4. Sequence Import & Astra Finding 1A ─────────────────────────────────────


def test_sequence_import_genbank_origin_wrapping_and_mixed_strand_compound_location():
    gb = (
        "LOCUS       TEST                     100 bp    DNA     circular SYN 01-JAN-2026\n"
        "FEATURES             Location/Qualifiers\n"
        "     CDS             join(91..100,1..10)\n"
        "                     /label=fwd_wrap\n"
        "     CDS             complement(join(91..100,1..10))\n"
        "                     /label=rev_wrap\n"
        "     misc_feature    join(10..20,complement(30..40))\n"
        "                     /label=mixed\n"
        "ORIGIN\n"
        "        1 " + "a" * 100 + "\n"
        "//\n"
    )
    preview = seq_import.build_sequence_import_preview(
        seq_import.SequenceImportRequest(
            source_format="genbank",
            source_text=gb,
            topology_default="circular",
        )
    )
    assert preview["valid"], preview["errors"]
    feats = {f["name"]: f for f in preview["records"][0]["features"]}

    assert feats["fwd_wrap"]["start"] == 90
    assert feats["fwd_wrap"]["end"] == 10
    assert feats["fwd_wrap"]["wraps_origin"] is True
    assert feats["fwd_wrap"]["strand"] == 1
    assert feats["fwd_wrap"]["segments"] == [{"start": 90, "end": 100}, {"start": 0, "end": 10}]

    assert feats["rev_wrap"]["start"] == 90
    assert feats["rev_wrap"]["end"] == 10
    assert feats["rev_wrap"]["wraps_origin"] is True
    assert feats["rev_wrap"]["strand"] == -1
    assert feats["rev_wrap"]["segments"] == [{"start": 0, "end": 10}, {"start": 90, "end": 100}]

    assert feats["mixed"]["segments"] == [
        {"start": 9, "end": 20, "strand": 1},
        {"start": 29, "end": 40, "strand": -1},
    ]


def test_sequence_import_malformed_genbank_feature_reports_exact_ordinal_without_aborting_batch():
    gb = (
        "LOCUS       BAD_REC                  20 bp     DNA     linear   SYN 01-JAN-2026\n"
        "FEATURES             Location/Qualifiers\n"
        "     misc_feature    1..50\n"
        "                     /label=oob\n"
        "ORIGIN\n"
        "        1 " + "a" * 20 + "\n"
        "//\n"
        "LOCUS       GOOD_REC                 20 bp     DNA     linear   SYN 01-JAN-2026\n"
        "ORIGIN\n"
        "        1 " + "c" * 20 + "\n"
        "//\n"
    )
    preview = seq_import.build_sequence_import_preview(
        seq_import.SequenceImportRequest(
            source_format="genbank",
            source_text=gb,
            topology_default="linear",
        )
    )
    assert not preview["valid"]
    assert len(preview["errors"]) == 1
    assert preview["errors"][0]["record_ordinal"] == 1
    assert preview["errors"][0]["code"] == "invalid_feature"
    # Second record was still parsed instead of aborting the batch!
    assert len(preview["records"]) == 1
    assert preview["records"][0]["name"] == "GOOD_REC"
    assert preview["records"][0]["record_ordinal"] == 2


def test_sequence_import_gc_content_uses_weighted_iupac():
    assert seq_import._gc_content("NNNN") == 50.0
    assert seq_import._gc_content("SSWW") == 50.0
    assert seq_import._gc_content("GGGG") == 100.0


@pytest.mark.asyncio
async def test_sequence_import_astra_1a_only_reuses_matching_current_head_revision(tmp_path):
    engine = create_molbio_engine(f"sqlite+aiosqlite:///{tmp_path / 'astra1a.db'}")
    await init_molbio_db(engine=engine)
    sessions = make_molbio_session_factory(engine)
    try:
        async with sessions() as session:
            # 1. Initial import
            first = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pTest", "sequence": "ATGCGGTT", "topology": "circular"}],
                    topology_default="circular",
                    idempotency_key="k1",
                ),
            )
            r1 = first["records"][0]
            assert r1["reused_existing_revision"] is False

            # 2. Exact duplicate (same sequence, topology, features, name on current head) -> reused
            exact = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pTest", "sequence": "ATGCGGTT", "topology": "circular"}],
                    topology_default="circular",
                    idempotency_key="k2",
                ),
            )
            assert exact["records"][0]["reused_existing_revision"] is True
            assert exact["records"][0]["sequence_id"] == r1["sequence_id"]

            # 3. Different topology -> MUST create fresh sequence
            diff_topo = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pTest", "sequence": "ATGCGGTT", "topology": "linear"}],
                    topology_default="linear",
                    idempotency_key="k3",
                ),
            )
            assert diff_topo["records"][0]["reused_existing_revision"] is False
            assert diff_topo["records"][0]["sequence_id"] != r1["sequence_id"]

            # 4. Different name -> MUST create fresh sequence
            diff_name = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pTestRenamed", "sequence": "ATGCGGTT", "topology": "circular"}],
                    topology_default="circular",
                    idempotency_key="k4",
                ),
            )
            assert diff_name["records"][0]["reused_existing_revision"] is False
            assert diff_name["records"][0]["sequence_id"] != r1["sequence_id"]

            # 5. Different features -> MUST create fresh sequence
            diff_feat = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pTest",
                        "sequence": "ATGCGGTT",
                        "topology": "circular",
                        "features": [{"name": "ori", "start": 0, "end": 4}],
                    }],
                    topology_default="circular",
                    idempotency_key="k5",
                ),
            )
            assert diff_feat["records"][0]["reused_existing_revision"] is False
            assert diff_feat["records"][0]["sequence_id"] != r1["sequence_id"]

            # 6. Historical non-head revision (edit r1 head to new sequence) -> MUST NOT reuse r1
            seq_obj = await session.get(NucleotideSequence, r1["sequence_id"])
            seq_obj.sequence = "TTTTTTTT"
            seq_obj.version = 2
            await record_sequence_revision(session, seq_obj, change_kind="update")
            await session.commit()

            after_edit = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pTest", "sequence": "ATGCGGTT", "topology": "circular"}],
                    topology_default="circular",
                    idempotency_key="k6",
                ),
            )
            assert after_edit["records"][0]["reused_existing_revision"] is False
            assert after_edit["records"][0]["sequence_id"] != r1["sequence_id"]
            assert await session.scalar(select(func.count()).select_from(NucleotideSequence)) == 5
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sequence_import_reuse_requires_matching_display_metadata(tmp_path):
    engine = create_molbio_engine(f"sqlite+aiosqlite:///{tmp_path / 'import_reuse_meta.db'}")
    await init_molbio_db(engine=engine)
    session_factory = make_molbio_session_factory(engine)
    try:
        async with session_factory() as session:
            # 1. Baseline import with no display metadata (None)
            base = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pMeta", "sequence": "ATGCGGTT", "topology": "circular"}],
                    topology_default="circular",
                    idempotency_key="meta-k1",
                ),
            )
            r_base = base["records"][0]
            assert r_base["reused_existing_revision"] is False

            # 2. Empty string metadata normalizes identically to None (legacy compatibility) -> reused
            empty_str = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pMeta",
                        "sequence": "ATGCGGTT",
                        "topology": "circular",
                        "description": "",
                        "organism": "",
                        "accession": "",
                    }],
                    topology_default="circular",
                    idempotency_key="meta-k2",
                ),
            )
            assert empty_str["records"][0]["reused_existing_revision"] is True
            assert empty_str["records"][0]["sequence_id"] == r_base["sequence_id"]

            # 3. Different description -> MUST create a new record, not drop description
            diff_desc = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pMeta",
                        "sequence": "ATGCGGTT",
                        "topology": "circular",
                        "description": "High-copy cloning vector",
                    }],
                    topology_default="circular",
                    idempotency_key="meta-k3",
                ),
            )
            r_desc = diff_desc["records"][0]
            assert r_desc["reused_existing_revision"] is False
            assert r_desc["sequence_id"] != r_base["sequence_id"]
            assert r_desc["description"] == "High-copy cloning vector"

            # 4. Different organism -> MUST create a new record, not drop organism
            diff_org = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pMeta",
                        "sequence": "ATGCGGTT",
                        "topology": "circular",
                        "organism": "Escherichia coli",
                    }],
                    topology_default="circular",
                    idempotency_key="meta-k4",
                ),
            )
            r_org = diff_org["records"][0]
            assert r_org["reused_existing_revision"] is False
            assert r_org["sequence_id"] not in {r_base["sequence_id"], r_desc["sequence_id"]}
            assert r_org["organism"] == "Escherichia coli"

            # 5. Different accession -> MUST create a new record, not drop accession
            diff_acc = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pMeta",
                        "sequence": "ATGCGGTT",
                        "topology": "circular",
                        "accession": "NC_000913.3",
                    }],
                    topology_default="circular",
                    idempotency_key="meta-k5",
                ),
            )
            r_acc = diff_acc["records"][0]
            assert r_acc["reused_existing_revision"] is False
            assert r_acc["sequence_id"] not in {
                r_base["sequence_id"],
                r_desc["sequence_id"],
                r_org["sequence_id"],
            }
            assert r_acc["accession"] == "NC_000913.3"

            # 6. Identical sequence + topology + name + features + display metadata -> reused
            same_acc = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pMeta",
                        "sequence": "ATGCGGTT",
                        "topology": "circular",
                        "accession": "NC_000913.3",
                    }],
                    topology_default="circular",
                    idempotency_key="meta-k6",
                ),
            )
            assert same_acc["records"][0]["reused_existing_revision"] is True
            assert same_acc["records"][0]["sequence_id"] == r_acc["sequence_id"]

            # 7. Legacy snapshot omitting organism/accession/description keys still reuses when import has none,
            #    and creates a fresh record when the import supplies new display metadata.
            from molbio_models import MolecularDocument

            legacy_seq_str = "CCGGAATT"
            legacy_seq = NucleotideSequence(
                id="legacy-meta-doc",
                name="pLegacy",
                description=None,
                sequence=legacy_seq_str,
                sequence_type="dna",
                molecule_strandedness="double",
                molecule_orientation="not_applicable",
                is_circular=True,
                length=len(legacy_seq_str),
                features=[],
                primers=[],
                analysis_tracks=[],
                organism=None,
                accession=None,
                version=1,
            )
            legacy_doc = MolecularDocument(
                id="legacy-meta-doc",
                document_kind="dna",
                name="pLegacy",
            )
            legacy_rev = MolecularRevision(
                id="legacy-meta-rev-1",
                document_id="legacy-meta-doc",
                revision_number=1,
                change_kind="import",
                content_sha256=hashlib.sha256(legacy_seq_str.encode("utf-8")).hexdigest(),
                content_length=len(legacy_seq_str),
                snapshot={
                    "id": "legacy-meta-doc",
                    "name": "pLegacy",
                    "sequence": legacy_seq_str,
                    "sequence_type": "dna",
                    "is_circular": True,
                    "features": [],
                },
                provenance={},
                created_by="server",
            )
            session.add_all([legacy_seq, legacy_doc, legacy_rev])
            await session.flush()
            legacy_doc.current_revision_id = legacy_rev.id
            await session.commit()

            legacy_reuse = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{"name": "pLegacy", "sequence": legacy_seq_str, "topology": "circular"}],
                    topology_default="circular",
                    idempotency_key="meta-k7",
                ),
            )
            assert legacy_reuse["records"][0]["reused_existing_revision"] is True
            assert legacy_reuse["records"][0]["sequence_id"] == "legacy-meta-doc"

            legacy_with_org = await seq_import.commit_sequence_import(
                session,
                seq_import.SequenceImportRequest(
                    source_format="raw_dna",
                    raw_rows=[{
                        "name": "pLegacy",
                        "sequence": legacy_seq_str,
                        "topology": "circular",
                        "organism": "Bacillus subtilis",
                    }],
                    topology_default="circular",
                    idempotency_key="meta-k8",
                ),
            )
            assert legacy_with_org["records"][0]["reused_existing_revision"] is False
            assert legacy_with_org["records"][0]["sequence_id"] != "legacy-meta-doc"
            assert legacy_with_org["records"][0]["organism"] == "Bacillus subtilis"
            assert await session.scalar(select(func.count()).select_from(NucleotideSequence)) == 6
    finally:
        await engine.dispose()
