"""Native request DTOs shared by submission and dependency-only provisioning.

Dependency projections are metadata, not executable requests or staged inputs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_validator, model_validator
from services.conformational_mapping.bioemu2_contract import (
    BIOEMU2_BACKEND,
    BioEmu2ContractError,
    normalize_cm_bioemu2_settings,
)
from schemas import ExecutionPolicy
from services.conformational_mapping.contracts import FeaturePolicy, validate_feature_policy
from services.conformational_mapping.frustratometer_adapter import (
    FrustratometerAdapterError,
    default_cm_frustratometer_settings,
    normalize_cm_frustratometer_settings,
)


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    execution_target_id: str | None = Field(default=None, min_length=1, max_length=160)
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    notes: str = Field(default="", max_length=4000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    backend: Literal["protenix_v2_ensemble", "opendde_v2_ensemble", "bioemu2_ensemble", "confornets", "external_import"]
    ordered_seeds: list[int] = Field(min_length=1)
    samples_per_seed: int = Field(ge=1, le=100)
    feature_policy: Annotated[dict[str, Any], WithJsonSchema(FeaturePolicy.model_json_schema())]
    runtime_policy: dict[str, Any]
    analysis_policy: dict[str, Any]
    registered_snapshot_id: str | None = None
    # The wire name stays plural for compatibility with the launcher contract.
    # External import is nevertheless singular in authority: exactly one item
    # is accepted by this bounded collection.
    registered_artifact_ids: list[str] = Field(default_factory=list, max_length=1)
    registered_sequence_id: str | None = None
    registered_reference_ids: list[str] = Field(default_factory=list, max_length=2)
    registered_checkpoint_id: str | None = None
    registered_config_id: str | None = None
    registered_transfer_id: str | None = None
    confornets: dict[str, Any] | None = None
    opendde: dict[str, Any] | None = None
    bioemu2: dict[str, Any] | None = None
    state_landscape_comparison: dict[str, Any] | None = None
    frustratometer_requiredness: Literal['required', 'optional', 'disabled'] = 'required'
    frustratometer_selection: dict[str, Any] | None = None
    frustratometer_settings: dict[str, Any] | None = Field(
        default_factory=default_cm_frustratometer_settings
    )

    @field_validator("feature_policy")
    @classmethod
    def _feature_policy(cls, value: dict[str, Any]) -> dict[str, Any]:
        validate_feature_policy(value)
        return value  # Validation/discovery must not rewrite immutable request bytes.

    @field_validator('bioemu2', mode='before')
    @classmethod
    def _validate_bioemu2_settings(cls, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        try:
            return normalize_cm_bioemu2_settings(value)
        except BioEmu2ContractError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator('frustratometer_settings', mode='before')
    @classmethod
    def _validate_frustratometer_settings(cls, value: Any) -> dict[str, Any] | None:
        if value is None:
            return None
        try:
            return normalize_cm_frustratometer_settings(value)
        except FrustratometerAdapterError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode='after')
    def _validate_backend_controls(self) -> 'SubmitRequest':
        if self.backend == BIOEMU2_BACKEND:
            if self.bioemu2 is None:
                self.bioemu2 = normalize_cm_bioemu2_settings(None)
        elif self.bioemu2 is not None:
            raise ValueError('bioemu2 settings are only valid for bioemu2_ensemble')
        return self

@dataclass(frozen=True)
class NativeWorkflowDependencyRequest:
    """Server-normalized selection for the shared SelectedExecutionPlan owner.

    input_bindings are declared identities, not materialization receipts. Actual
    launch still validates source bytes and scientific admission at its owner.
    """

    model_id: str
    mode: str
    requested_params: dict[str, Any]
    effective_params: dict[str, Any]
    entrypoint: str
    input_bindings: tuple[dict[str, Any], ...] = ()
