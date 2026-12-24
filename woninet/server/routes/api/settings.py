import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import JSONResponse

from woninet.server.dependencies import require_configurable_monitor
from woninet.utilities.validation import (
    MAX_ARP_NOISE_LIMIT,
    MAX_WORKERS,
    MIN_WORKERS,
    normalize_networks,
    parse_targets,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Far above the largest valid `networks` setting, so only abuse reaches it.
MAX_NETWORKS_FIELD_LENGTH = 65_536


async def submitted_fields(request: Request) -> set[str]:
    """Tell an empty field (clear it) apart from a missing one (keep it)."""
    return set((await request.form()).keys())


def describe_networks(networks: list[dict]) -> list[dict]:
    """
    Return validated networks as the settings page edits them.

    Every network has all four settings, so that the page does not have to know
    the defaults. Targets stay as the user wrote them (ranges are not expanded).
    """
    return [
        {
            "name": network["name"],
            "targets": network["targets"],
            "source": network.get("source"),
            "interval": network.get("interval", 0),
        }
        for network in networks
    ]


def describe_saved_networks(raw) -> list[dict]:
    """
    Return the `networks` setting of a file that is not valid, as far as it can
    be read.

    The settings page must still open, so that the user can correct the
    setting there. Whatever cannot be read becomes an empty value, and saving
    validates everything again.
    """
    described = []
    for network in raw if isinstance(raw, list) else []:
        if not isinstance(network, dict):
            continue
        try:
            targets = [str(target) for target in parse_targets(network.get("targets"))]
        except TypeError:
            targets = []
        source = network.get("source")
        interval = network.get("interval")
        described.append(
            {
                "name": str(network.get("name") or ""),
                "targets": targets,
                "source": source if isinstance(source, str) else None,
                "interval": interval
                if isinstance(interval, (int, float)) and not isinstance(interval, bool)
                else 0,
            }
        )
    return described


def parse_networks_field(raw: str) -> list[dict]:
    """
    Read and validate the `networks` form field, a JSON list of networks.

    Raises:
        HTTPException: With status 422 if the text is not valid JSON or the
            networks are not valid.
    """
    try:
        networks = json.loads(raw)
        return normalize_networks(networks)
    except json.JSONDecodeError:
        detail = "networks must be a JSON list."
    except (ValueError, TypeError) as e:
        detail = str(e)
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail
    )


@router.get("")
def settings(monitor=Depends(require_configurable_monitor)):
    data = monitor.load_config_json()

    try:
        networks = describe_networks(normalize_networks(data.get("networks")))
    except (ValueError, TypeError):
        networks = describe_saved_networks(data.get("networks"))

    return JSONResponse(
        content={
            "settings": {
                "arp_noise_limit": data["monitoring"].get("arp_noise_limit"),
                "max_workers": data["monitoring"].get("max_workers"),
                "networks": networks,
                "metric_retention_days": data["database"].get("metric_retention_days"),
                "availability_retention_days": data["database"].get(
                    "availability_retention_days"
                ),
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
    networks: str | None = Form(None, max_length=MAX_NETWORKS_FIELD_LENGTH),
    metric_retention_days: int | None = Form(None, ge=0),
    availability_retention_days: int | None = Form(None, ge=0),
    fields: set[str] = Depends(submitted_fields),
    monitor=Depends(require_configurable_monitor),
):
    cleaned_networks = None
    if "networks" in fields:
        cleaned_networks = parse_networks_field(networks or "")

    try:
        monitor.update_configuration(
            max_workers=max_workers,
            arp_noise_limit=arp_noise_limit,
            networks=cleaned_networks,
            metric_retention_days=metric_retention_days,
            availability_retention_days=availability_retention_days,
        )
    except (ValueError, TypeError) as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
        )
    if not monitor.is_healthy():
        request.app.state.monitor_manager.restart()

    return JSONResponse(
        content={
            "success": True,
        },
        status_code=status.HTTP_201_CREATED,
    )
