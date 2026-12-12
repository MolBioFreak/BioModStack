"""ONT device-control API boundary.

These endpoints report hardware-control capability/status and manage
MinKNOW-native simulated devices and local Mk1D recovery. They never invent
fake/demo devices when MinKNOW integration is not configured.
"""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from mobile_apk_auth import require_mk1d_reconnect_local_bms_web
from services import ont_device_control
from services.host_agent_client import HostAgentRequestError

router = APIRouter()


class Mk1dReconnectRequest(BaseModel):
    """The only accepted reconnect command; arbitrary body fields are forbidden."""

    model_config = ConfigDict(extra="forbid", strict=True)
    confirm_reconnect: StrictBool

    @field_validator("confirm_reconnect")
    @classmethod
    def _require_explicit_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm_reconnect must be true")
        return value


class OntSimulatedDeviceCreateRequest(BaseModel):
    """Request to add a MinKNOW-managed simulated device position."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    device_type: Literal["minion", "promethion", "p2"]
    name: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]{1,64}$")


def _raise_host_error(exc: HostAgentRequestError, fallback: str) -> None:
    detail = ont_device_control._safe_host_error_detail(exc, fallback)
    status = exc.status_code if 400 <= exc.status_code < 500 else 502
    raise HTTPException(status_code=status, detail=detail) from exc


@router.get("/devices/status")
async def ont_device_status() -> dict[str, object]:
    """Return truthful ONT device-control status for this runtime."""
    return await asyncio.to_thread(ont_device_control.get_device_control_status)


@router.post(
    "/devices/reconnect",
    status_code=202,
    dependencies=[Depends(require_mk1d_reconnect_local_bms_web)],
)
async def reconnect_ont_mk1d(
    confirmation: Mk1dReconnectRequest,
) -> dict[str, object]:
    """Run the fixed recovery transaction for the trusted local BMS operator."""
    # Accessing the literal after Pydantic validation prevents accidental future
    # widening of the body model into a command/configuration transport.
    assert confirmation.confirm_reconnect is True
    try:
        return await asyncio.to_thread(ont_device_control.reconnect_mk1d)
    except ont_device_control.ReconnectHelperUnavailable as exc:
        raise HTTPException(status_code=503, detail="Reconnect helper unavailable/not installed") from exc
    except ont_device_control.ReconnectHelperProtocolError as exc:
        raise HTTPException(status_code=502, detail="Reconnect helper did not return a valid receipt") from exc


@router.post("/devices/simulated", status_code=201)
async def add_ont_simulated_device(
    payload: OntSimulatedDeviceCreateRequest,
) -> dict[str, object]:
    """Create a MinKNOW-managed simulated sequencing position."""
    try:
        return await asyncio.to_thread(
            ont_device_control.add_simulated_device,
            payload.device_type,
            name=payload.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_host_error(exc, "MinKNOW could not add the simulated device.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


class OntRestartDeviceAdminRequest(BaseModel):
    """Explicit confirmation required to restart MinKNOW device admin services."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    confirm: StrictBool

    @field_validator("confirm")
    @classmethod
    def _require_literal_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("confirm must be literal true")
        return value


@router.delete("/devices/simulated/{name}")
async def remove_ont_simulated_device(name: str) -> dict[str, object]:
    """Remove a MinKNOW-managed simulated sequencing position."""
    try:
        return await asyncio.to_thread(ont_device_control.remove_simulated_device, name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_host_error(exc, "MinKNOW could not remove the simulated device.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc


@router.post("/devices/restart-admin", status_code=202)
async def restart_ont_device_admin_service(
    payload: OntRestartDeviceAdminRequest,
) -> dict[str, object]:
    """Restart MinKNOW device administration services (e.g. Mooneye)."""
    try:
        return await asyncio.to_thread(
            ont_device_control.restart_device_admin_service,
            confirm=payload.confirm,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HostAgentRequestError as exc:
        _raise_host_error(exc, "MinKNOW could not restart the device administration service.")
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="ONT host-agent is unavailable.") from exc
