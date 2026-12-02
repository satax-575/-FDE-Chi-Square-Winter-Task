from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db

router = APIRouter(prefix="/api", tags=["health"])


@router.api_route("/health", methods=["GET", "HEAD"])
async def health_check(
    deep: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
):
    if deep:
        try:
            await db.execute(text("SELECT 1"))
            return {"status": "ok", "db": "connected"}
        except Exception:
            return JSONResponse(
                status_code=503,
                content={
                    "error": {
                        "code": "DB_UNAVAILABLE",
                        "message": "Database connectivity check failed.",
                        "field": None,
                    }
                },
            )
    return {"status": "ok"}
