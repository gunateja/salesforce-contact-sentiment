"""
Sentiment Analysis Routes
=========================
Endpoints for triggering sentiment analysis on contacts.
Uses GraphRAG: graph traversal for retrieval + LLM for analysis.
"""

import structlog
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from pydantic import BaseModel, Field

from app.auth import verify_api_token
from app.services.sentiment_service import get_sentiment_analyzer

logger = structlog.get_logger()
router = APIRouter()


# ─── Request / Response Models ────────────────────────────────
class SingleAnalysisRequest(BaseModel):
    """Request to analyze a single contact."""
    contact_id: str = Field(..., description="Salesforce Contact ID to analyze.")


class BulkAnalysisRequest(BaseModel):
    """Request to analyze multiple contacts."""
    contact_ids: list[str] = Field(
        ...,
        description="List of Salesforce Contact IDs to analyze.",
        min_length=1,
        max_length=100,
    )


class SentimentResult(BaseModel):
    """Sentiment analysis result."""
    contact_id: str
    contact_name: str = ""
    status: str
    sentiment_score: float | None = None
    sentiment_label: str | None = None
    confidence: float | None = None
    summary: str | None = None
    key_themes: list[str] = []
    risk_level: str | None = None
    trending: str | None = None
    total_communications: int = 0
    chunks_analyzed: int = 0
    graph_context: dict = {}
    evidence: list[dict] = []
    analyzed_at: str | None = None
    model_used: str | None = None
    message: str | None = None


# ─── Analyze Single Contact ──────────────────────────────────
@router.post("/sentiment/{contact_id}", response_model=SentimentResult)
async def analyze_contact_sentiment(
    contact_id: str,
    _token: str = Depends(verify_api_token),
):
    """
    Run sentiment analysis for a single contact using GraphRAG:
    1. Graph traversal: Retrieve ALL linked transcripts + emails
    2. Vector sampling: Select representative chunks if >50
    3. Graph enrichment: Add agent/channel/timeline context
    4. LLM analysis: GPT-4o structured sentiment classification
    """
    try:
        analyzer = get_sentiment_analyzer()
        result = analyzer.analyze_sentiment(contact_id)

        return SentimentResult(**result)

    except Exception as e:
        logger.error("❌ Sentiment analysis failed", contact_id=contact_id, error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ─── Analyze Multiple Contacts (Bulk) ────────────────────────
@router.post("/sentiment/bulk", response_model=dict)
async def analyze_bulk_sentiment(
    request: BulkAnalysisRequest,
    background_tasks: BackgroundTasks,
    _token: str = Depends(verify_api_token),
):
    """
    Trigger sentiment analysis for multiple contacts.
    Runs analysis in background tasks for efficiency.
    Returns immediately with a job acknowledgment.
    """
    analyzer = get_sentiment_analyzer()

    # Run analyses in background
    for contact_id in request.contact_ids:
        background_tasks.add_task(_run_single_analysis, analyzer, contact_id)

    return {
        "status": "processing",
        "message": f"Sentiment analysis started for {len(request.contact_ids)} contacts.",
        "contact_ids": request.contact_ids,
        "note": "Use GET /api/analyze/status/{contact_id} to check individual results.",
    }


async def _run_single_analysis(analyzer, contact_id: str):
    """Background task wrapper for single analysis."""
    try:
        analyzer.analyze_sentiment(contact_id)
    except Exception as e:
        logger.error("❌ Background analysis failed", contact_id=contact_id, error=str(e))


# ─── Get Analysis Status ─────────────────────────────────────
@router.get("/status/{contact_id}", response_model=dict)
async def get_analysis_status(
    contact_id: str,
    _token: str = Depends(verify_api_token),
):
    """
    Get the latest sentiment analysis result for a contact
    from ArangoDB.
    """
    from app.database import query_aql
    from app.config import get_settings

    settings = get_settings()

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
        return {
            "contact_id": contact_id,
            "status": "not_analyzed",
            "message": "No sentiment analysis found. Trigger one via POST /api/analyze/sentiment/{contact_id}.",
        }

    result = results[0]
    # Remove internal ArangoDB fields
    result.pop("_id", None)
    result.pop("_key", None)
    result.pop("_rev", None)

    return {
        "contact_id": contact_id,
        "status": "analyzed",
        **result,
    }


# ─── Graph Insights ──────────────────────────────────────────
@router.get("/graph/{contact_id}", response_model=dict)
async def get_contact_graph_insights(
    contact_id: str,
    _token: str = Depends(verify_api_token),
):
    """
    Get graph-based insights for a contact without running
    full sentiment analysis. Shows communication patterns,
    agent interactions, channel usage, and timeline.
    """
    try:
        analyzer = get_sentiment_analyzer()
        context = analyzer.get_contact_graph_context(contact_id)

        if not context:
            return {
                "contact_id": contact_id,
                "status": "not_found",
                "message": "Contact not found in ArangoDB. Run ingestion first.",
            }

        return {
            "contact_id": contact_id,
            "status": "success",
            **context,
        }

    except Exception as e:
        logger.error("❌ Graph insights failed", contact_id=contact_id, error=str(e))
        raise HTTPException(status_code=500, detail=str(e))
