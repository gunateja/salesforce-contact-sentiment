"""
Text Chunking Service
=====================
Splits large text documents (transcripts, emails) into semantic chunks
suitable for embedding and RAG retrieval.

Uses LangChain's RecursiveCharacterTextSplitter for intelligent splitting
that respects sentence and paragraph boundaries.
"""

import re
import hashlib
import structlog
from datetime import datetime, timezone
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import get_settings

logger = structlog.get_logger()


class ChunkingService:
    """Handles text chunking for transcripts and emails."""

    def __init__(self):
        settings = get_settings()
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
            length_function=len,
            separators=["\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", ""],
            is_separator_regex=False,
        )

    def chunk_transcript(
        self,
        transcript: dict,
        contact_id: str,
    ) -> list[dict]:
        """
        Chunk a transcript log into smaller pieces.

        Args:
            transcript: Raw transcript record from Salesforce.
            contact_id: Associated Salesforce Contact ID.

        Returns:
            List of chunk dictionaries ready for embedding/storage.
        """
        body = transcript.get("Transcript_Body__c") or ""
        if not body.strip():
            logger.warning("⚠️ Empty transcript body", record_id=transcript.get("Id"))
            return []

        # Clean the text
        cleaned_text = self._clean_text(body)

        # Split into chunks
        chunks = self.splitter.split_text(cleaned_text)

        # Build chunk documents
        chunk_docs = []
        for idx, chunk_text in enumerate(chunks):
            chunk_id = self._generate_chunk_id(transcript.get("Id", ""), idx)

            chunk_doc = {
                "_key": chunk_id,
                "sf_contact_id": contact_id,
                "sf_record_id": transcript.get("Id", ""),
                "source_type": "transcript",
                "channel": transcript.get("Channel__c", "unknown"),
                "agent_name": transcript.get("Agent_Name__c", ""),
                "chunk_index": idx,
                "total_chunks": len(chunks),
                "text": chunk_text,
                "char_count": len(chunk_text),
                "original_date": transcript.get("Transcript_Date__c", ""),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "embedding": None,  # Will be populated by embedding service
            }
            chunk_docs.append(chunk_doc)

        logger.info(
            "✂️ Chunked transcript",
            record_id=transcript.get("Id"),
            chunks=len(chunk_docs),
            original_length=len(body),
        )

        return chunk_docs

    def chunk_email(
        self,
        email: dict,
        contact_id: str,
    ) -> list[dict]:
        """
        Chunk an email message into smaller pieces.

        Combines subject + body for richer context per chunk.

        Args:
            email: Raw EmailMessage record from Salesforce.
            contact_id: Associated Salesforce Contact ID.

        Returns:
            List of chunk dictionaries ready for embedding/storage.
        """
        subject = email.get("Subject") or ""
        text_body = email.get("TextBody") or ""
        html_body = email.get("HtmlBody") or ""

        # Prefer TextBody; fall back to stripped HtmlBody
        body = text_body if text_body.strip() else self._strip_html(html_body)
        if not body.strip():
            logger.warning("⚠️ Empty email body", record_id=email.get("Id"))
            return []

        # Build full text with subject for context
        direction = "INBOUND" if email.get("Incoming") else "OUTBOUND"
        full_text = (
            f"[Email - {direction}] Subject: {subject}\n"
            f"From: {email.get('FromAddress', 'unknown')}\n"
            f"To: {email.get('ToAddress', 'unknown')}\n"
            f"Date: {email.get('MessageDate', '')}\n\n"
            f"{body}"
        )

        cleaned_text = self._clean_text(full_text)
        chunks = self.splitter.split_text(cleaned_text)

        chunk_docs = []
        for idx, chunk_text in enumerate(chunks):
            chunk_id = self._generate_chunk_id(email.get("Id", ""), idx)

            chunk_doc = {
                "_key": chunk_id,
                "sf_contact_id": contact_id,
                "sf_record_id": email.get("Id", ""),
                "source_type": "email",
                "direction": direction.lower(),
                "subject": subject,
                "from_address": email.get("FromAddress", ""),
                "to_address": email.get("ToAddress", ""),
                "chunk_index": idx,
                "total_chunks": len(chunks),
                "text": chunk_text,
                "char_count": len(chunk_text),
                "original_date": email.get("MessageDate", ""),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "embedding": None,  # Will be populated by embedding service
            }
            chunk_docs.append(chunk_doc)

        logger.info(
            "✂️ Chunked email",
            record_id=email.get("Id"),
            chunks=len(chunk_docs),
            direction=direction,
        )

        return chunk_docs

    # ─── Helpers ──────────────────────────────────────────────

    def _clean_text(self, text: str) -> str:
        """Clean raw text: normalize whitespace, remove control chars."""
        # Remove null bytes and control characters
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
        # Normalize whitespace (but preserve newlines for structure)
        text = re.sub(r"[ \t]+", " ", text)
        # Remove excessive newlines (more than 2 consecutive)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def _strip_html(self, html: str) -> str:
        """Basic HTML tag removal. Falls back to regex if no parser available."""
        if not html:
            return ""
        # Remove HTML tags
        text = re.sub(r"<br\s*/?>", "\n", html, flags=re.IGNORECASE)
        text = re.sub(r"<p[^>]*>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"</p>", "\n", text, flags=re.IGNORECASE)
        text = re.sub(r"<[^>]+>", "", text)
        # Decode common HTML entities
        text = text.replace("&amp;", "&")
        text = text.replace("&lt;", "<")
        text = text.replace("&gt;", ">")
        text = text.replace("&nbsp;", " ")
        text = text.replace("&quot;", '"')
        return text.strip()

    def _generate_chunk_id(self, record_id: str, chunk_index: int) -> str:
        """Generate a deterministic, unique chunk key."""
        raw = f"{record_id}_{chunk_index}"
        return hashlib.md5(raw.encode()).hexdigest()


# ─── Module-level singleton ──────────────────────────────────
_chunking_service: ChunkingService | None = None


def get_chunking_service() -> ChunkingService:
    """Get or create chunking service singleton."""
    global _chunking_service
    if _chunking_service is None:
        _chunking_service = ChunkingService()
    return _chunking_service
