# 🎯 Salesforce Contact Sentiment Analysis

**AI-powered sentiment analysis for Salesforce Contacts** using a hybrid **GraphRAG** approach — combining ArangoDB graph traversals with LLM analysis to determine customer sentiment from transcript logs and email messages.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                        SALESFORCE                                   │
│  ┌──────────────┐  ┌──────────────┐  ┌────────────────────────┐    │
│  │ Transcript    │  │ EmailMessage │  │ Contact                │    │
│  │ Log__c        │  │ (Standard)   │  │ - Sentiment_Score__c   │    │
│  │ (from rETL)   │  │              │  │ - Sentiment_Label__c   │    │
│  └──────┬───────┘  └──────┬───────┘  │ - Sentiment_Summary__c │    │
│         │                  │          └────────────▲───────────┘    │
│         │                  │                       │                │
│  ┌──────┴──────────────────┴───────────────────────┴───────┐       │
│  │              LWC: Contact Sentiment Card                │       │
│  └─────────────────────────────────────────────────────────┘       │
└────────────────────────────┬───────────────────────────────────────┘
                             │ REST API
                             ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    FASTAPI BACKEND                                  │
│  ┌────────────────┐  ┌────────────────┐  ┌──────────────────┐     │
│  │ Data Ingestion  │  │ AI Pipeline    │  │ Salesforce Sync  │     │
│  │ /api/ingest/*   │  │ /api/analyze/* │  │ /api/sync/*      │     │
│  └───────┬────────┘  └───────┬────────┘  └─────────┬────────┘     │
│          │                   │                      │               │
│  ┌───────┴───────────────────┴──────────────────────┴────────┐     │
│  │                    SERVICE LAYER                           │     │
│  │  • Chunking Service (RecursiveCharacterTextSplitter)      │     │
│  │  • Embedding Service (OpenAI text-embedding-3-small)      │     │
│  │  • Sentiment Service (GraphRAG + GPT-4o)                  │     │
│  │  • Salesforce Service (simple-salesforce)                  │     │
│  └───────────────────────────┬───────────────────────────────┘     │
└──────────────────────────────┬─────────────────────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────────────┐
│                        ARANGODB                                     │
│                                                                     │
│  Document Collections:          Edge Collection:                    │
│  ┌────────────┐                 ┌──────────────────────────┐       │
│  │ contacts   │─── OUTBOUND ──▶│ contact_communications   │       │
│  └────────────┘                 └──────┬───────────────────┘       │
│  ┌────────────┐                        │                            │
│  │ transcripts│◀──── TO ───────────────┤                            │
│  │ + embeddings│                       │                            │
│  └────────────┘                        │                            │
│  ┌────────────┐                        │                            │
│  │ emails     │◀──── TO ───────────────┘                            │
│  │ + embeddings│                                                    │
│  └────────────┘                                                     │
│  ┌──────────────────┐                                               │
│  │ sentiment_results │                                              │
│  └──────────────────┘                                               │
└─────────────────────────────────────────────────────────────────────┘
```

## Why GraphRAG over Pure Vector Search?

| Aspect | Graph Traversal (Primary) | Vector Search (Secondary) |
|--------|--------------------------|---------------------------|
| **Goal** | Retrieve ALL communications for a contact | Select representative subset when too many |
| **Completeness** | ✅ 100% coverage via edges | ❌ Only returns similar chunks |
| **Performance** | ✅ O(edges) — fast for known relationships | 🔶 O(n) scan across all vectors |
| **Use Case** | "Get everything for this contact" | "Find the most diverse subset of 50" |
| **Data Model** | Natural Contact→Communication relationship | Semantic similarity |

**Our approach**: Graph traversal gathers all chunks, vector diversity sampling kicks in only when chunks exceed the LLM context window (>50 chunks), ensuring the most representative subset is analyzed.

---

## Quick Start

### 1. Prerequisites
- Docker & Docker Compose
- Python 3.11+
- OpenAI API key
- Salesforce org with API access

### 2. Setup

```bash
# Clone and enter project
cd d:\Sentiment

# Copy environment config
copy .env.example .env
# Edit .env with your credentials (OpenAI key, Salesforce creds)

# Start services (ArangoDB + Backend)
docker-compose up -d

# Or run locally without Docker:
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### 3. Deploy Salesforce Metadata

1. Create `Transcript_Log__c` custom object (see `salesforce/objects/`)
2. Create `Sentiment_Analysis_Log__c` custom object
3. Add custom fields to Contact (`Sentiment_Score__c`, `Sentiment_Label__c`, etc.)
4. Deploy `contactSentimentCard` LWC to your org
5. Add the LWC to your Contact Lightning Record Page via App Builder

### 4. Run the Pipeline

```bash
# Set your API token header
TOKEN="your-secure-api-token-here"

# Step 1: Ingest contacts from Salesforce → ArangoDB graph
curl -X POST http://localhost:8000/api/ingest/contacts \
  -H "X-API-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"limit": 100}'

# Step 2: Ingest transcripts (chunk → embed → graph edges)
curl -X POST http://localhost:8000/api/ingest/transcripts \
  -H "X-API-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"limit": 500}'

# Step 3: Ingest emails (chunk → embed → graph edges)
curl -X POST http://localhost:8000/api/ingest/emails \
  -H "X-API-Token: $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"limit": 500}'

# Step 4: Analyze sentiment for a contact (GraphRAG + LLM)
curl -X POST http://localhost:8000/api/analyze/sentiment/003XXXXXXXXXXXXXXX \
  -H "X-API-Token: $TOKEN"

# Step 5: Push results back to Salesforce
curl -X POST http://localhost:8000/api/sync/salesforce/003XXXXXXXXXXXXXXX \
  -H "X-API-Token: $TOKEN"
```

---

## API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | Service health check |
| POST | `/api/ingest/contacts` | Pull contacts → ArangoDB graph nodes |
| POST | `/api/ingest/transcripts` | Chunk + embed transcripts → graph nodes + edges |
| POST | `/api/ingest/emails` | Chunk + embed emails → graph nodes + edges |
| POST | `/api/ingest/all` | Run full ingestion pipeline |
| POST | `/api/analyze/sentiment/{id}` | Analyze single contact (GraphRAG) |
| POST | `/api/analyze/sentiment/bulk` | Analyze multiple contacts (background) |
| GET | `/api/analyze/status/{id}` | Get latest analysis result |
| GET | `/api/analyze/graph/{id}` | Get graph insights (agents, channels, timeline) |
| POST | `/api/sync/salesforce` | Push all results to Salesforce |
| POST | `/api/sync/salesforce/{id}` | Push single contact result |

All endpoints (except `/health`) require `X-API-Token` header.

---

## Project Structure

```
d:\Sentiment\
├── docker-compose.yml              # ArangoDB + Backend services
├── .env.example                     # Environment variable template
├── .gitignore
├── README.md
│
├── backend/                         # FastAPI Python backend
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── __init__.py
│       ├── main.py                  # FastAPI app entry point
│       ├── config.py                # Settings (pydantic-settings)
│       ├── auth.py                  # API token authentication
│       ├── database.py              # ArangoDB manager (collections, indexes, CRUD)
│       ├── routes/
│       │   ├── health.py            # Health check
│       │   ├── ingest.py            # Data ingestion (SF → Chunk → Embed → Graph)
│       │   ├── sentiment.py         # Sentiment analysis (GraphRAG + LLM)
│       │   └── sync.py              # Push results back to Salesforce
│       └── services/
│           ├── salesforce_service.py # Salesforce API interactions
│           ├── chunking_service.py   # Text splitting (RecursiveCharacterTextSplitter)
│           ├── embedding_service.py  # OpenAI embeddings (text-embedding-3-small)
│           └── sentiment_service.py  # Core GraphRAG sentiment analyzer
│
└── salesforce/                      # Salesforce metadata
    ├── objects/
    │   ├── Transcript_Log__c.object-meta.xml
    │   ├── Sentiment_Analysis_Log__c.object-meta.xml
    │   └── Contact/fields/
    │       └── Sentiment_Score__c.field-meta.xml
    └── lwc/
        └── contactSentimentCard/    # Lightning Web Component
            ├── contactSentimentCard.js
            ├── contactSentimentCard.html
            ├── contactSentimentCard.css
            └── contactSentimentCard.js-meta.xml
```

## AI Pipeline Details

1. **Chunking** — `RecursiveCharacterTextSplitter` (1000 chars, 200 overlap) respects sentence boundaries
2. **Embedding** — OpenAI `text-embedding-3-small` (1536 dimensions) for each chunk
3. **Graph Storage** — Chunks stored as nodes, edges link Contact → Chunks
4. **Graph Retrieval** — AQL traversal: `Contact → OUTBOUND edges → All Chunks`
5. **Vector Diversity Sampling** — When >50 chunks, selects the most diverse subset via maximal distance sampling
6. **LLM Analysis** — GPT-4o with structured JSON output for sentiment score, label, summary, themes, risk, and trending
7. **Graph Enrichment** — Agent interaction patterns, channel distribution, and communication timeline from graph analytics
