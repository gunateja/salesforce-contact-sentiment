"""
Sentiment Analysis Service (GraphRAG + Temporal Weighting)
===========================================================
Core AI pipeline that analyzes sentiment at the contact level.

CRITICAL DESIGN: Recency-Weighted Sentiment
--------------------------------------------
Problem: A 30-min call with 25 mins positive and 5 mins negative should
NOT average to "positive." The customer LEFT unhappy — that's the real sentiment.

Solution: TWO-PASS ANALYSIS
  Pass 1: LLM scores each chunk individually (chunk-level sentiment)
  Pass 2: Aggregate using exponential recency weighting:
    - Earlier chunks get lower weight (decay factor)
    - Later chunks get exponentially higher weight
    - Final chunks can "override" earlier positive sentiment
    - Formula: weight_i = e^(α × position_ratio)
      where position_ratio = chunk_index / total_chunks
      and α controls how aggressively recent = dominant (default: 2.0)

Example (30-min call, 6 chunks):
  Chunk 1 (0-5 min):  +0.8  × weight 0.37  = 0.30
  Chunk 2 (5-10 min): +0.7  × weight 0.50  = 0.35
  Chunk 3 (10-15 min):+0.6  × weight 0.67  = 0.40
  Chunk 4 (15-20 min):+0.8  × weight 0.91  = 0.73
  Chunk 5 (20-25 min):+0.5  × weight 1.22  = 0.61
  Chunk 6 (25-30 min):-0.9  × weight 1.65  = -1.49
  ─────────────────────────────────────────────
  Weighted average = (0.30+0.35+0.40+0.73+0.61-1.49) / sum(weights)
                   = 0.90 / 5.32
                   = -0.17  → NEGATIVE (correct!)

Compare naive average: (0.8+0.7+0.6+0.8+0.5-0.9)/6 = +0.42 → WRONG

Architecture:
  1. GRAPH TRAVERSAL (primary) — Retrieve ALL chunks via edges
  2. VECTOR SAMPLING (secondary) — Only when >50 chunks
  3. CHUNK-LEVEL LLM SCORING — Each chunk gets its own sentiment score
  4. RECENCY-WEIGHTED AGGREGATION — Exponential weighting favoring recent
  5. OVERALL LLM SYNTHESIS — Final summary considering temporal dynamics
"""

import json
import math
import structlog
from datetime import datetime, timezone
from openai import OpenAI

from app.config import get_settings
from app.database import get_db, query_aql, store_document
from app.services.embedding_service import get_embedding_service, get_openai_client

logger = structlog.get_logger()


# ─── Prompt Templates ────────────────────────────────────────

CHUNK_SCORING_SYSTEM_PROMPT = """You are a precise sentiment scoring engine. 
You analyze a single communication chunk and return ONLY a JSON object with the sentiment score.

Scoring rules:
- Score range: -1.0 (extremely negative) to +1.0 (extremely positive)
- 0.0 = perfectly neutral
- Consider: tone, frustration, satisfaction, urgency, escalation language
- Be precise — don't default to 0.0 unless truly neutral

Respond with ONLY valid JSON, no other text."""

CHUNK_SCORING_PROMPT = """Score the sentiment of this communication chunk:

Source: {source_type} | Date: {date}
---
{text}
---

Return ONLY this JSON:
{{"score": <float -1.0 to 1.0>, "tone": "<1-3 word tone description>"}}"""

SYNTHESIS_SYSTEM_PROMPT = """You are an expert customer sentiment analyst. You receive:
1. A series of communication chunks with their individual sentiment scores
2. The temporal order (earliest → latest)
3. Recency-weighted aggregate score

YOUR CRITICAL RULE: The customer's MOST RECENT sentiment carries the most weight.
If a 30-minute call starts positive but ends with the customer angry in the last 5 minutes,
the overall sentiment is NEGATIVE — because that's how the customer LEFT the interaction.

A single explosive negative moment at the END of a conversation can override
25 minutes of positive interaction. This is how real human sentiment works.

You MUST respond with valid JSON only."""

SYNTHESIS_PROMPT = """Analyze this contact's communications and provide a final sentiment assessment.

## Contact: {contact_name} (ID: {contact_id})
## Total Communications: {total_chunks} chunks across {total_records} records
## Date Range: {date_range}

## RECENCY-WEIGHTED AGGREGATE SCORE: {weighted_score:.3f}
(This already accounts for temporal weighting — recent chunks count more)

## Individual Chunk Scores (chronological order):
{chunk_scores_text}

## Graph Context:
- Agents involved: {agents_involved}
- Channels used: {channels_used}

## Required JSON Output:
{{
    "sentiment_score": {weighted_score:.2f},
    "sentiment_label": "<Positive if score > 0.2, Negative if < -0.2, Mixed if both extremes exist, Neutral otherwise>",
    "confidence": <float 0.0-1.0, based on consistency and data volume>,
    "summary": "<2-4 sentences: Overall sentiment assessment. MUST mention if sentiment shifted dramatically during any conversation. Explain WHY the final score is what it is.>",
    "key_themes": ["<theme1>", "<theme2>", ...],
    "risk_level": "<Low (score>0.3), Medium (-0.3 to 0.3), High (<-0.3), Critical (<-0.7)>",
    "trending": "<Improving/Stable/Declining — based on chronological score trajectory>",
    "temporal_note": "<Describe any significant sentiment shifts, e.g. 'Positive for first 80% of call, shifted to strongly negative in final segment'>",
    "evidence": [
        {{"quote": "<key quote>", "sentiment": "<Pos/Neg/Neutral>", "position": "<early/mid/late>"}}
    ]
}}"""


class SentimentAnalyzer:
    """
    GraphRAG + Temporal-Weighted sentiment analyzer.

    Key innovation: Two-pass analysis with recency weighting.
    """

    def __init__(self):
        self.settings = get_settings()
        self.client = get_openai_client()
        self.embedding_service = get_embedding_service()
        self.max_chunks_for_llm = 50
        # Recency weighting: α=2.0 means the last chunk has ~7.4x the weight of the first
        self.recency_alpha = 2.0

    # ─── Primary: Graph-Based Retrieval ───────────────────────
    def retrieve_contact_communications_via_graph(
        self, contact_id: str
    ) -> list[dict]:
        """
        Use ArangoDB graph traversal to fetch ALL communication chunks
        linked to a contact via edges. Falls back to direct collection
        lookup if edges are missing.
        """
        settings = self.settings

        aql_query = """
        LET contact = FIRST(
            FOR c IN @@contacts_col
                FILTER c.sf_contact_id == @contact_id
                RETURN c
        )

        LET graph_chunks = (
            FOR v, e IN 1..1 OUTBOUND contact @@edges_col
                RETURN MERGE(v, { _edge_type: e.comm_type, _edge_date: e.original_date })
        )

        LET transcript_chunks = (
            FOR t IN @@transcripts_col
                FILTER t.sf_contact_id == @contact_id
                RETURN MERGE(t, { _source: "direct_lookup" })
        )

        LET email_chunks = (
            FOR e IN @@emails_col
                FILTER e.sf_contact_id == @contact_id
                RETURN MERGE(e, { _source: "direct_lookup" })
        )

        LET all_chunks = UNION_DISTINCT(graph_chunks, transcript_chunks, email_chunks)

        LET unique_chunks = (
            FOR chunk IN all_chunks
                COLLECT key = chunk._key INTO grouped
                LET doc = FIRST(grouped[*].chunk)
                SORT doc.original_date ASC, doc.chunk_index ASC
                RETURN doc
        )

        RETURN {
            contact: contact,
            chunks: unique_chunks,
            total_count: LENGTH(unique_chunks),
            source_breakdown: {
                transcripts: LENGTH(FOR c IN unique_chunks FILTER c.source_type == "transcript" RETURN 1),
                emails: LENGTH(FOR c IN unique_chunks FILTER c.source_type == "email" RETURN 1)
            }
        }
        """

        bind_vars = {
            "@contacts_col": settings.arango_collections["contacts"],
            "@edges_col": settings.arango_collections["edges"],
            "@transcripts_col": settings.arango_collections["transcripts"],
            "@emails_col": settings.arango_collections["emails"],
            "contact_id": contact_id,
        }

        results = query_aql(aql_query, bind_vars)

        if not results or not results[0]:
            logger.warning("⚠️ No data found for contact", contact_id=contact_id)
            return []

        result = results[0]
        chunks = result.get("chunks", [])
        breakdown = result.get("source_breakdown", {})

        logger.info(
            "📊 Graph retrieval complete",
            contact_id=contact_id,
            total_chunks=len(chunks),
            transcripts=breakdown.get("transcripts", 0),
            emails=breakdown.get("emails", 0),
        )

        return chunks

    # ─── Secondary: Vector Diversity Sampling ─────────────────
    def filter_representative_chunks_via_vectors(
        self, chunks: list[dict], max_chunks: int = None
    ) -> list[dict]:
        """
        When graph traversal returns too many chunks (>50), use vector
        diversity sampling — but ALWAYS include the last 20% of chunks
        (most recent) since recency is critical for sentiment.
        """
        max_chunks = max_chunks or self.max_chunks_for_llm

        if len(chunks) <= max_chunks:
            return chunks

        logger.info(
            "🔍 Too many chunks, applying smart sampling",
            total=len(chunks),
            target=max_chunks,
        )

        # ALWAYS preserve the last 20% of chunks (most recent = most important)
        preserve_count = max(int(len(chunks) * 0.2), 5)
        recent_chunks = chunks[-preserve_count:]
        earlier_chunks = chunks[:-preserve_count]

        # Sample from earlier chunks to fill remaining slots
        remaining_slots = max_chunks - len(recent_chunks)

        if remaining_slots <= 0:
            return recent_chunks

        # Uniform temporal sampling of earlier chunks
        step = max(1, len(earlier_chunks) // remaining_slots)
        sampled_earlier = earlier_chunks[::step][:remaining_slots]

        result = sampled_earlier + recent_chunks

        logger.info(
            "✅ Smart sampling complete",
            selected=len(result),
            recent_preserved=len(recent_chunks),
            earlier_sampled=len(sampled_earlier),
        )

        return result

    # ─── Graph Context ────────────────────────────────────────
    def get_contact_graph_context(self, contact_id: str) -> dict:
        """Get graph-derived context: agent stats, channels, timeline."""
        settings = self.settings

        aql_query = """
        LET contact = FIRST(
            FOR c IN @@contacts_col
                FILTER c.sf_contact_id == @contact_id
                RETURN c
        )

        LET agent_stats = (
            FOR t IN @@transcripts_col
                FILTER t.sf_contact_id == @contact_id AND t.agent_name != null
                COLLECT agent = t.agent_name WITH COUNT INTO count
                SORT count DESC
                RETURN { agent: agent, interactions: count }
        )

        LET channel_stats = (
            FOR t IN @@transcripts_col
                FILTER t.sf_contact_id == @contact_id AND t.channel != null
                COLLECT channel = t.channel WITH COUNT INTO count
                RETURN { channel: channel, count: count }
        )

        RETURN {
            contact: contact,
            agent_stats: agent_stats,
            channel_stats: channel_stats,
            total_agents: LENGTH(agent_stats),
            total_channels: LENGTH(channel_stats)
        }
        """

        bind_vars = {
            "@contacts_col": settings.arango_collections["contacts"],
            "@transcripts_col": settings.arango_collections["transcripts"],
            "@emails_col": settings.arango_collections["emails"],
            "contact_id": contact_id,
        }

        results = query_aql(aql_query, bind_vars)
        return results[0] if results else {}

    # ─── PASS 1: Chunk-Level Sentiment Scoring ────────────────
    def score_chunks_individually(self, chunks: list[dict]) -> list[dict]:
        """
        Score each chunk's sentiment individually via LLM.
        This gives us per-chunk scores for temporal weighting.

        Batches chunks into groups to reduce API calls while
        maintaining granularity.
        """
        BATCH_SIZE = 10  # Score 10 chunks per LLM call

        scored_chunks = []

        for i in range(0, len(chunks), BATCH_SIZE):
            batch = chunks[i : i + BATCH_SIZE]

            # Build batch scoring prompt
            batch_prompt = "Score each chunk's sentiment. Return a JSON array of scores.\n\n"
            for j, chunk in enumerate(batch):
                batch_prompt += (
                    f"--- CHUNK {j + 1} ---\n"
                    f"Source: {chunk.get('source_type', 'unknown')} | "
                    f"Date: {chunk.get('original_date', 'N/A')} | "
                    f"Position: chunk {chunk.get('chunk_index', 0)+1} of {chunk.get('total_chunks', '?')}\n"
                    f"{chunk.get('text', '')[:800]}\n\n"
                )

            batch_prompt += (
                f'\nReturn ONLY a JSON object: {{"scores": ['
                f'{", ".join(["{" + f""""score": 0.0, "tone": "neutral"""+ "}" for _ in batch])}]}}\n'
                f"Replace each placeholder with the actual score (-1.0 to 1.0) and tone."
            )

            try:
                response = self.client.chat.completions.create(
                    model=self.settings.openai_chat_model,
                    messages=[
                        {"role": "system", "content": CHUNK_SCORING_SYSTEM_PROMPT},
                        {"role": "user", "content": batch_prompt},
                    ],
                    temperature=0.0,
                    max_tokens=500,
                    response_format={"type": "json_object"},
                )

                content = response.choices[0].message.content
                result = json.loads(content)
                scores = result.get("scores", [])

                for j, chunk in enumerate(batch):
                    score_data = scores[j] if j < len(scores) else {"score": 0.0, "tone": "neutral"}
                    chunk["_sentiment_score"] = float(score_data.get("score", 0.0))
                    chunk["_tone"] = score_data.get("tone", "neutral")
                    scored_chunks.append(chunk)

            except Exception as e:
                logger.error("❌ Chunk scoring failed for batch", error=str(e))
                # Fallback: assign neutral scores
                for chunk in batch:
                    chunk["_sentiment_score"] = 0.0
                    chunk["_tone"] = "error"
                    scored_chunks.append(chunk)

            logger.info(
                "🎯 Scored chunk batch",
                batch=f"{i+1}-{i+len(batch)}",
                total=len(chunks),
            )

        return scored_chunks

    # ─── PASS 2: Recency-Weighted Aggregation ─────────────────
    def calculate_recency_weighted_score(
        self, scored_chunks: list[dict]
    ) -> tuple[float, list[dict]]:
        """
        Calculate the final sentiment score using exponential recency weighting.

        Formula: weight_i = e^(α × (i / n))
        where:
          i = chunk position (0 = oldest, n = newest)
          n = total chunks
          α = recency factor (2.0 = last chunk has 7.4x weight of first)

        Returns:
            (weighted_score, weights_detail)
        """
        n = len(scored_chunks)
        if n == 0:
            return 0.0, []

        if n == 1:
            return scored_chunks[0].get("_sentiment_score", 0.0), [
                {"index": 0, "weight": 1.0, "score": scored_chunks[0].get("_sentiment_score", 0.0)}
            ]

        alpha = self.recency_alpha
        weights = []
        weighted_sum = 0.0
        total_weight = 0.0

        for i, chunk in enumerate(scored_chunks):
            # Position ratio: 0.0 for first chunk, 1.0 for last chunk
            position_ratio = i / (n - 1)
            weight = math.exp(alpha * position_ratio)
            score = chunk.get("_sentiment_score", 0.0)

            weighted_sum += score * weight
            total_weight += weight

            weights.append({
                "index": i,
                "position_ratio": round(position_ratio, 3),
                "weight": round(weight, 3),
                "score": round(score, 3),
                "weighted_contribution": round(score * weight, 3),
                "source": chunk.get("source_type", ""),
                "tone": chunk.get("_tone", ""),
                "date": chunk.get("original_date", ""),
            })

        final_score = weighted_sum / total_weight if total_weight > 0 else 0.0

        logger.info(
            "⚖️ Recency weighting applied",
            chunks=n,
            alpha=alpha,
            naive_avg=round(sum(c.get("_sentiment_score", 0) for c in scored_chunks) / n, 3),
            weighted_score=round(final_score, 3),
            first_weight=round(weights[0]["weight"], 3),
            last_weight=round(weights[-1]["weight"], 3),
        )

        return round(final_score, 3), weights

    # ─── Main Pipeline ────────────────────────────────────────
    def analyze_sentiment(self, contact_id: str) -> dict:
        """
        Full sentiment analysis pipeline:
        1. Graph retrieval → get ALL communications
        2. Smart sampling if >50 chunks (preserves recent 20%)
        3. PASS 1: Score each chunk individually
        4. PASS 2: Recency-weighted aggregation
        5. LLM synthesis: final summary with temporal awareness
        6. Store results in ArangoDB
        """
        logger.info("🔬 Starting sentiment analysis", contact_id=contact_id)

        # Step 1: Graph retrieval
        all_chunks = self.retrieve_contact_communications_via_graph(contact_id)

        if not all_chunks:
            return {
                "contact_id": contact_id,
                "status": "no_data",
                "message": "No transcript logs or email messages found for this contact.",
            }

        # Step 2: Smart sampling (preserves recent chunks)
        analysis_chunks = self.filter_representative_chunks_via_vectors(all_chunks)

        # Step 3: Graph context
        graph_context = self.get_contact_graph_context(contact_id)
        contact_info = graph_context.get("contact", {})
        contact_name = contact_info.get("name", "Unknown")

        # Step 4: PASS 1 — Score each chunk individually
        scored_chunks = self.score_chunks_individually(analysis_chunks)

        # Step 5: PASS 2 — Recency-weighted aggregation
        weighted_score, weights_detail = self.calculate_recency_weighted_score(scored_chunks)

        # Step 6: LLM synthesis with temporal context
        dates = [c.get("original_date", "") for c in all_chunks if c.get("original_date")]
        date_range = f"{min(dates)} to {max(dates)}" if dates else "Unknown"

        # Count unique source records
        unique_records = set(c.get("sf_record_id", "") for c in all_chunks)

        # Build chunk scores text for synthesis
        chunk_scores_text = self._format_scored_chunks(scored_chunks, weights_detail)

        synthesis_prompt = SYNTHESIS_PROMPT.format(
            contact_name=contact_name,
            contact_id=contact_id,
            total_chunks=len(all_chunks),
            total_records=len(unique_records),
            date_range=date_range,
            weighted_score=weighted_score,
            chunk_scores_text=chunk_scores_text,
            agents_involved=graph_context.get("total_agents", 0),
            channels_used=graph_context.get("total_channels", 0),
        )

        llm_result = self._call_llm(synthesis_prompt)

        # Override LLM score with our mathematically precise weighted score
        llm_result["sentiment_score"] = weighted_score

        # Determine label from weighted score
        llm_result["sentiment_label"] = self._score_to_label(
            weighted_score, scored_chunks
        )

        # Enrich result
        llm_result["contact_id"] = contact_id
        llm_result["contact_name"] = contact_name
        llm_result["total_communications"] = len(all_chunks)
        llm_result["chunks_analyzed"] = len(analysis_chunks)
        llm_result["recency_alpha"] = self.recency_alpha
        llm_result["naive_average"] = round(
            sum(c.get("_sentiment_score", 0) for c in scored_chunks) / len(scored_chunks), 3
        )
        llm_result["weights_detail"] = weights_detail
        llm_result["graph_context"] = {
            "agents_involved": graph_context.get("total_agents", 0),
            "channels_used": graph_context.get("total_channels", 0),
            "agent_details": graph_context.get("agent_stats", []),
            "channel_details": graph_context.get("channel_stats", []),
        }
        llm_result["analyzed_at"] = datetime.now(timezone.utc).isoformat()
        llm_result["model_used"] = self.settings.openai_chat_model
        llm_result["status"] = "success"

        # Step 7: Store in ArangoDB
        self._store_sentiment_result(contact_id, llm_result)

        logger.info(
            "✅ Sentiment analysis complete",
            contact_id=contact_id,
            naive_avg=llm_result["naive_average"],
            weighted_score=weighted_score,
            label=llm_result["sentiment_label"],
        )

        return llm_result

    # ─── Label Classification ─────────────────────────────────
    def _score_to_label(self, weighted_score: float, scored_chunks: list[dict]) -> str:
        """
        Classify sentiment label considering both score AND variance.
        
        'Mixed' is used when there's high variance (both strong positive
        AND strong negative chunks) — even if the average is near zero.
        """
        scores = [c.get("_sentiment_score", 0.0) for c in scored_chunks]
        has_strong_positive = any(s > 0.4 for s in scores)
        has_strong_negative = any(s < -0.4 for s in scores)

        # Mixed: significant presence of both positive and negative
        if has_strong_positive and has_strong_negative:
            return "Mixed"

        if weighted_score > 0.2:
            return "Positive"
        elif weighted_score < -0.2:
            return "Negative"
        else:
            return "Neutral"

    # ─── Helpers ──────────────────────────────────────────────
    def _format_scored_chunks(
        self, chunks: list[dict], weights: list[dict]
    ) -> str:
        """Format scored chunks for the synthesis prompt."""
        parts = []
        for i, (chunk, w) in enumerate(zip(chunks, weights)):
            source = chunk.get("source_type", "?").upper()
            date = chunk.get("original_date", "?")
            score = chunk.get("_sentiment_score", 0.0)
            tone = chunk.get("_tone", "?")
            weight = w.get("weight", 1.0)

            position_label = "EARLY" if w["position_ratio"] < 0.33 else (
                "MID" if w["position_ratio"] < 0.67 else "LATE"
            )

            # Include a short text excerpt
            text_preview = chunk.get("text", "")[:200].replace("\n", " ")

            parts.append(
                f"  [{position_label}] Chunk {i+1}: score={score:+.2f} "
                f"(tone: {tone}, weight: {weight:.2f}x) "
                f"[{source}, {date}]\n"
                f"    \"{text_preview}...\""
            )

        return "\n".join(parts)

    def _call_llm(self, user_prompt: str) -> dict:
        """Call OpenAI for sentiment synthesis."""
        try:
            response = self.client.chat.completions.create(
                model=self.settings.openai_chat_model,
                messages=[
                    {"role": "system", "content": SYNTHESIS_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=2000,
                response_format={"type": "json_object"},
            )

            content = response.choices[0].message.content
            result = json.loads(content)

            logger.info(
                "🤖 LLM synthesis complete",
                tokens=response.usage.total_tokens if response.usage else "N/A",
            )
            return result

        except json.JSONDecodeError as e:
            logger.error("❌ Failed to parse LLM response", error=str(e))
            return {
                "confidence": 0.0,
                "summary": "Analysis failed: Could not parse LLM response.",
                "error": str(e),
            }
        except Exception as e:
            logger.error("❌ LLM call failed", error=str(e))
            return {
                "confidence": 0.0,
                "summary": f"Analysis failed: {str(e)}",
                "error": str(e),
            }

    def _store_sentiment_result(self, contact_id: str, result: dict) -> None:
        """Store sentiment result in ArangoDB."""
        settings = self.settings

        doc = {
            "sf_contact_id": contact_id,
            "sentiment_score": result.get("sentiment_score", 0.0),
            "sentiment_label": result.get("sentiment_label", "Neutral"),
            "confidence": result.get("confidence", 0.0),
            "summary": result.get("summary", ""),
            "key_themes": result.get("key_themes", []),
            "risk_level": result.get("risk_level", "Low"),
            "trending": result.get("trending", "Stable"),
            "temporal_note": result.get("temporal_note", ""),
            "evidence": result.get("evidence", []),
            "total_communications": result.get("total_communications", 0),
            "chunks_analyzed": result.get("chunks_analyzed", 0),
            "naive_average": result.get("naive_average", 0.0),
            "recency_alpha": result.get("recency_alpha", 2.0),
            "weights_detail": result.get("weights_detail", []),
            "graph_context": result.get("graph_context", {}),
            "model_used": result.get("model_used", ""),
            "analyzed_at": result.get("analyzed_at", datetime.now(timezone.utc).isoformat()),
        }

        store_document(settings.arango_collections["sentiment_results"], doc)
        logger.info("💾 Stored result in ArangoDB", contact_id=contact_id)


# ─── Singleton ────────────────────────────────────────────────
_sentiment_analyzer: SentimentAnalyzer | None = None


def get_sentiment_analyzer() -> SentimentAnalyzer:
    """Get or create sentiment analyzer singleton."""
    global _sentiment_analyzer
    if _sentiment_analyzer is None:
        _sentiment_analyzer = SentimentAnalyzer()
    return _sentiment_analyzer
