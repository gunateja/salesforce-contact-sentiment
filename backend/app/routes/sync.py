"""
Salesforce Sync Routes
======================
Endpoints for pushing sentiment analysis results back to Salesforce.
Updates Contact fields and creates audit log records.
"""

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import verify_api_token
from app.config import get_settings
from app.database import query_aql
from app.services.salesforce_service import (
    update_contact_sentiment,
    create_sentiment_log,
)

logger = structlog.get_logger()
router = APIRouter()


# ─── Request / Response Models ────────────────────────────────
class SyncRequest(BaseModel):
    """Request to sync sentiment results to Salesforce."""
    contact_ids: list[str] | None = Field(
        default=None,
        description="Specific Contact IDs to sync. If empty, syncs all analyzed contacts.",
    )


class SyncResult(BaseModel):
    """Sync operation result."""
    status: str
    contacts_synced: int = 0
    logs_created: int = 0
    errors: list[str] = []
    details: list[dict] = []


# ─── Sync to Salesforce ──────────────────────────────────────
@router.post("/salesforce", response_model=SyncResult)
async def sync_sentiment_to_salesforce(
    request: SyncRequest,
    _token: str = Depends(verify_api_token),
):
    """
    Push latest sentiment results from ArangoDB back to Salesforce.

    For each analyzed contact:
    1. Updates Contact fields (Sentiment_Score__c, Sentiment_Label__c, etc.)
    2. Creates a Sentiment_Analysis_Log__c audit record
    """
    settings = get_settings()
    errors = []
    details = []
    synced = 0
    logs_created = 0

    try:
        # Fetch latest sentiment results from ArangoDB
        if request.contact_ids:
            bind_vars = {
                "@sentiment_col": settings.arango_collections["sentiment_results"],
                "contact_ids": request.contact_ids,
            }
            query = """
                FOR sr IN @@sentiment_col
                    FILTER sr.sf_contact_id IN @contact_ids
                    SORT sr.analyzed_at DESC
                    COLLECT contact_id = sr.sf_contact_id INTO grouped
                    LET latest = FIRST(grouped[*].sr)
                    RETURN latest
            """
        else:
            bind_vars = {
                "@sentiment_col": settings.arango_collections["sentiment_results"],
            }
            query = """
                FOR sr IN @@sentiment_col
                    SORT sr.analyzed_at DESC
                    COLLECT contact_id = sr.sf_contact_id INTO grouped
                    LET latest = FIRST(grouped[*].sr)
                    RETURN latest
            """

        results = query_aql(query, bind_vars)

        if not results:
            return SyncResult(
                status="success",
                message="No sentiment results to sync.",
            )

        # Push each result to Salesforce
        for result in results:
            contact_id = result.get("sf_contact_id", "")
            if not contact_id:
                continue

            try:
                # Update Contact record
                update_contact_sentiment(
                    contact_id=contact_id,
                    score=result.get("sentiment_score", 0.0),
                    label=result.get("sentiment_label", "Neutral"),
                    summary=result.get("summary", ""),
                    communications_count=result.get("total_communications", 0),
                )

                # Create audit log
                log_id = create_sentiment_log(
                    contact_id=contact_id,
                    score=result.get("sentiment_score", 0.0),
                    label=result.get("sentiment_label", "Neutral"),
                    summary=result.get("summary", ""),
                    chunks_analyzed=result.get("chunks_analyzed", 0),
                    model_used=result.get("model_used", ""),
                )

                synced += 1
                logs_created += 1

                details.append({
                    "contact_id": contact_id,
                    "status": "synced",
                    "score": result.get("sentiment_score"),
                    "label": result.get("sentiment_label"),
                    "log_id": log_id,
                })

            except Exception as e:
                error_msg = f"Contact {contact_id}: {str(e)}"
                errors.append(error_msg)
                logger.error("❌ Failed to sync contact", contact_id=contact_id, error=str(e))
                details.append({
                    "contact_id": contact_id,
                    "status": "failed",
                    "error": str(e),
                })

        return SyncResult(
            status="success",
            contacts_synced=synced,
            logs_created=logs_created,
            errors=errors,
            details=details,
        )

    except Exception as e:
        logger.error("❌ Salesforce sync failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ─── Sync Single Contact ─────────────────────────────────────
@router.post("/salesforce/{contact_id}", response_model=dict)
async def sync_single_contact(
    contact_id: str,
    _token: str = Depends(verify_api_token),
):
    """Push sentiment for a single contact to Salesforce."""
    settings = get_settings()

    # Get latest result from ArangoDB
    results = query_aql(
        """
        FOR sr IN @@sentiment_col
            FILTER sr.sf_contact_id == @contact_id
            SORT sr.analyzed_at DESC
            LIMIT 1
            RETURN sr
        """,
        {
            "@sentiment_col": settings.arango_collections["sentiment_results"],
            "contact_id": contact_id,
        },
    )

    if not results:
        raise HTTPException(
            status_code=404,
            detail=f"No sentiment analysis found for contact {contact_id}.",
        )

    result = results[0]

    try:
        # Update Contact
        update_contact_sentiment(
            contact_id=contact_id,
            score=result.get("sentiment_score", 0.0),
            label=result.get("sentiment_label", "Neutral"),
            summary=result.get("summary", ""),
            communications_count=result.get("total_communications", 0),
        )

        # Create audit log
        log_id = create_sentiment_log(
            contact_id=contact_id,
            score=result.get("sentiment_score", 0.0),
            label=result.get("sentiment_label", "Neutral"),
            summary=result.get("summary", ""),
            chunks_analyzed=result.get("chunks_analyzed", 0),
            model_used=result.get("model_used", ""),
        )

        return {
            "status": "synced",
            "contact_id": contact_id,
            "score": result.get("sentiment_score"),
            "label": result.get("sentiment_label"),
            "log_id": log_id,
        }

    except Exception as e:
        logger.error("❌ Single contact sync failed", contact_id=contact_id, error=str(e))
        raise HTTPException(status_code=500, detail=str(e))
