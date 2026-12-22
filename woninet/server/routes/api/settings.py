from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import JSONResponse

from woninet.server.dependencies import require_configurable_monitor
from woninet.utilities.validation import (
    MAX_ARP_NOISE_LIMIT,
    MAX_WORKERS,
    MIN_WORKERS,
    validate_networks,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])


async def submitted_fields(request: Request) -> set[str]:
    """Tell an empty field (clear it) apart from a missing one (keep it)."""
    return set((await request.form()).keys())


@router.get("")
def settings(monitor=Depends(require_configurable_monitor)):
    data = monitor.load_config_json()

    return JSONResponse(
        content={
            "settings": {
                "arp_noise_limit": data["monitoring"]["arp_noise_limit"],
                "max_workers": data["monitoring"]["max_workers"],
                "target_ip_list": data["target_ip_list"],
                "metric_retention_days": data["database"]["metric_retention_days"],
                "availability_retention_days": data["database"][
                    "availability_retention_days"
                ],
            }
        },
        status_code=status.HTTP_200_OK,
    )


@router.post("")
def update_settings(
    request: Request,
    max_workers: int | None = Form(None, ge=MIN_WORKERS, le=MAX_WORKERS),
    arp_noise_limit: float | None = Form(
        None, ge=0, le=MAX_ARP_NOISE_LIMIT, allow_inf_nan=False
    ),
    target_ip_list: str | None = Form(None, max_length=4096),
    metric_retention_days: int | None = Form(None, ge=0),
    availability_retention_days: int | None = Form(None, ge=0),
    fields: set[str] = Depends(submitted_fields),
    monitor=Depends(require_configurable_monitor),
):
    targets = None
    if "target_ip_list" in fields:
        entries = (target_ip_list or "").split(",")
        targets = [entry.strip() for entry in entries if entry.strip()]
        try:
            validate_networks(monitor.load_config_json().get("networks"), targets)
        except (ValueError, TypeError) as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
            )

    monitor.update_configuration(
        max_workers=max_workers,
        arp_noise_limit=arp_noise_limit,
        target_ip_list=targets,
        metric_retention_days=metric_retention_days,
        availability_retention_days=availability_retention_days,
    )
    if not monitor.is_healthy():
        request.app.state.monitor_manager.restart()

    return JSONResponse(
        content={
            "success": True,
        },
        status_code=status.HTTP_201_CREATED,
    )
