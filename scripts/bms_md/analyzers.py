from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Protocol, cast

DEFAULT_MAX_SPECIALIZED_POINTS = 10_000

# Comprehensive AMBER / CHARMM / GROMACS solvent, ion, and virtual-site exclusions
# (MDAnalysis resname matching is exact and case-sensitive).
_COMMON_SOLVENT_AND_ION_EXCLUSION = (
    "not name H* and not name EP* MW LP* "
    "and not protein and not nucleic "
    "and not resname SOL WAT HOH TIP3 TIP3P TIP4 TIP4P T3P T4P TP3 OPC SPC SPCE "
    "NA CL Na+ Cl- NA+ CL- K K+ SOD CLA POT "
    "MG MG2+ MN MN2+ ZN ZN2+ CA CA2+ LI RB CS BR IOD"
)


@dataclass(frozen=True)
class AnalyzerContext:
    replica: int
    chemistry_profile_id: str | None
    system_class: str | None


class PreparedAnalyzer(Protocol):
    analyzer_id: str

    def sample(self, source_frame: int, time_ps: float) -> dict[str, Any]: ...

    def result(self) -> dict[str, Any]: ...


class PairDistanceAnalyzer:
    def __init__(
        self,
        *,
        analyzer_id: str,
        group_a: Any,
        group_b: Any,
        cutoff_angstrom: float,
        definition: str,
        selection_a: str,
        selection_b: str,
        max_points: int = DEFAULT_MAX_SPECIALIZED_POINTS,
    ) -> None:
        self.analyzer_id = analyzer_id
        self.group_a = group_a
        self.group_b = group_b
        self.cutoff_angstrom = cutoff_angstrom
        self.definition = definition
        self.selection_a = selection_a
        self.selection_b = selection_b
        self.max_points = max(1, int(max_points))
        self._points: list[dict[str, Any]] = []

    def sample(self, source_frame: int, time_ps: float) -> dict[str, Any]:
        """Compute PBC minimum-image distances in the ORIGINAL unrotated box frame (must run before align.alignto)."""
        from MDAnalysis.lib.distances import distance_array  # pyright: ignore[reportMissingImports]

        dims = self.group_a.universe.dimensions
        box = dims if (dims is not None and len(dims) >= 3 and all(float(v) > 0.0 for v in dims[:3])) else None
        distances = distance_array(
            self.group_a.positions,
            self.group_b.positions,
            box=box,
        )
        minimum = float(distances.min())
        contacts = int((distances <= self.cutoff_angstrom).sum())
        point = {
            "source_frame": int(source_frame),
            "time_ps": float(time_ps),
            "minimum_distance_angstrom": minimum,
            "contact_count": contacts,
        }
        if len(self._points) < self.max_points:
            self._points.append(point)
        return point

    def result(self) -> dict[str, Any]:
        return {
            "analyzer_id": self.analyzer_id,
            "status": "completed",
            "definition": self.definition,
            "cutoff_angstrom": self.cutoff_angstrom,
            "selection_a": self.selection_a,
            "selection_b": self.selection_b,
            "points": self._points,
        }


def _selection(universe: Any, expression: str) -> Any:
    return universe.select_atoms(expression)


def _protein_chains(universe: Any, protein: Any) -> list[Any]:
    """Identify distinct protein chains via segments (TPR/PDB) or residue-index/fragment splits."""
    segments = [
        segment.atoms.select_atoms("protein and not name H*")
        for segment in protein.segments
        if segment.atoms.select_atoms("protein and not name H*").n_atoms
    ]
    if len(segments) >= 2:
        return segments
    # Fallback when topology has covalent bonds (TPR) or distinct chainIDs on one segment:
    try:
        chain_ids = sorted({str(c).strip() for c in getattr(protein, "chainIDs", ()) if str(c).strip()})
        if len(chain_ids) >= 2:
            groups = [protein.select_atoms(f"chainID {cid}") for cid in chain_ids]
            groups = [g for g in groups if g.n_atoms]
            if len(groups) >= 2:
                return groups
    except Exception:
        pass
    try:
        if hasattr(universe, "bonds") and len(universe.bonds) > 0:
            frags = [
                f.select_atoms("protein and not name H*")
                for f in protein.fragments
                if f.select_atoms("protein and not name H*").n_atoms >= 5
            ]
            if len(frags) >= 2:
                return frags
    except Exception:
        pass
    return segments


def prepare_specialized_analyzers(
    universe: Any,
    manifest: Mapping[str, Any],
    *,
    max_points: int = DEFAULT_MAX_SPECIALIZED_POINTS,
) -> tuple[list[PreparedAnalyzer], list[dict[str, Any]]]:
    raw_config = manifest.get("config")
    config = cast(Mapping[str, Any], raw_config) if isinstance(raw_config, Mapping) else {}
    prepared: list[PreparedAnalyzer] = []
    states: list[dict[str, Any]] = []

    protein = _selection(universe, "protein and not name H*")
    protein_chains = _protein_chains(universe, protein)
    if len(protein_chains) >= 2:
        remaining_indices = [int(index) for chain in protein_chains[1:] for index in chain.indices]
        prepared.append(
            PairDistanceAnalyzer(
                analyzer_id="protein_interface_contacts_v1",
                group_a=protein_chains[0],
                group_b=universe.atoms[remaining_indices],
                cutoff_angstrom=4.5,
                definition="heavy-atom inter-chain contacts; first protein chain/segment versus remaining protein chains",
                selection_a="protein chain 0",
                selection_b="protein chains 1..n",
                max_points=max_points,
            )
        )
    else:
        states.append(
            {
                "analyzer_id": "protein_interface_contacts_v1",
                "status": "not_applicable",
                "reason": "fewer than two protein chains/segments",
            }
        )

    nucleic = _selection(universe, "nucleic and not name H*")
    if protein.n_atoms and nucleic.n_atoms:
        prepared.append(
            PairDistanceAnalyzer(
                analyzer_id="protein_nucleic_contacts_v1",
                group_a=protein,
                group_b=nucleic,
                cutoff_angstrom=4.5,
                definition="protein-nucleic heavy-atom contacts; geometry packages such as Curves+/3DNA are not implied",
                selection_a="protein",
                selection_b="nucleic",
                max_points=max_points,
            )
        )
    else:
        states.append(
            {
                "analyzer_id": "protein_nucleic_contacts_v1",
                "status": "not_applicable",
                "reason": "protein and nucleic selections are both required",
            }
        )

    ligand = _selection(universe, _COMMON_SOLVENT_AND_ION_EXCLUSION)
    if protein.n_atoms and ligand.n_atoms:
        prepared.append(
            PairDistanceAnalyzer(
                analyzer_id="ligand_nucleotide_contacts_v1",
                group_a=protein,
                group_b=ligand,
                cutoff_angstrom=4.5,
                definition="protein to non-polymer, non-solvent, non-common-ion heavy-atom contacts",
                selection_a="protein",
                selection_b="not protein and not nucleic and not common solvent/ion/virtual-site",
                max_points=max_points,
            )
        )
    else:
        states.append(
            {
                "analyzer_id": "ligand_nucleotide_contacts_v1",
                "status": "not_applicable",
                "reason": "no admitted non-polymer ligand selection",
            }
        )

    metals = _selection(
        universe,
        "(not protein and not nucleic) and (resname MG MG2+ MN MN2+ ZN ZN2+ FE FE2+ FE3+ CO NI CU CA CA2+ or name MG MN ZN FE CO NI CU CA)",
    )
    coordinating = _selection(universe, "(protein or nucleic) and (name O* or name N* or name S*)")
    if metals.n_atoms and coordinating.n_atoms:
        prepared.append(
            PairDistanceAnalyzer(
                analyzer_id="metal_coordination_v1",
                group_a=metals,
                group_b=coordinating,
                cutoff_angstrom=3.0,
                definition="transition/divalent metal to protein/nucleic O/N/S coordination candidates",
                selection_a="common transition/divalent metals",
                selection_b="protein or nucleic O/N/S atoms",
                max_points=max_points,
            )
        )
    else:
        states.append(
            {
                "analyzer_id": "metal_coordination_v1",
                "status": "not_applicable",
                "reason": "no admitted metal and coordinating-atom selections",
            }
        )

    for contact in (config.get("analysis") or {}).get("contacts", []):
        name = contact["name"]
        try:
            group_a = _selection(universe, contact["selection_a"])
            group_b = _selection(universe, contact["selection_b"])
            if not group_a.n_atoms or not group_b.n_atoms:
                states.append({"analyzer_id": name, "status": "not_applicable", "reason": "empty contact selection"})
                continue
            prepared.append(
                PairDistanceAnalyzer(
                    analyzer_id=name,
                    group_a=group_a,
                    group_b=group_b,
                    cutoff_angstrom=contact["cutoff_angstrom"],
                    definition="explicit selected-atom pair distances and contacts",
                    selection_a=contact["selection_a"],
                    selection_b=contact["selection_b"],
                    max_points=max_points,
                )
            )
        except Exception as exc:
            states.append({"analyzer_id": name, "status": "failed", "reason": str(exc)})
    return prepared, states


def read_xvg(path):
    """Read native numerical columns without guessing coordinate semantics."""
    import math

    rows = []
    with path.open() as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith(("#", "@")):
                continue
            row = [float(value) for value in line.split()]
            if not row or not all(math.isfinite(value) for value in row):
                raise ValueError("non-finite native XVG value")
            if rows and len(row) != len(rows[0]):
                raise ValueError("inconsistent native XVG columns")
            rows.append(row)
    return rows


def pull_coordinate_reports(path, coordinates, *, replica, max_points=2000):
    import numpy as np

    rows = read_xvg(path)
    reports = []
    for coordinate in coordinates:
        column = coordinate["column"]
        if type(column) is not int or column < 1:
            raise ValueError("pull column must be a zero-based value column, not time")
        values = np.asarray([row[column] for row in rows], dtype=float)
        counts, edges = np.histogram(values, bins=50) if len(values) else ([], [])
        indices = np.linspace(0, len(rows) - 1, min(len(rows), max_points), dtype=int)
        reports.append(
            {
                **coordinate,
                "replica": replica,
                "status": "completed",
                "dimension": 1,
                "time_unit": "ps",
                "sample_count": len(rows),
                "points": [{"time_ps": rows[i][0], "value": rows[i][column]} for i in indices],
                "histogram": {
                    "edges": list(map(float, edges)),
                    "counts": list(map(int, counts)),
                    "sample_count": len(rows),
                    "normalization": "count",
                },
            }
        )
    return reports
