from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse

from woninet.server.dependencies import require_monitor

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


@router.get("")
def alerts(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    ip: str | None = Query(default=None, max_length=45),
    event_type: Literal["trigger", "recover"] | None = Query(default=None),
    monitor=Depends(require_monitor),
):
    ip = (ip or "").strip() or None

    total_events = monitor.count_alert_events(ip=ip, event_type=event_type)
    offset = (page - 1) * page_size

    return JSONResponse(
        content={
            "total_events": total_events,
            "recent_alert_events": monitor.classify_recent_alert_events(
                limit=page_size, offset=offset, ip=ip, event_type=event_type
            ),
            "page_details": {
                "page": page,
                "page_size": page_size,
                "total_pages": (total_events + page_size - 1) // page_size,
            },
        },
        status_code=status.HTTP_200_OK,
    )
