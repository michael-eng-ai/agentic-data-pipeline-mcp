"""Health check endpoint.

Returns a simple status response so that load balancers and container
orchestrators can determine if the service is ready to receive traffic.
"""

from __future__ import annotations

from fastapi import APIRouter

from src.models.schemas import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """Return service health status.

    Kept intentionally simple -- if the process can handle HTTP
    requests then it is healthy.  Deep health checks (database
    connectivity) belong in a separate /ready endpoint.
    """
    return HealthResponse(status="ok", version="0.1.0")
