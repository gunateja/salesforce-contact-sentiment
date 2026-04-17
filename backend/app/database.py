"""
ArangoDB Database Manager
=========================
Handles database connection, collection creation, index setup,
and provides reusable database access throughout the application.
"""

import structlog
from arango import ArangoClient
from arango.database import StandardDatabase
from arango.exceptions import (
    DatabaseCreateError,
    CollectionCreateError,
)

from app.config import get_settings

logger = structlog.get_logger()

# ─── Module-level connection ─────────────────────────────────
_client: ArangoClient | None = None
_db: StandardDatabase | None = None


def get_arango_client() -> ArangoClient:
    """Get or create ArangoDB client singleton."""
    global _client
    if _client is None:
        settings = get_settings()
        _client = ArangoClient(hosts=settings.arango_host)
        logger.info("🔗 ArangoDB client created", host=settings.arango_host)
    return _client


def get_db() -> StandardDatabase:
    """Get the application database instance."""
    global _db
    if _db is None:
        raise RuntimeError("Database not initialized. Call init_database() first.")
    return _db


def init_database() -> StandardDatabase:
    """
    Initialize ArangoDB: create database, collections, and indexes.
    This is idempotent — safe to call multiple times.
    """
    global _db
    settings = get_settings()
    client = get_arango_client()

    # Connect to _system database to create our app database
    sys_db = client.db(
        "_system",
        username=settings.arango_username,
        password=settings.arango_root_password,
    )

    # Create application database if it doesn't exist
    if not sys_db.has_database(settings.arango_db_name):
        sys_db.create_database(settings.arango_db_name)
        logger.info("📦 Created database", name=settings.arango_db_name)
    else:
        logger.info("📦 Database already exists", name=settings.arango_db_name)

    # Connect to application database
    _db = client.db(
        settings.arango_db_name,
        username=settings.arango_username,
        password=settings.arango_root_password,
    )

    # Create document collections
    _create_document_collections(_db, settings)

    # Create edge collection
    _create_edge_collection(_db, settings)

    # Create indexes
    _create_indexes(_db, settings)

    return _db


def _create_document_collections(db: StandardDatabase, settings) -> None:
    """Create document collections if they don't exist."""
    doc_collections = ["contacts", "transcripts", "emails", "sentiment_results"]

    for name in doc_collections:
        col_name = settings.arango_collections[name]
        if not db.has_collection(col_name):
            db.create_collection(col_name)
            logger.info("📁 Created collection", name=col_name)
        else:
            logger.debug("📁 Collection exists", name=col_name)


def _create_edge_collection(db: StandardDatabase, settings) -> None:
    """Create edge collection for contact-communication relationships."""
    edge_name = settings.arango_collections["edges"]
    if not db.has_collection(edge_name):
        db.create_collection(edge_name, edge=True)
        logger.info("🔗 Created edge collection", name=edge_name)
    else:
        logger.debug("🔗 Edge collection exists", name=edge_name)


def _create_indexes(db: StandardDatabase, settings) -> None:
    """Create required indexes on collections."""

    # ── Contacts: index on sf_contact_id for quick lookups ────
    contacts_col = db.collection(settings.arango_collections["contacts"])
    contacts_col.add_persistent_index(
        fields=["sf_contact_id"],
        unique=True,
        name="idx_contacts_sf_id",
    )

    # ── Transcripts: persistent index + fulltext ──────────────
    transcripts_col = db.collection(settings.arango_collections["transcripts"])
    transcripts_col.add_persistent_index(
        fields=["sf_contact_id"],
        name="idx_transcripts_contact",
    )
    transcripts_col.add_persistent_index(
        fields=["source_type", "sf_record_id"],
        name="idx_transcripts_source",
    )

    # ── Emails: persistent index ──────────────────────────────
    emails_col = db.collection(settings.arango_collections["emails"])
    emails_col.add_persistent_index(
        fields=["sf_contact_id"],
        name="idx_emails_contact",
    )
    emails_col.add_persistent_index(
        fields=["source_type", "sf_record_id"],
        name="idx_emails_source",
    )

    # ── Sentiment Results: index on contact ───────────────────
    sentiment_col = db.collection(settings.arango_collections["sentiment_results"])
    sentiment_col.add_persistent_index(
        fields=["sf_contact_id"],
        name="idx_sentiment_contact",
    )
    sentiment_col.add_persistent_index(
        fields=["analyzed_at"],
        name="idx_sentiment_date",
    )

    # ── Edge collection indexes ───────────────────────────────
    edges_col = db.collection(settings.arango_collections["edges"])
    edges_col.add_persistent_index(
        fields=["_from", "_to"],
        name="idx_edges_from_to",
    )

    logger.info("🔑 All indexes created/verified")


def store_document(collection_name: str, document: dict) -> dict:
    """Insert or update a document in the specified collection."""
    db = get_db()
    col = db.collection(collection_name)

    # If document has _key, try to update; otherwise insert
    if "_key" in document:
        if col.has(document["_key"]):
            result = col.update(document)
            logger.debug("📝 Updated document", collection=collection_name, key=document["_key"])
            return result
        else:
            result = col.insert(document)
            logger.debug("📝 Inserted document", collection=collection_name, key=document["_key"])
            return result
    else:
        result = col.insert(document)
        logger.debug("📝 Inserted document", collection=collection_name)
        return result


def store_edge(from_id: str, to_id: str, edge_data: dict = None) -> dict:
    """Create an edge between two documents."""
    db = get_db()
    settings = get_settings()
    edges_col = db.collection(settings.arango_collections["edges"])

    edge_doc = {
        "_from": from_id,
        "_to": to_id,
        **(edge_data or {}),
    }

    result = edges_col.insert(edge_doc)
    logger.debug("🔗 Created edge", from_id=from_id, to_id=to_id)
    return result


def query_aql(query: str, bind_vars: dict = None) -> list:
    """Execute an AQL query and return results as a list."""
    db = get_db()
    cursor = db.aql.execute(query, bind_vars=bind_vars or {})
    return list(cursor)
