"""
FastAPI Application Entry Point
================================
Main application with CORS, lifecycle management, and route registration.
"""

import structlog
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.database import init_database, get_db
from app.routes import ingest, sentiment, sync, health

# ─── Structured Logging ──────────────────────────────────────
structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.dev.ConsoleRenderer(),
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(),
)

logger = structlog.get_logger()


# ─── App Lifecycle ────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize resources on startup, cleanup on shutdown."""
    settings = get_settings()
    logger.info("🚀 Starting Sentiment Analysis Backend", db=settings.arango_db_name)

    # Initialize ArangoDB
    init_database()
    logger.info("✅ ArangoDB initialized successfully")

    yield

    logger.info("🛑 Shutting down Sentiment Analysis Backend")


# ─── FastAPI App ──────────────────────────────────────────────
app = FastAPI(
    title="Salesforce Contact Sentiment Analysis",
    description=(
        "AI-powered sentiment analysis for Salesforce contacts "
        "using transcript logs, email messages, ArangoDB, and RAG."
    ),
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# ─── CORS ─────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Routes ───────────────────────────────────────────────────
app.include_router(health.router, tags=["Health"])
app.include_router(ingest.router, prefix="/api/ingest", tags=["Data Ingestion"])
app.include_router(sentiment.router, prefix="/api/analyze", tags=["Sentiment Analysis"])
app.include_router(sync.router, prefix="/api/sync", tags=["Salesforce Sync"])
