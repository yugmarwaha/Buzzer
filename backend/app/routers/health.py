from datetime import datetime, timezone

import structlog
from fastapi import APIRouter
from fastapi.responses import PlainTextResponse
from sqlalchemy import text

from ..database import DbSession
from ..redis_client import get_redis
from ..services import live_rooms, metrics

router = APIRouter(tags=["health"])
logger = structlog.get_logger()


@router.get("/health")
async def health_check(db: DbSession, details: bool = True):
    mysql_status = "disconnected"
    redis_status = "disconnected"
    active_rooms = 0
    active_players = 0

    try:
        await db.execute(text("SELECT 1"))
        mysql_status = "connected"
    except Exception as e:
        logger.error("health_mysql_fail", error=str(e))

    try:
        redis = await get_redis()
        await redis.ping()

        if details:
            active_rooms, active_players = await live_rooms.counts(redis)
        redis_status = "connected"
    except Exception as e:
        logger.error("health_redis_fail", error=str(e))

    overall = (
        "healthy"
        if mysql_status == "connected" and redis_status == "connected"
        else "degraded"
    )

    return {
        "status": overall,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "services": {
            "mysql": mysql_status,
            "redis": redis_status,
        },
        **(
            {"activeRooms": active_rooms, "activePlayers": active_players}
            if details
            else {}
        ),
    }


@router.get("/metrics", response_class=PlainTextResponse)
async def prometheus():
    return PlainTextResponse(
        await metrics.render(await get_redis()), media_type="text/plain; version=0.0.4"
    )
