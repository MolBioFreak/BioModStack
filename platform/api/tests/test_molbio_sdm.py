from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import func, select

from molbio_database import (
    create_molbio_engine,
    get_molbio_session,
    init_molbio_db,
    make_molbio_session_factory,
)
from molbio_models import (
    MolecularOperation,
    MolecularOperationInput,
    MolecularOperationOutput,
    MolecularRevision,
    NucleotideSequence,
    Primer,
)
from routers.molbio_sdm import router as sdm_router
from services.molbio_ops import reverse_complement
from services.molbio_persistence import record_sequence_revision


# Synthetic 300-bp circular plasmid with an in-frame CDS starting at 0-based index 30 (1-based 31):
# Codon 1..44 = 132 bp, Codon 45 (AAG = K) at 1-based 163..165, Codon 67 (TAC = Y) at 1-based 229..231
_UPSTREAM = "GCTAGCTAGCTACGATCGATCGATCGATCG"  # 30 bp
_CDS_PREFIX = (
    "ATG" + "GCT" * 43  # codons 1..44 (132 bp) -> 1-based 31..162
    + "AAG"             # codon 45 (K) -> 1-based 163..165
    + "GCA" * 21        # codons 46..66 (63 bp) -> 1-based 166..228
    + "TAC"             # codon 67 (Y) -> 1-based 229..231
    + "GGC" * 10        # codons 68..77 (30 bp) -> 1-based 232..261
    + "TAA"             # codon 78 (*) -> 1-based 262..264
)
_DOWNSTREAM = "CGATCGATCGATCGAATTCGCTAGCTAGCTAGTCAG"  # 36 bp -> total 300 bp
SAMPLE_PLASMID = _UPSTREAM + _CDS_PREFIX + _DOWNSTREAM
SAMPLE_FEATURES = [
    {
        "id": "cds-sfgfp",
        "name": "sfGFP",
        "type": "CDS",
        "start": 30,
        "end": 264,
        "strand": 1,
        "segments": [{"start": 30, "end": 264}],
        "qualifiers": {"translation": "M" + "A" * 43 + "K" + "A" * 21 + "Y" + "G" * 10},
    }
]


@pytest_asyncio.fixture
async def sdm_store(tmp_path):
    engine = create_molbio_engine(f"sqlite+aiosqlite:///{tmp_path / 'molbio_sdm.db'}")
    await init_molbio_db(engine=engine)
    factory = make_molbio_session_factory(engine)
    async with factory() as session:
        parent = NucleotideSequence(
            id="parent-sfgfp",
            name="pET28a-sfGFP",
            description="Wild-type sfGFP test plasmid",
            sequence=SAMPLE_PLASMID,
            sequence_type="dna",
            molecule_strandedness="double",
            molecule_orientation="both",
            is_circular=True,
            length=len(SAMPLE_PLASMID),
            features=SAMPLE_FEATURES,
            primers=[],
            analysis_tracks=[],
            version=1,
        )
        session.add(parent)
        rev = await record_sequence_revision(session, parent, change_kind="create")
        await session.commit()
        parent_rev_id = rev.id
    try:
        yield factory, parent_rev_id
    finally:
        await engine.dispose()


def _make_app(factory) -> FastAPI:
    app = FastAPI()
    app.include_router(sdm_router)

    async def override_session():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_molbio_session] = override_session
    return app


@pytest.mark.asyncio
async def test_sdm_q5_codon_swap_y67h_and_viennarna_qc(sdm_store):
    factory, _ = sdm_store
    app = _make_app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence_id": "parent-sfgfp",
                "strategy": "q5",
                "host_organism": "ecoli",
                "edits": [
                    {
                        "kind": "codon_swap",
                        "feature_name": "sfGFP",
                        "codon_index_1based": 67,
                        "target_aa": "H",
                    }
                ],
                "target_tm_c": 60.0,
            },
        )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["strategy"] == "q5"
    assert body["host_organism"] == "ecoli"
    assert body["mutant_length"] == len(SAMPLE_PLASMID)
    assert "Y67H" in body["mutant_name"]

    summary = body["edit_summaries"][0]
    assert summary["wt_bases"] == "TAC"
    assert summary["mut_bases"] == "CAC"  # minimal 1 mismatch from TAC -> CAC
    assert summary["wt_aa"] == "Y"
    assert summary["mut_aa"] == "H"
    assert summary["cds_impact"] == "missense"
    assert summary["mismatches"] == 1
    assert len(summary["codon_alternatives"]) == 2  # CAC, CAT

    # Verify mutant sequence has CAC at 1-based 229..231
    assert body["mutant_sequence"][228:231] == "CAC"

    # Stale /translation should be dropped from remapped CDS
    cds = body["remapped_features"][0]
    assert "translation" not in (cds.get("qualifiers") or {})

    # Verify Q5 back-to-back primers & ViennaRNA thermo QC
    pair = body["primers"][0]
    assert pair["strategy"] == "q5"
    assert pair["forward_sequence"].startswith("CAC")
    assert pair["forward_tm_nn"] >= 55.0
    assert pair["reverse_tm_nn"] >= 55.0
    assert pair["recommended_ta_c"] <= 72.0
    assert pair["quikchange_tm_c"] is None
    assert pair["forward_hairpin_dg"] is not None
    assert pair["reverse_hairpin_dg"] is not None
    assert pair["forward_homodimer_dg"] is not None
    assert pair["reverse_homodimer_dg"] is not None
    assert pair["heterodimer_dg"] is not None
    assert "Name,Sequence,Scale,Purification\n" in body["idt_csv"]
    assert "Q5" in body["protocol_summary"]["kit"]


@pytest.mark.asyncio
async def test_sdm_quikchange_stop_codon_k45_and_degenerate_nnk(sdm_store):
    factory, _ = sdm_store
    app = _make_app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        stop_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "name": "sfGFP_test",
                "is_circular": True,
                "features": SAMPLE_FEATURES,
                "strategy": "quikchange",
                "host_organism": "ecoli",
                "edits": [
                    {
                        "kind": "codon_swap",
                        "feature_name": "sfGFP",
                        "codon_index_1based": 45,
                        "target_aa": "*",
                    }
                ],
            },
        )
        nnk_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "name": "sfGFP_test",
                "is_circular": True,
                "features": SAMPLE_FEATURES,
                "strategy": "q5",
                "host_organism": "ecoli",
                "edits": [
                    {
                        "kind": "degenerate_codon",
                        "feature_name": "sfGFP",
                        "codon_index_1based": 67,
                        "target_codon": "NNK",
                    }
                ],
            },
        )

    assert stop_res.status_code == 200, stop_res.text
    stop_body = stop_res.json()
    assert stop_body["edit_summaries"][0]["wt_aa"] == "K"
    assert stop_body["edit_summaries"][0]["mut_aa"] == "*"
    assert stop_body["edit_summaries"][0]["cds_impact"] == "nonsense"
    assert stop_body["edit_summaries"][0]["mut_bases"] == "TAG"  # 1 mismatch from AAG -> TAG
    qc_pair = stop_body["primers"][0]
    assert qc_pair["strategy"] == "quikchange"
    assert qc_pair["quikchange_tm_c"] is not None
    assert qc_pair["reverse_sequence"] == reverse_complement(qc_pair["forward_sequence"])
    assert "QuikChange" in stop_body["protocol_summary"]["kit"]

    assert nnk_res.status_code == 200, nnk_res.text
    nnk_body = nnk_res.json()
    assert nnk_body["edit_summaries"][0]["mut_bases"] == "NNK"
    assert nnk_body["edit_summaries"][0]["cds_impact"] == "degenerate"
    assert nnk_body["primers"][0]["forward_sequence"].startswith("NNK")
    assert any("degenerate" in w.lower() for w in nnk_body["primers"][0]["warnings"])


@pytest.mark.asyncio
async def test_sdm_insertion_circular_origin_deletion_and_multisite_proximity(sdm_store):
    factory, _ = sdm_store
    app = _make_app(factory)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Insertion of 36 bp (tests split across fwd/rev 5' tails in Q5)
        ins_seq = "CATCACCATCACCATCACGGAAGCGGAGGAAGCGGA"
        ins_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "is_circular": True,
                "features": SAMPLE_FEATURES,
                "strategy": "q5",
                "edits": [{"kind": "insertion", "position_1based": 262, "insert_bases": ins_seq}],
            },
        )
        # Deletion wrapping across circular origin: 1-based 296..5 (10 bp: last 5 + first 5)
        del_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "is_circular": True,
                "strategy": "q5",
                "edits": [{"kind": "deletion", "position_1based": 296, "end_1based": 5}],
            },
        )
        # Multi-site within 15 bp -> advisory emitted, never blocked
        multi_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "is_circular": True,
                "strategy": "q5",
                "edits": [
                    {"kind": "substitution", "position_1based": 100, "replacement_bases": "C"},
                    {"kind": "substitution", "position_1based": 108, "replacement_bases": "T"},
                ],
            },
        )

    assert ins_res.status_code == 200, ins_res.text
    ins_body = ins_res.json()
    assert ins_body["mutant_length"] == len(SAMPLE_PLASMID) + len(ins_seq)
    assert ins_seq in ins_body["mutant_sequence"]
    assert ins_body["edit_summaries"][0]["cds_impact"] == "in_frame_insertion"
    assert ins_body["remapped_features"][0]["end"] == 264 + len(ins_seq)

    assert del_res.status_code == 200, del_res.text
    del_body = del_res.json()
    assert del_body["mutant_length"] == len(SAMPLE_PLASMID) - 10
    assert del_body["mutant_sequence"] == SAMPLE_PLASMID[5:295]

    assert multi_res.status_code == 200, multi_res.text
    multi_body = multi_res.json()
    assert len(multi_body["primers"]) == 2
    assert any("within" in adv and "15 bp" in adv for adv in multi_body["advisories"])


@pytest.mark.asyncio
async def test_sdm_rebase_differential_restriction_diff_and_type_iis(sdm_store):
    factory, _ = sdm_store
    app = _make_app(factory)
    # Build a template where mutating 1 base creates a BsaI site (GGTCTC) and destroys an EcoRI site (GAATTC)
    # Place GAATTC at 1-based 101..106 and GGTCCC at 1-based 151..156
    template = "A" * 50 + "CGATCGATCGATCGATCGATCGATCGATCGATCGATCGATCGATCGATCG" + "GAATTC" + "C" * 44 + "GGTCCC" + "T" * 94
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": template,
                "is_circular": True,
                "strategy": "q5",
                "edits": [
                    {"kind": "substitution", "position_1based": 101, "replacement_bases": "C"},  # destroys EcoRI
                    {"kind": "substitution", "position_1based": 155, "replacement_bases": "T"},  # creates BsaI (GGTCTC)
                ],
            },
        )
    assert res.status_code == 200, res.text
    diff = res.json()["restriction_diff"]
    destroyed_ids = {s["enzyme_id"] for s in diff["sites_destroyed"]}
    created_ids = {s["enzyme_id"] for s in diff["sites_created"]}
    type_iis_ids = {s["enzyme_id"] for s in diff["type_iis_created"]}
    assert "EcoRI" in destroyed_ids
    assert "BsaI" in created_ids
    assert "BsaI" in type_iis_ids
    assert any("Type IIS" in adv and "BsaI" in adv for adv in res.json()["advisories"])


@pytest.mark.asyncio
async def test_sdm_save_persists_construct_primers_and_enforces_idempotency(sdm_store):
    factory, parent_rev_id = sdm_store
    app = _make_app(factory)
    save_payload = {
        "sequence_id": "parent-sfgfp",
        "parent_revision_id": parent_rev_id,
        "mutant_name": "pET28a-sfGFP_Y67H",
        "strategy": "q5",
        "host_organism": "ecoli",
        "edits": [
            {
                "kind": "codon_swap",
                "feature_name": "sfGFP",
                "codon_index_1based": 67,
                "target_aa": "H",
            }
        ],
        "save_primers": True,
        "idempotency_key": "sdm-save-y67h-1",
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/molbio/sdm/save", json=save_payload)
        replay = await client.post("/api/molbio/sdm/save", json=save_payload)
        conflict = await client.post(
            "/api/molbio/sdm/save",
            json={**save_payload, "mutant_name": "pET28a-sfGFP_Y67H_different"},
        )

    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()
    assert conflict.status_code == 409

    saved = first.json()
    assert saved["mutant_name"] == "pET28a-sfGFP_Y67H"
    assert len(saved["saved_primer_ids"]) == 2
    assert saved["reopen_href"] == f"/designer?molbio_sequence_id={saved['sequence_id']}"

    # Verify DB readback across sequences, revisions, operations, edges, and primers
    async with factory() as session:
        seq = await session.get(NucleotideSequence, saved["sequence_id"])
        assert seq is not None
        assert seq.name == "pET28a-sfGFP_Y67H"
        assert seq.parent_id == "parent-sfgfp"
        assert seq.operation == "sdm"
        assert seq.sequence[228:231] == "CAC"

        rev = await session.get(MolecularRevision, saved["revision_id"])
        assert rev is not None
        assert rev.document_id == saved["sequence_id"]
        assert rev.change_kind == "sdm"
        assert rev.operation_id == saved["operation_id"]

        op = await session.get(MolecularOperation, saved["operation_id"])
        assert op is not None
        assert op.operation_kind == "sdm"

        inputs = list((await session.scalars(select(MolecularOperationInput).where(MolecularOperationInput.operation_id == op.id))).all())
        outputs = list((await session.scalars(select(MolecularOperationOutput).where(MolecularOperationOutput.operation_id == op.id))).all())
        assert len(inputs) == 1 and inputs[0].revision_id == parent_rev_id
        assert len(outputs) == 1 and outputs[0].revision_id == rev.id

        primers = list((await session.scalars(select(Primer).where(Primer.target_sequence_id == seq.id))).all())
        assert len(primers) == 2
        assert await session.scalar(select(func.count()).select_from(MolecularOperation)) == 1


@pytest.mark.asyncio
async def test_sdm_feature_remapping_preserves_origin_wrapping_and_disruption_metadata(sdm_store):
    factory, _ = sdm_store
    app = _make_app(factory)
    features_with_wrapping = [
        *SAMPLE_FEATURES,
        {
            "id": "ori-wrap-fwd",
            "name": "OriWrapFwd",
            "type": "misc_feature",
            "start": 290,
            "end": 15,
            "strand": 1,
            "wraps_origin": True,
        },
        {
            "id": "ori-wrap-rev",
            "name": "OriWrapRev",
            "type": "CDS",
            "start": 285,
            "end": 12,
            "strand": -1,
            "wraps_origin": True,
            "segments": [{"start": 0, "end": 12}, {"start": 285, "end": 300}],
            "qualifiers": {"translation": "MWRAP"},
        },
        {
            "id": "mixed-comp",
            "name": "MixedComp",
            "type": "misc_feature",
            "start": 5,
            "end": 25,
            "strand": 1,
            "segments": [
                {"start": 5, "end": 12, "strand": 1},
                {"start": 18, "end": 25, "strand": -1},
            ],
        },
    ]

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. Frameshift 1-bp deletion inside sfGFP (1-based pos 100 -> 0-based [99, 100))
        del_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "is_circular": True,
                "features": features_with_wrapping,
                "strategy": "q5",
                "edits": [{"kind": "deletion", "position_1based": 100, "end_1based": 100}],
            },
        )
        # 2. Frameshift 1-bp insertion inside sfGFP (1-based pos 100)
        ins_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "is_circular": True,
                "features": features_with_wrapping,
                "strategy": "q5",
                "edits": [{"kind": "insertion", "position_1based": 100, "insert_bases": "A"}],
            },
        )
        # 3. 5'-end truncation deletion removing first 4 bases of sfGFP ([30, 34))
        trunc_res = await client.post(
            "/api/molbio/sdm/design",
            json={
                "sequence": SAMPLE_PLASMID,
                "is_circular": True,
                "features": features_with_wrapping,
                "strategy": "q5",
                "edits": [{"kind": "deletion", "position_1based": 29, "end_1based": 34}],
            },
        )

    assert del_res.status_code == 200, del_res.text
    del_body = del_res.json()
    del_feats = {f["name"]: f for f in del_body["remapped_features"]}
    assert "OriWrapFwd" in del_feats
    assert del_feats["OriWrapFwd"]["segments"] == [{"start": 289, "end": 299}, {"start": 0, "end": 15}]
    assert del_feats["OriWrapFwd"]["strand"] == 1
    assert (del_feats["OriWrapFwd"].get("provenance") or {}).get("mapping_status") is None
    del_mut = del_body["mutant_sequence"]
    assert "".join(del_mut[s["start"]:s["end"]] for s in del_feats["OriWrapFwd"]["segments"]) == (
        SAMPLE_PLASMID[290:300] + SAMPLE_PLASMID[0:15]
    )

    assert "OriWrapRev" in del_feats
    assert del_feats["OriWrapRev"]["segments"] == [{"start": 0, "end": 12}, {"start": 284, "end": 299}]
    assert del_feats["OriWrapRev"]["strand"] == -1
    assert del_feats["OriWrapRev"]["qualifiers"].get("translation") == "MWRAP"

    assert "MixedComp" in del_feats
    assert del_feats["MixedComp"]["segments"] == [
        {"start": 5, "end": 12, "strand": 1},
        {"start": 18, "end": 25, "strand": -1},
    ]

    del_cds = del_feats["sfGFP"]
    assert del_cds["provenance"]["mapping_status"] == "disrupted"
    assert "translation" not in del_cds["qualifiers"]
    assert del_cds["qualifiers"]["codon_start"] == ["1"]

    assert ins_res.status_code == 200, ins_res.text
    ins_body = ins_res.json()
    ins_feats = {f["name"]: f for f in ins_body["remapped_features"]}
    assert ins_feats["OriWrapFwd"]["segments"] == [{"start": 291, "end": 301}, {"start": 0, "end": 15}]
    assert ins_feats["sfGFP"]["provenance"]["mapping_status"] == "disrupted"
    assert "translation" not in ins_feats["sfGFP"]["qualifiers"]
    assert ins_feats["sfGFP"]["qualifiers"]["codon_start"] == ["1"]

    assert trunc_res.status_code == 200, trunc_res.text
    trunc_body = trunc_res.json()
    trunc_feats = {f["name"]: f for f in trunc_body["remapped_features"]}
    assert trunc_feats["OriWrapFwd"]["segments"] == [{"start": 284, "end": 294}, {"start": 0, "end": 15}]
    assert trunc_feats["sfGFP"]["provenance"]["mapping_status"] == "truncated"
    assert trunc_feats["sfGFP"]["qualifiers"]["codon_start"] == ["3"]
    assert "translation" not in trunc_feats["sfGFP"]["qualifiers"]
