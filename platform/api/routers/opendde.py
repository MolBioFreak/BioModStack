from __future__ import annotations

import asyncio
import subprocess
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from services.opendde_structure_import import convert_structure_to_opendde_json

router = APIRouter(prefix='/api/opendde', tags=['opendde'])


class StructureToOpenDDEJsonRequest(BaseModel):
    file_path: str = Field(..., min_length=1, description='Managed relative PDB or mmCIF path')
    altloc: str = Field(default='first', description='Altloc selection: first, local_largest, all, or single ID')
    assembly_id: str | None = Field(default=None, description='Optional biological assembly ID')
    include_discont_poly_poly_bonds: bool = Field(
        default=False,
        description='Include discontinuous polymer-polymer covalent bonds',
    )
    sample_name: str | None = Field(default=None, description='Optional output sample name')


@router.post('/structure-to-json')
async def structure_to_opendde_json(body: StructureToOpenDDEJsonRequest) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(
            convert_structure_to_opendde_json,
            body.file_path,
            altloc=body.altloc,
            assembly_id=body.assembly_id,
            include_discont_poly_poly_bonds=body.include_discont_poly_poly_bonds,
            sample_name=body.sample_name,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail='OpenDDE structure-to-JSON conversion timed out') from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
