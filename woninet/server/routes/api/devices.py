from ipaddress import IPv4Address
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from woninet.server.dependencies import require_monitor

router = APIRouter(prefix="/api/devices", tags=["devices"])


@router.get("")
def list_devices(
    request: Request,
    ip: str = Query(None),
    monitor=Depends(require_monitor),
):
    if ip is not None:
        return JSONResponse(
            content={
                "device": jsonable_encoder(monitor.get_device(ip=ip)),
            },
            status_code=status.HTTP_200_OK,
        )

    is_target_ip_list_empty: bool = len(monitor.candidate_devices) == 0

    return JSONResponse(
        content={
            "devices": jsonable_encoder(monitor.get_device_history()),
            "gateway": monitor.default_gateway,
            "is_target_ip_list_empty": is_target_ip_list_empty,
        },
        status_code=status.HTTP_200_OK,
    )


@router.get("/{ip}/availability")
def device_availability(
    ip: IPv4Address = Path(
        ..., title="IP address", description="IPv4 address of the device."
    ),
    days: int = Query(default=90, ge=1, le=365),
    granularity: Literal["day", "hour"] = Query(default="day"),
    monitor=Depends(require_monitor),
):
    if granularity == "hour" and days > 7:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Hourly granularity supports at most 7 days.",
        )

    ip = str(ip)

    if not monitor.device_exists(ip=ip):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    return JSONResponse(
        content=monitor.get_availability(ip=ip, days=days, granularity=granularity),
        status_code=status.HTTP_200_OK,
    )
