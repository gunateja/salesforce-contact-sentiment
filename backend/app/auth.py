"""
Authentication Middleware
=========================
Simple API token authentication for securing endpoints.
"""

from fastapi import Header, HTTPException, status

from app.config import get_settings


async def verify_api_token(
    x_api_token: str = Header(..., alias="X-API-Token", description="API authentication token")
) -> str:
    """Verify the API token from request headers."""
    settings = get_settings()

    if x_api_token != settings.api_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token",
        )

    return x_api_token
