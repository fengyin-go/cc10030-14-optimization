"""港口挂靠专项接口：解限恢复判定与已确认挂靠的依据回查。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.services.port_call import PortCallService

router = APIRouter(prefix="/api/port_call", tags=["港口挂靠"])


@router.get("/{entry_id}/clearance")
def get_clearance_status(entry_id: int) -> dict:
    """调度员恢复靠港办理前查询：现在可以确认，还是要等航次重新签认。"""
    service = PortCallService()
    payload = service.clearance_status(entry_id)
    if payload is None:
        raise HTTPException(status_code=404, detail=f"挂靠记录 {entry_id} 不存在或已归档")
    return payload


@router.get("/{entry_id}/basis")
def get_confirmation_basis(entry_id: int) -> dict:
    """已确认挂靠回查当时依据（解限回执编号、生效预警快照）。"""
    service = PortCallService()
    payload = service.confirmation_basis(entry_id)
    if payload is None:
        raise HTTPException(status_code=404, detail=f"挂靠记录 {entry_id} 不存在或已归档")
    return payload
