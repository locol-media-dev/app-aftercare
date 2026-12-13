"""Which optional areas are switched on for this install: GET /api/v2/features.

Every gated area answers 404 everywhere while it is off (04a §5, GEN-API-008), so a
client can't ask the area itself whether it exists. Web asks here instead - today to
decide whether to show My Apps (CORE-61) - and the answer names no plugin.
"""
from fastapi import APIRouter, Depends


def build_router(*, ensure_user_context) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["features"])

    @router.get("/features")
    def features(user_id: str = Depends(ensure_user_context)):
        """{app_health, assistants}: whether My Apps and AI-assistant access are on."""
        import mcp_flags
        from domains.app_health import public as app_health
        return {"app_health": app_health.available(), "assistants": mcp_flags.mcp_enabled()}

    return router
