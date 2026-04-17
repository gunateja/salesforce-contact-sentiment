"""
Salesforce Service
==================
Handles all interactions with Salesforce:
- Extracting contacts, transcript logs, and email messages
- Pushing sentiment results back to Contact records
- Creating Sentiment_Analysis_Log__c audit records
"""

import structlog
from datetime import datetime, timezone
from simple_salesforce import Salesforce, SalesforceAuthenticationFailed
from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import get_settings

logger = structlog.get_logger()

# ─── Module-level connection ─────────────────────────────────
_sf_client: Salesforce | None = None


def get_salesforce_client() -> Salesforce:
    """Get or create Salesforce client. Raises on auth failure."""
    global _sf_client

    if _sf_client is not None:
        return _sf_client

    settings = get_settings()

    try:
        _sf_client = Salesforce(
            username=settings.sf_username,
            password=settings.sf_password,
            security_token=settings.sf_security_token,
            domain=settings.sf_domain,
        )
        logger.info("🔗 Connected to Salesforce", username=settings.sf_username)
        return _sf_client
    except SalesforceAuthenticationFailed as e:
        logger.error("❌ Salesforce authentication failed", error=str(e))
        raise


def reset_salesforce_client():
    """Reset the cached client (useful if session expires)."""
    global _sf_client
    _sf_client = None
    logger.info("🔄 Salesforce client reset")


# ─── Contact Extraction ──────────────────────────────────────
@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
def fetch_contacts(
    limit: int = 500,
    contact_ids: list[str] | None = None,
) -> list[dict]:
    """
    Fetch contacts from Salesforce.

    Args:
        limit: Max number of contacts to fetch.
        contact_ids: Optional list of specific Contact IDs to fetch.

    Returns:
        List of contact dictionaries.
    """
    sf = get_salesforce_client()

    query = """
        SELECT Id, FirstName, LastName, Name, Email, Phone, AccountId, Account.Name,
               Title, Department, OwnerId,
               Sentiment_Score__c, Sentiment_Label__c, Last_Sentiment_Analysis__c
        FROM Contact
    """

    if contact_ids:
        ids_str = "', '".join(contact_ids)
        query += f" WHERE Id IN ('{ids_str}')"

    query += f" ORDER BY LastModifiedDate DESC LIMIT {limit}"

    logger.info("📥 Fetching contacts from Salesforce", limit=limit, specific_ids=bool(contact_ids))
    results = sf.query_all(query)
    contacts = results.get("records", [])
    logger.info("✅ Fetched contacts", count=len(contacts))

    return _clean_sf_records(contacts)


# ─── Transcript Log Extraction ────────────────────────────────
@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
def fetch_transcript_logs(
    contact_ids: list[str] | None = None,
    since: str | None = None,
    limit: int = 2000,
) -> list[dict]:
    """
    Fetch Transcript_Log__c records from Salesforce.
    These are loaded from Snowflake via rETL.

    Args:
        contact_ids: Optional filter by specific contact IDs.
        since: Optional ISO datetime string to fetch only newer records.
        limit: Max records to fetch.

    Returns:
        List of transcript log dictionaries.
    """
    sf = get_salesforce_client()

    query = """
        SELECT Id, Contact__c, Contact__r.Name, Transcript_Body__c,
               Transcript_Date__c, Channel__c, Agent_Name__c, External_Id__c,
               CreatedDate, LastModifiedDate
        FROM Transcript_Log__c
    """

    conditions = []
    if contact_ids:
        ids_str = "', '".join(contact_ids)
        conditions.append(f"Contact__c IN ('{ids_str}')")
    if since:
        conditions.append(f"CreatedDate >= {since}")

    if conditions:
        query += " WHERE " + " AND ".join(conditions)

    query += f" ORDER BY Transcript_Date__c DESC LIMIT {limit}"

    logger.info(
        "📥 Fetching transcript logs",
        contact_filter=bool(contact_ids),
        since=since,
        limit=limit,
    )
    results = sf.query_all(query)
    transcripts = results.get("records", [])
    logger.info("✅ Fetched transcript logs", count=len(transcripts))

    return _clean_sf_records(transcripts)


# ─── Email Message Extraction ────────────────────────────────
@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
def fetch_email_messages(
    contact_ids: list[str] | None = None,
    since: str | None = None,
    limit: int = 2000,
) -> list[dict]:
    """
    Fetch EmailMessage records from Salesforce.

    We join through EmailMessageRelation to find emails related to specific contacts.
    If no contact_ids provided, fetches recent emails with relation data.

    Args:
        contact_ids: Optional filter by contact IDs (via EmailMessageRelation).
        since: Optional ISO datetime string.
        limit: Max records to fetch.

    Returns:
        List of email message dictionaries.
    """
    sf = get_salesforce_client()

    if contact_ids:
        # First, find EmailMessage IDs related to these contacts
        ids_str = "', '".join(contact_ids)
        relation_query = f"""
            SELECT EmailMessageId, RelationId, RelationType, RelationAddress
            FROM EmailMessageRelation
            WHERE RelationId IN ('{ids_str}')
            LIMIT {limit}
        """
        rel_results = sf.query_all(relation_query)
        relations = rel_results.get("records", [])

        if not relations:
            logger.info("📭 No email relations found for contacts")
            return []

        # Build mapping: EmailMessageId -> contact_id
        email_to_contact = {}
        email_ids = set()
        for rel in relations:
            em_id = rel.get("EmailMessageId")
            contact_id = rel.get("RelationId")
            if em_id and contact_id:
                email_to_contact[em_id] = contact_id
                email_ids.add(em_id)

        # Fetch the actual EmailMessage records
        em_ids_str = "', '".join(email_ids)
        email_query = f"""
            SELECT Id, Subject, TextBody, HtmlBody, FromAddress, ToAddress,
                   CcAddress, MessageDate, Status, Incoming,
                   ParentId, CreatedDate
            FROM EmailMessage
            WHERE Id IN ('{em_ids_str}')
            ORDER BY MessageDate DESC
        """
    else:
        email_query = """
            SELECT Id, Subject, TextBody, HtmlBody, FromAddress, ToAddress,
                   CcAddress, MessageDate, Status, Incoming,
                   ParentId, CreatedDate
            FROM EmailMessage
        """
        conditions = []
        if since:
            conditions.append(f"CreatedDate >= {since}")
        if conditions:
            email_query += " WHERE " + " AND ".join(conditions)

        email_query += f" ORDER BY MessageDate DESC LIMIT {limit}"
        email_to_contact = {}

    logger.info("📥 Fetching email messages", contact_filter=bool(contact_ids), limit=limit)
    results = sf.query_all(email_query)
    emails = results.get("records", [])

    # Attach contact IDs to email records
    cleaned = _clean_sf_records(emails)
    if email_to_contact:
        for email in cleaned:
            email["_related_contact_id"] = email_to_contact.get(email.get("Id"), "")

    logger.info("✅ Fetched email messages", count=len(cleaned))
    return cleaned


# ─── Push Sentiment Back to Salesforce ────────────────────────
@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
def update_contact_sentiment(
    contact_id: str,
    score: float,
    label: str,
    summary: str,
    communications_count: int,
) -> dict:
    """
    Update Contact record with sentiment analysis results.

    Args:
        contact_id: Salesforce Contact ID.
        score: Sentiment score (-1.0 to 1.0).
        label: Sentiment label (Positive/Negative/Neutral/Mixed).
        summary: AI-generated sentiment summary.
        communications_count: Number of communications analyzed.

    Returns:
        Update result from Salesforce.
    """
    sf = get_salesforce_client()

    update_data = {
        "Sentiment_Score__c": round(score, 2),
        "Sentiment_Label__c": label,
        "Sentiment_Summary__c": summary[:131072],  # Respect field length
        "Last_Sentiment_Analysis__c": datetime.now(timezone.utc).isoformat(),
        "Analyzed_Communications__c": communications_count,
    }

    logger.info(
        "📤 Updating contact sentiment",
        contact_id=contact_id,
        score=score,
        label=label,
    )

    result = sf.Contact.update(contact_id, update_data)
    return result


@retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
def create_sentiment_log(
    contact_id: str,
    score: float,
    label: str,
    summary: str,
    chunks_analyzed: int,
    model_used: str,
) -> str:
    """
    Create a Sentiment_Analysis_Log__c audit record in Salesforce.

    Returns:
        The created record's ID.
    """
    sf = get_salesforce_client()

    log_data = {
        "Contact__c": contact_id,
        "Analysis_Date__c": datetime.now(timezone.utc).isoformat(),
        "Score__c": round(score, 2),
        "Label__c": label,
        "Summary__c": summary[:131072],
        "Chunks_Analyzed__c": chunks_analyzed,
        "Model_Used__c": model_used,
    }

    result = sf.Sentiment_Analysis_Log__c.create(log_data)
    log_id = result.get("id", "")
    logger.info("📋 Created sentiment log", log_id=log_id, contact_id=contact_id)
    return log_id


# ─── Utilities ────────────────────────────────────────────────
def _clean_sf_records(records: list[dict]) -> list[dict]:
    """Remove Salesforce metadata attributes from records."""
    cleaned = []
    for record in records:
        clean = {}
        for key, value in record.items():
            if key == "attributes":
                continue
            if isinstance(value, dict) and "attributes" in value:
                # Nested relationship object — clean it too
                clean[key] = {k: v for k, v in value.items() if k != "attributes"}
            else:
                clean[key] = value
        cleaned.append(clean)
    return cleaned
