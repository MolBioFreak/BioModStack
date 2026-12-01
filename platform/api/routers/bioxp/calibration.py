"""Fixed-path settings relay, retaining the full native projection."""
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator
from typing import Annotated, Literal
from services.bioxp.calibration_models import CalibrationSettingsRequest
from services.bioxp.errors import ConnectionStateError, RobotResponseError, RobotTransportError
from services.bioxp.runtime import BioXpRuntime
from .dependencies import get_bioxp_runtime, require_bioxp_mutation_access
from .operator_controls import _translate_robot_error

router = APIRouter(dependencies=[Depends(require_bioxp_mutation_access)])

class CalibrationDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    decision: Literal["accept", "restore"]


@router.get("/calibration-settings/runs/{run_id}")
async def read_calibration_run(
    run_id: str, expected_connection_generation: int = Query(ge=0),
    runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    try:
        return await runtime.connection.request_active_v2_query(
            "calibration_run", expected_generation=expected_connection_generation,
            path_params={"run_id": run_id})
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


@router.post("/calibration-settings/runs/{run_id}/decision")
async def decide_calibration_run(
    run_id: str, request: CalibrationDecisionRequest,
    runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    try:
        return await runtime.connection.request_active(
            "calibration_run_decision", expected_generation=request.expected_connection_generation,
            require_fresh=False, path_params={"run_id": run_id},
            json_data={"decision": request.decision})
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class ManualTipSetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    tray: Literal[1, 2, 3, 4]

    @field_validator("tray", mode="before")
    @classmethod
    def strict_tray(cls, value):
        if type(value) is not int:
            raise ValueError("tray must be an integer")
        return value

class OperationParametersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    CheckForStaticTipLoss: StrictBool | None = None
    LogPressure: StrictBool | None = None

    @model_validator(mode="after")
    def require_changed_flags(self):
        changed = self.model_fields_set - {"expected_connection_generation"}
        if not changed or any(getattr(self, key) is None for key in changed):
            raise ValueError("supply at least one Boolean pipette operation parameter; omit unchanged fields")
        return self

@router.post("/calibration-settings/manual-tip-set")
async def manual_tip_set(request: ManualTipSetRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active(
            "manual_tip_set", expected_generation=request.expected_connection_generation,
            require_fresh=False, json_data={"tray": request.tray})
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc

@router.get("/operation-parameters")
async def read_operation_parameters(
    expected_connection_generation: int = Query(ge=0), runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    try:
        return await runtime.connection.request_active_v2_query(
            "operation_parameters", expected_generation=expected_connection_generation)
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc

@router.patch("/operation-parameters")
async def save_operation_parameters(request: OperationParametersRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active(
            "save_operation_parameters", expected_generation=request.expected_connection_generation,
            require_fresh=False,
            json_data=request.model_dump(mode="json", exclude_unset=True, exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc

class TipOffsetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    tip_type: Literal[10, 50, 200]
    offset_steps: Annotated[int, Field(strict=True)]
    source: str = Field(min_length=1, max_length=300)


@router.get("/tip-offsets")
async def read_tip_offsets(expected_connection_generation: int = Query(ge=0),
                           runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active_v2_query("tip_offsets", expected_generation=expected_connection_generation)
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class LoadedTipTypeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    tip_type: Literal[10, 50, 200]
    used: StrictBool = True


@router.post("/loaded-tip-type")
async def set_loaded_tip_type(request: LoadedTipTypeRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record which tips are on the guns. Software only; nothing moves."""
    try:
        return await runtime.connection.request_active(
            "set_loaded_tip_type", expected_generation=request.expected_connection_generation, require_fresh=False,
            json_data=request.model_dump(mode="json", exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class ConfirmTipRemovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    channels: list[Annotated[int, Field(strict=True, ge=0, le=3)]] = Field(min_length=1, max_length=4)

    @field_validator("channels")
    @classmethod
    def unique_channels(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("channels must not contain duplicates")
        return value


@router.post("/confirm-tip-removal")
async def confirm_tip_removal(
    request: ConfirmTipRemovalRequest,
    http_request: Request,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{7,199}$",
    ),
    runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    """Record intentional manual tip removal using a fresh robot tip query. No motion."""
    if len(http_request.headers.getlist("idempotency-key")) > 1:
        raise HTTPException(status_code=422, detail="Duplicate Idempotency-Key headers are not allowed")
    resolved_key = idempotency_key or f"confirm-tip-removal:{uuid4().hex}"
    try:
        return await runtime.connection.request_active(
            "confirm_tip_removal",
            expected_generation=request.expected_connection_generation,
            require_fresh=False,
            json_data={"channels": request.channels, "idempotency_key": resolved_key},
        )
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class PipetteReinitializeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]


@router.post("/pipette/reinitialize")
async def reinitialize_pipettes(
    request: PipetteReinitializeRequest,
    http_request: Request,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{7,199}$",
    ),
    runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    """Reinitialize all Cavro ADP pipette channels (WR + status check). No gantry motion."""
    if len(http_request.headers.getlist("idempotency-key")) > 1:
        raise HTTPException(status_code=422, detail="Duplicate Idempotency-Key headers are not allowed")
    resolved_key = idempotency_key or f"pipette-reinitialize:{uuid4().hex}"
    try:
        return await runtime.connection.request_active(
            "pipette_reinitialize",
            expected_generation=request.expected_connection_generation,
            require_fresh=False,
            json_data={"idempotency_key": resolved_key},
        )
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


@router.put("/tip-offsets")
async def save_tip_offset(request: TipOffsetRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record-only: the robot stores the confirmed value; nothing moves."""
    try:
        return await runtime.connection.request_active(
            "save_tip_offset", expected_generation=request.expected_connection_generation, require_fresh=False,
            json_data=request.model_dump(mode="json", exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class LldProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    filtered_tips: bool | None = None
    filtered_tips_by_type: dict[Literal["10", "50", "200"], StrictBool] | None = None
    tip_type: Literal[10, 50, 200] | None = None
    kind: Literal["filtered", "unfiltered"] | None = None
    threshold_adc: Annotated[int, Field(strict=True, ge=1, le=1000)] | None = None
    threshold_duration_ms: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None
    speed_increments_per_second: Annotated[int, Field(strict=True, ge=100, le=1000)] | None = None
    source: str | None = Field(default=None, max_length=300)


@router.get("/lld-profiles")
async def read_lld_profiles(expected_connection_generation: int = Query(ge=0),
                            runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active_v2_query("lld_profiles", expected_generation=expected_connection_generation)
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


@router.put("/lld-profiles")
async def save_lld_profile(request: LldProfileRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record-only: applied by the robot at the next liquid search; nothing moves."""
    try:
        return await runtime.connection.request_active(
            "save_lld_profile", expected_generation=request.expected_connection_generation, require_fresh=False,
            json_data=request.model_dump(mode="json", exclude={"expected_connection_generation"}, exclude_none=True))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class DepthOffsetKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    tip_type: Literal[10, 50, 200] | None = None
    location: str | None = Field(default=None, max_length=40)
    plate_type: str | None = Field(default=None, max_length=80)


class DepthOffsetRequest(DepthOffsetKey):
    offset_mm: Annotated[float, Field(ge=-15, le=15)]
    source: str | None = Field(default=None, max_length=300)


@router.get("/depth-offsets")
async def read_depth_offsets(expected_connection_generation: int = Query(ge=0),
                             runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active_v2_query("depth_offsets", expected_generation=expected_connection_generation)
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


@router.put("/depth-offsets")
async def save_depth_offset(request: DepthOffsetRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record-only: used by the next lowering move or liquid search that matches; nothing moves."""
    try:
        return await runtime.connection.request_active(
            "save_depth_offset", expected_generation=request.expected_connection_generation, require_fresh=False,
            json_data=request.model_dump(mode="json", exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


@router.post("/depth-offsets/remove")
async def remove_depth_offset(request: DepthOffsetKey, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active(
            "remove_depth_offset", expected_generation=request.expected_connection_generation, require_fresh=False,
            json_data=request.model_dump(mode="json", exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


class PlateGripperRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    plate_id: str = Field(min_length=1, max_length=80)
    location: Literal["LOC_P_MS", "LOC_P_TC", "LOC_P_OC", "LOC_P_RC"]
    z_low_offset_steps: Annotated[int, Field(ge=-60000, le=20000)] | None
    source: str | None = Field(default=None, max_length=300)


class PlateStationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    location: str = Field(min_length=1, max_length=40)
    plate_id: str | None = Field(default=None, max_length=80)


class PlateLoadedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_connection_generation: Annotated[int, Field(strict=True, ge=0)]
    movable_object: Literal["OUTPUT_PLATE"]
    plate_id: str = Field(min_length=1, max_length=80)


@router.get("/plate-profiles")
async def read_plate_profiles(expected_connection_generation: int = Query(ge=0),
                              runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    try:
        return await runtime.connection.request_active_v2_query("plate_profiles", expected_generation=expected_connection_generation)
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


async def _plate_save(route: str, request: BaseModel, runtime: BioXpRuntime):
    try:
        return await runtime.connection.request_active(
            route, expected_generation=request.expected_connection_generation, require_fresh=False,
            json_data=request.model_dump(mode="json", exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc


@router.put("/plate-profiles/gripper")
async def save_plate_gripper(request: PlateGripperRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record-only: the plate's next grab/release at that station uses it; empty restores the OEM height."""
    return await _plate_save("save_plate_gripper", request, runtime)


@router.put("/plate-profiles/station")
async def save_plate_station(request: PlateStationRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record-only: which plate sits at a pipetting station, so its depth offsets apply there."""
    return await _plate_save("save_plate_station", request, runtime)


@router.put("/plate-profiles/loaded")
async def save_plate_loaded(request: PlateLoadedRequest, runtime: BioXpRuntime = Depends(get_bioxp_runtime)):
    """Record-only: which plate type is loaded as the output plate."""
    return await _plate_save("save_plate_loaded", request, runtime)


@router.get("/calibration-settings")
async def read_calibration_settings(
    expected_connection_generation: int = Query(ge=0),
    runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    try:
        return await runtime.connection.request_active_v2_query(
            "calibration_settings", expected_generation=expected_connection_generation)
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc

@router.patch("/calibration-settings")
async def save_calibration_settings(
    request: CalibrationSettingsRequest,
    runtime: BioXpRuntime = Depends(get_bioxp_runtime),
):
    try:
        return await runtime.connection.request_active(
            "save_calibration_settings", expected_generation=request.expected_connection_generation,
            require_fresh=False,
            json_data=request.model_dump(mode="json", exclude_unset=True, exclude={"expected_connection_generation"}))
    except (ConnectionStateError, RobotResponseError, RobotTransportError) as exc:
        raise _translate_robot_error(exc) from exc
