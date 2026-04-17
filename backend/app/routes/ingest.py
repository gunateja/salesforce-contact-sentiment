"""
Data Ingestion Routes
=====================
Endpoints for pulling data from Salesforce, chunking, embedding,
and storing in ArangoDB with graph relationships.
"""

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import verify_api_token
from app.config import get_settings
from app.database import get_db, store_document, store_edge, query_aql
from app.services.salesforce_service import (
    fetch_contacts,
    fetch_transcript_logs,
    fetch_email_messages,
)
from app.services.chunking_service import get_chunking_service
from app.services.embedding_service import get_embedding_service

logger = structlog.get_logger()
router = APIRouter()


# ─── Request / Response Models ────────────────────────────────
class IngestRequest(BaseModel):
    """Common ingestion request body."""
    contact_ids: list[str] | None = Field(
        default=None,
        description="Optional list of specific Salesforce Contact IDs to ingest. If empty, fetches all.",
    )
    since: str | None = Field(
        default=None,
        description="Optional ISO datetime to fetch only records created after this date.",
    )
    limit: int = Field(
        default=500,
        ge=1,
        le=10000,
        description="Maximum number of records to fetch from Salesforce.",
    )


class IngestResponse(BaseModel):
    """Standard ingestion response."""
    status: str
    message: str
    records_fetched: int = 0
    chunks_created: int = 0
    embeddings_generated: int = 0
    edges_created: int = 0
    errors: list[str] = []


# ─── Ingest Contacts ─────────────────────────────────────────
@router.post("/contacts", response_model=IngestResponse)
async def ingest_contacts(
    request: IngestRequest,
    _token: str = Depends(verify_api_token),
):
    """
    Pull contacts from Salesforce and store as graph nodes in ArangoDB.
    These become the central nodes in the contact-communication graph.
    """
    settings = get_settings()
    errors = []

    try:
        # Fetch from Salesforce
        contacts = fetch_contacts(
            limit=request.limit,
            contact_ids=request.contact_ids,
        )

        if not contacts:
            return IngestResponse(
                status="success",
                message="No contacts found matching criteria.",
                records_fetched=0,
            )

        # Store in ArangoDB
        stored_count = 0
        for contact in contacts:
            try:
                doc = {
                    "_key": contact["Id"],
                    "sf_contact_id": contact["Id"],
                    "name": contact.get("Name", ""),
                    "first_name": contact.get("FirstName", ""),
                    "last_name": contact.get("LastName", ""),
                    "email": contact.get("Email", ""),
                    "phone": contact.get("Phone", ""),
                    "account_id": contact.get("AccountId", ""),
                    "account_name": (contact.get("Account") or {}).get("Name", ""),
                    "title": contact.get("Title", ""),
                    "department": contact.get("Department", ""),
                    "owner_id": contact.get("OwnerId", ""),
                    "current_sentiment_score": contact.get("Sentiment_Score__c"),
                    "current_sentiment_label": contact.get("Sentiment_Label__c"),
                }

                store_document(settings.arango_collections["contacts"], doc)
                stored_count += 1

            except Exception as e:
                errors.append(f"Contact {contact.get('Id')}: {str(e)}")
                logger.error("❌ Failed to store contact", contact_id=contact.get("Id"), error=str(e))

        return IngestResponse(
            status="success",
            message=f"Ingested {stored_count} contacts into ArangoDB graph.",
            records_fetched=len(contacts),
            chunks_created=stored_count,
            errors=errors,
        )

    except Exception as e:
        logger.error("❌ Contact ingestion failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ─── Ingest Transcript Logs ──────────────────────────────────
@router.post("/transcripts", response_model=IngestResponse)
async def ingest_transcripts(
    request: IngestRequest,
    _token: str = Depends(verify_api_token),
):
    """
    Pull Transcript_Log__c records from Salesforce (loaded via Snowflake rETL),
    chunk them, generate embeddings, store as graph nodes, and create edges
    linking them to Contact nodes.
    """
    settings = get_settings()
    chunking = get_chunking_service()
    embedding = get_embedding_service()
    errors = []

    try:
        # Fetch from Salesforce
        transcripts = fetch_transcript_logs(
            contact_ids=request.contact_ids,
            since=request.since,
            limit=request.limit,
        )

        if not transcripts:
            return IngestResponse(
                status="success",
                message="No transcript logs found.",
                records_fetched=0,
            )

        total_chunks = 0
        total_embeddings = 0
        total_edges = 0

        for transcript in transcripts:
            try:
                contact_id = transcript.get("Contact__c", "")
                if not contact_id:
                    errors.append(f"Transcript {transcript.get('Id')}: No Contact__c")
                    continue

                # Step 1: Chunk the transcript
                chunks = chunking.chunk_transcript(transcript, contact_id)
                if not chunks:
                    continue

                # Step 2: Generate embeddings
                chunks = embedding.embed_chunks(chunks)

                # Step 3: Store chunks in ArangoDB
                for chunk in chunks:
                    store_document(settings.arango_collections["transcripts"], chunk)
                    total_chunks += 1

                    # Step 4: Create graph edge (Contact → Transcript Chunk)
                    contact_node_id = f"{settings.arango_collections['contacts']}/{contact_id}"
                    chunk_node_id = f"{settings.arango_collections['transcripts']}/{chunk['_key']}"

                    try:
                        store_edge(
                            from_id=contact_node_id,
                            to_id=chunk_node_id,
                            edge_data={
                                "comm_type": "transcript",
                                "channel": chunk.get("channel", ""),
                                "original_date": chunk.get("original_date", ""),
                                "sf_record_id": transcript.get("Id", ""),
                            },
                        )
                        total_edges += 1
                    except Exception as edge_err:
                        # Edge might already exist — non-fatal
                        logger.debug("Edge creation skipped", error=str(edge_err))

                total_embeddings += len(chunks)

            except Exception as e:
                errors.append(f"Transcript {transcript.get('Id')}: {str(e)}")
                logger.error("❌ Failed to process transcript", error=str(e))

        return IngestResponse(
            status="success",
            message=f"Processed {len(transcripts)} transcripts → {total_chunks} chunks.",
            records_fetched=len(transcripts),
            chunks_created=total_chunks,
            embeddings_generated=total_embeddings,
            edges_created=total_edges,
            errors=errors,
        )

    except Exception as e:
        logger.error("❌ Transcript ingestion failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ─── Ingest Email Messages ───────────────────────────────────
@router.post("/emails", response_model=IngestResponse)
async def ingest_emails(
    request: IngestRequest,
    _token: str = Depends(verify_api_token),
):
    """
    Pull EmailMessage records from Salesforce, chunk them, generate
    embeddings, store as graph nodes, and create edges to Contact nodes.
    """
    settings = get_settings()
    chunking = get_chunking_service()
    embedding = get_embedding_service()
    errors = []

    try:
        # Fetch from Salesforce
        emails = fetch_email_messages(
            contact_ids=request.contact_ids,
            since=request.since,
            limit=request.limit,
        )

        if not emails:
            return IngestResponse(
                status="success",
                message="No email messages found.",
                records_fetched=0,
            )

        total_chunks = 0
        total_embeddings = 0
        total_edges = 0

        for email in emails:
            try:
                # Determine the related contact ID
                contact_id = email.get("_related_contact_id", "")
                if not contact_id:
                    # Try to find contact via ParentId or skip
                    errors.append(f"Email {email.get('Id')}: No related contact")
                    continue

                # Step 1: Chunk the email
                chunks = chunking.chunk_email(email, contact_id)
                if not chunks:
                    continue

                # Step 2: Generate embeddings
                chunks = embedding.embed_chunks(chunks)

                # Step 3: Store chunks in ArangoDB
                for chunk in chunks:
                    store_document(settings.arango_collections["emails"], chunk)
                    total_chunks += 1

                    # Step 4: Create graph edge (Contact → Email Chunk)
                    contact_node_id = f"{settings.arango_collections['contacts']}/{contact_id}"
                    chunk_node_id = f"{settings.arango_collections['emails']}/{chunk['_key']}"

                    try:
                        store_edge(
                            from_id=contact_node_id,
                            to_id=chunk_node_id,
                            edge_data={
                                "comm_type": "email",
                                "direction": chunk.get("direction", ""),
                                "subject": chunk.get("subject", ""),
                                "original_date": chunk.get("original_date", ""),
                                "sf_record_id": email.get("Id", ""),
                            },
                        )
                        total_edges += 1
                    except Exception as edge_err:
                        logger.debug("Edge creation skipped", error=str(edge_err))

                total_embeddings += len(chunks)

            except Exception as e:
                errors.append(f"Email {email.get('Id')}: {str(e)}")
                logger.error("❌ Failed to process email", error=str(e))

        return IngestResponse(
            status="success",
            message=f"Processed {len(emails)} emails → {total_chunks} chunks.",
            records_fetched=len(emails),
            chunks_created=total_chunks,
            embeddings_generated=total_embeddings,
            edges_created=total_edges,
            errors=errors,
        )

    except Exception as e:
        logger.error("❌ Email ingestion failed", error=str(e))
        raise HTTPException(status_code=500, detail=str(e))


# ─── Full Pipeline: Ingest All ────────────────────────────────
@router.post("/all", response_model=dict)
async def ingest_all(
    request: IngestRequest,
    _token: str = Depends(verify_api_token),
):
    """
    Run the full ingestion pipeline:
    1. Ingest contacts (graph nodes)
    2. Ingest transcript logs (chunk → embed → graph edges)
    3. Ingest email messages (chunk → embed → graph edges)
    """
    logger.info("🚀 Starting full ingestion pipeline")

    results = {}

    # Step 1: Contacts
    contacts_result = await ingest_contacts(request, _token)
    results["contacts"] = contacts_result.model_dump()

    # Step 2: Transcripts
    transcripts_result = await ingest_transcripts(request, _token)
    results["transcripts"] = transcripts_result.model_dump()

    # Step 3: Emails
    emails_result = await ingest_emails(request, _token)
    results["emails"] = emails_result.model_dump()

    results["status"] = "complete"
    results["message"] = "Full ingestion pipeline completed."

    logger.info("✅ Full ingestion pipeline complete")
    return results
