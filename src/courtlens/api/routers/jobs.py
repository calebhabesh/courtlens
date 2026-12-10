"""Job health (W7): each scheduled job's last success and failure, and whether it is stale.

Also each ESPN host's gate (services/espn_gate.py): whether ESPN is answering or refusing, and
the last 24 hours of requests by kind.
"""

from typing import Any

from fastapi import APIRouter, Response
from sqlalchemy.exc import SQLAlchemyError

router = APIRouter(prefix="/job-health", tags=["operations"])


@router.get("")
def job_health(response: Response) -> dict[str, Any]:
    from courtlens.database import engine
    from courtlens.services import espn_gate
    from courtlens.services.scheduled_jobs import status

    response.headers["Cache-Control"] = "no-store"
    health = status()
    try:
        health["espn"] = espn_gate.report(engine)
    except SQLAlchemyError as error:
        health["espn"] = {"error": type(error).__name__}
    return health
