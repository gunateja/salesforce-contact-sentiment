"""
Embedding Service
=================
Generates vector embeddings for text chunks using OpenAI's
text-embedding-3-small model and stores them in ArangoDB.

Supports batch processing to optimize API calls and stay
within rate limits.
"""

import structlog
import numpy as np
from openai import OpenAI
from tenacity import retry, stop_after_attempt, wait_exponential

from app.config import get_settings

logger = structlog.get_logger()

# ─── Module-level client ─────────────────────────────────────
_openai_client: OpenAI | None = None


def get_openai_client() -> OpenAI:
    """Get or create OpenAI client singleton."""
    global _openai_client
    if _openai_client is None:
        settings = get_settings()
        _openai_client = OpenAI(api_key=settings.openai_api_key)
        logger.info("🔗 OpenAI client initialized")
    return _openai_client


class EmbeddingService:
    """Generates and manages text embeddings."""

    def __init__(self):
        self.settings = get_settings()
        self.client = get_openai_client()
        self.model = self.settings.openai_embedding_model
        self.dimensions = self.settings.embedding_dimensions
        self.batch_size = 100  # OpenAI allows up to 2048 inputs per request

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=30))
    def generate_embedding(self, text: str) -> list[float]:
        """
        Generate embedding for a single text string.

        Args:
            text: Input text to embed.

        Returns:
            List of floats representing the embedding vector.
        """
        if not text.strip():
            return [0.0] * self.dimensions

        response = self.client.embeddings.create(
            input=text,
            model=self.model,
            dimensions=self.dimensions,
        )

        embedding = response.data[0].embedding
        return embedding

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=30))
    def generate_embeddings_batch(self, texts: list[str]) -> list[list[float]]:
        """
        Generate embeddings for a batch of texts.

        Args:
            texts: List of text strings to embed.

        Returns:
            List of embedding vectors (same order as input).
        """
        if not texts:
            return []

        all_embeddings = []

        # Process in batches
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]

            # Replace empty strings with a placeholder
            processed_batch = [t if t.strip() else "empty" for t in batch]

            response = self.client.embeddings.create(
                input=processed_batch,
                model=self.model,
                dimensions=self.dimensions,
            )

            # Sort by index to maintain order
            sorted_data = sorted(response.data, key=lambda x: x.index)
            batch_embeddings = [item.embedding for item in sorted_data]
            all_embeddings.extend(batch_embeddings)

            logger.info(
                "🧮 Generated embeddings batch",
                batch_start=i,
                batch_size=len(batch),
                total=len(texts),
            )

        return all_embeddings

    def embed_chunks(self, chunks: list[dict]) -> list[dict]:
        """
        Generate embeddings for a list of chunk documents and
        attach the embeddings to each chunk.

        Args:
            chunks: List of chunk dicts (must have 'text' field).

        Returns:
            Same list with 'embedding' field populated.
        """
        if not chunks:
            return chunks

        texts = [chunk.get("text", "") for chunk in chunks]
        embeddings = self.generate_embeddings_batch(texts)

        for chunk, embedding in zip(chunks, embeddings):
            chunk["embedding"] = embedding

        logger.info("✅ Embedded all chunks", count=len(chunks))
        return chunks

    def compute_similarity(
        self, embedding_a: list[float], embedding_b: list[float]
    ) -> float:
        """
        Compute cosine similarity between two embedding vectors.

        Returns:
            Similarity score between -1.0 and 1.0.
        """
        a = np.array(embedding_a)
        b = np.array(embedding_b)

        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)

        if norm_a == 0 or norm_b == 0:
            return 0.0

        return float(np.dot(a, b) / (norm_a * norm_b))


# ─── Module-level singleton ──────────────────────────────────
_embedding_service: EmbeddingService | None = None


def get_embedding_service() -> EmbeddingService:
    """Get or create embedding service singleton."""
    global _embedding_service
    if _embedding_service is None:
        _embedding_service = EmbeddingService()
    return _embedding_service
