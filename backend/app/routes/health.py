"""
Health Check Route
==================
"""

from fastapi import APIRouter
from app.database import get_db
from app.config import get_settings

router = APIRouter()


@router.get("/health")
async def health_check():
    """Basic health check endpoint."""
    settings = get_settings()

    # Check ArangoDB connection
    db_status = "disconnected"
    try:
        db = get_db()
        db.version()
        db_status = "connected"
    except Exception:
        db_status = "error"

    return {
        "status": "healthy" if db_status == "connected" else "degraded",
        "service": "Salesforce Contact Sentiment Analysis",
        "version": "1.0.0",
        "components": {
            "arangodb": db_status,
            "database": settings.arango_db_name,
        },
    }
