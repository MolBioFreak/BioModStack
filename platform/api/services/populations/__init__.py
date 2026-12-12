"""BMS Unified Population Projection, Coordinate Geometry, Definitions, and Sensitivity.

Frozen 2E <-> 2F contract (CONTRACTS.md section 7):
  - POPULATION_PROJECTION_SCHEMA
  - PopulationProjectionResult
  - validate_population_definition
  - project_population_observations
  - compute_source_fingerprints
  - compare_population_sensitivity
"""

from .definitions import (
    DEFAULT_OTHER_LABEL,
    DEFAULT_UNKNOWN_LABEL,
    POPULATION_DEFINITION_SCHEMA,
    PopulationDefinitionError,
    classify_value,
    serialize_population_definition,
    validate_population_definition,
)
from .geometry import (
    GEOMETRY_MAPPING_REVISION,
    AtomRecord,
    GeometryError,
    GeometryMeasurement,
    MissingPeriodicBoxError,
    StructureFrame,
    compute_angle,
    compute_dihedral,
    compute_distance,
    compute_rmsd,
    convert_unit,
    evaluate_geometry_observable,
    extract_contact_pairs,
    iter_structure_frames,
    kabsch_superpose_proper,
    load_structure_frame,
    minimum_image_displacement,
    normalize_box_matrix,
    structure_frame_from_dict,
    unwrap_trajectory_coords,
    wrap_periodic_angle,
)
from .projection import (
    POPULATION_PROJECTION_SCHEMA,
    PopulationProjectionResult,
    compute_source_fingerprints,
    project_population_observations,
    reclassify_projection,
)
from .sensitivity import (
    POPULATION_SENSITIVITY_SCHEMA,
    compare_population_sensitivity,
)

__all__ = [
    "DEFAULT_OTHER_LABEL",
    "DEFAULT_UNKNOWN_LABEL",
    "GEOMETRY_MAPPING_REVISION",
    "POPULATION_DEFINITION_SCHEMA",
    "POPULATION_PROJECTION_SCHEMA",
    "POPULATION_SENSITIVITY_SCHEMA",
    "AtomRecord",
    "GeometryError",
    "GeometryMeasurement",
    "MissingPeriodicBoxError",
    "PopulationDefinitionError",
    "PopulationProjectionResult",
    "StructureFrame",
    "classify_value",
    "compare_population_sensitivity",
    "compute_angle",
    "compute_dihedral",
    "compute_distance",
    "compute_rmsd",
    "compute_source_fingerprints",
    "convert_unit",
    "evaluate_geometry_observable",
    "extract_contact_pairs",
    "iter_structure_frames",
    "kabsch_superpose_proper",
    "load_structure_frame",
    "minimum_image_displacement",
    "normalize_box_matrix",
    "project_population_observations",
    "reclassify_projection",
    "serialize_population_definition",
    "structure_frame_from_dict",
    "unwrap_trajectory_coords",
    "validate_population_definition",
    "wrap_periodic_angle",
]
