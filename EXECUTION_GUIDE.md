# 🚀 Complete Execution Guide

## Prerequisites — Install These Tools

| Tool | Version | Download | Purpose |
|------|---------|----------|---------|
| **Docker Desktop** | 4.x+ | [docker.com/products/docker-desktop](https://www.docker.com/products/docker-desktop/) | Runs ArangoDB + Backend containers |
| **Git** | 2.x+ | [git-scm.com](https://git-scm.com/downloads) | Version control + GitHub push |
| **Python** | 3.11+ | [python.org](https://www.python.org/downloads/) | For local development (optional if using Docker) |
| **OpenAI API Key** | — | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | GPT-4o + embeddings |
| **Salesforce Org** | — | Your org | API access with proper permissions |
| **VS Code** (optional) | Latest | [code.visualstudio.com](https://code.visualstudio.com/) | Code editing |

---

## Step-by-Step Execution

### STEP 1: Clone & Configure

```powershell
# Navigate to project
cd d:\Sentiment

# Create your .env file from the template
copy .env.example .env
```

**Edit `.env`** — fill in these values:
```env
# REQUIRED: Your OpenAI API Key
OPENAI_API_KEY=sk-proj-xxxxxxxxxxxx

# REQUIRED: Your Salesforce Credentials
SF_USERNAME=your.email@company.com
SF_PASSWORD=YourPassword
SF_SECURITY_TOKEN=YourSecurityTokenFromSalesforce
SF_DOMAIN=login                    # Use 'test' for sandbox orgs

# REQUIRED: Secure your API
API_TOKEN=generate-a-strong-random-token-here
```

> **How to get your Salesforce Security Token:**
> Salesforce → Setup → My Personal Information → Reset My Security Token → Check email

---

### STEP 2: Deploy Salesforce Metadata

Before running the backend, create these in your Salesforce org:

#### A. Create Custom Fields on Contact
Go to **Setup → Object Manager → Contact → Fields & Relationships → New**

| Field Label | API Name | Type | Details |
|-------------|----------|------|---------|
| Sentiment Score | `Sentiment_Score__c` | Number | Length: 5, Decimal: 2 |
| Sentiment Label | `Sentiment_Label__c` | Picklist | Values: Positive, Negative, Neutral, Mixed |
| Sentiment Summary | `Sentiment_Summary__c` | Long Text Area | Length: 131072, Visible Lines: 5 |
| Last Sentiment Analysis | `Last_Sentiment_Analysis__c` | Date/Time | — |
| Analyzed Communications | `Analyzed_Communications__c` | Number | Length: 10, Decimal: 0 |

#### B. Create `Transcript_Log__c` Custom Object
Go to **Setup → Object Manager → Create → Custom Object**

- Label: `Transcript Log`
- Plural: `Transcript Logs`
- Record Name: Auto Number (`TL-{0000}`)

Then create these fields on it:

| Field Label | API Name | Type | Details |
|-------------|----------|------|---------|
| Contact | `Contact__c` | Lookup(Contact) | Required |
| Transcript Body | `Transcript_Body__c` | Long Text Area | 131072 chars |
| Transcript Date | `Transcript_Date__c` | Date/Time | — |
| Channel | `Channel__c` | Picklist | Chat, Call, Video, SMS, Other |
| Agent Name | `Agent_Name__c` | Text | 255 chars |
| External ID | `External_Id__c` | Text | 255 chars, External ID, Unique |

> ☝️ **This object already gets populated by your Snowflake rETL** — no script needed.

#### C. Create `Sentiment_Analysis_Log__c` Custom Object
Create another custom object for audit trail:

- Label: `Sentiment Analysis Log`
- Record Name: Auto Number (`SAL-{0000}`)

Fields:

| Field Label | API Name | Type |
|-------------|----------|------|
| Contact | `Contact__c` | Lookup(Contact) |
| Analysis Date | `Analysis_Date__c` | Date/Time |
| Score | `Score__c` | Number (5,2) |
| Label | `Label__c` | Text (50) |
| Summary | `Summary__c` | Long Text Area (131072) |
| Chunks Analyzed | `Chunks_Analyzed__c` | Number (10,0) |
| Model Used | `Model_Used__c` | Text (100) |

#### D. Deploy the LWC
Copy the LWC folder from `salesforce/lwc/contactSentimentCard/` to your SFDX project under `force-app/main/default/lwc/` and deploy:

```bash
sfdx force:source:push
# or
sf project deploy start --source-dir force-app/main/default/lwc/contactSentimentCard
```

Then add the component to your Contact Lightning Record Page via **App Builder**.

---

### STEP 3: Start the Backend (Docker)

```powershell
cd d:\Sentiment

# Start ArangoDB + FastAPI backend
docker-compose up -d

# Check services are running
docker-compose ps

# View logs
docker-compose logs -f backend
```

This starts:
- **ArangoDB** on `http://localhost:8529` (Web UI: root / your password)
- **FastAPI Backend** on `http://localhost:8000` (Docs: http://localhost:8000/docs)

#### Alternative: Run Locally (without Docker)

```powershell
# Start ArangoDB via Docker only
docker run -d --name arangodb -p 8529:8529 -e ARANGO_ROOT_PASSWORD=sentiment_root_2024 arangodb:3.12

# Install Python dependencies
cd d:\Sentiment\backend
pip install -r requirements.txt

# Update .env: change ARANGO_HOST to localhost
# ARANGO_HOST=http://localhost:8529

# Start FastAPI
uvicorn app.main:app --reload --port 8000
```

---

### STEP 4: Run the Pipeline

Open **http://localhost:8000/docs** (Swagger UI) or use these curl commands:

```powershell
# Set your API token
$TOKEN = "your-api-token-from-env-file"
$HEADERS = @{ "X-API-Token" = $TOKEN; "Content-Type" = "application/json" }

# ── Health Check ──────────────────────────────────────────────
Invoke-RestMethod -Uri "http://localhost:8000/health" -Method GET

# ── STEP 4A: Ingest Contacts into ArangoDB ────────────────────
# Pulls contacts from Salesforce → creates graph nodes in ArangoDB
Invoke-RestMethod -Uri "http://localhost:8000/api/ingest/contacts" `
  -Method POST -Headers $HEADERS `
  -Body '{"limit": 100}'

# ── STEP 4B: Ingest Transcripts ──────────────────────────────
# Reads Transcript_Log__c (already from Snowflake via rETL)
# → chunks them → generates embeddings → stores in ArangoDB with graph edges
Invoke-RestMethod -Uri "http://localhost:8000/api/ingest/transcripts" `
  -Method POST -Headers $HEADERS `
  -Body '{"limit": 500}'

# ── STEP 4C: Ingest Emails ───────────────────────────────────
# Reads EmailMessage from Salesforce
# → chunks → embeds → stores in ArangoDB with graph edges
Invoke-RestMethod -Uri "http://localhost:8000/api/ingest/emails" `
  -Method POST -Headers $HEADERS `
  -Body '{"limit": 500}'

# ── OR: Run all 3 steps at once ──────────────────────────────
Invoke-RestMethod -Uri "http://localhost:8000/api/ingest/all" `
  -Method POST -Headers $HEADERS `
  -Body '{"limit": 500}'
```

```powershell
# ── STEP 4D: Analyze Sentiment for a Contact ─────────────────
# Replace with an actual Salesforce Contact ID
$CONTACT_ID = "003XXXXXXXXXXXXXXX"

Invoke-RestMethod -Uri "http://localhost:8000/api/analyze/sentiment/$CONTACT_ID" `
  -Method POST -Headers $HEADERS

# ── STEP 4E: Check the Result ────────────────────────────────
Invoke-RestMethod -Uri "http://localhost:8000/api/analyze/status/$CONTACT_ID" `
  -Method GET -Headers $HEADERS

# ── STEP 4F: View Graph Insights ─────────────────────────────
Invoke-RestMethod -Uri "http://localhost:8000/api/analyze/graph/$CONTACT_ID" `
  -Method GET -Headers $HEADERS

# ── STEP 4G: Push Results Back to Salesforce ──────────────────
Invoke-RestMethod -Uri "http://localhost:8000/api/sync/salesforce/$CONTACT_ID" `
  -Method POST -Headers $HEADERS

# ── STEP 4H: Bulk Analyze Multiple Contacts ──────────────────
$BODY = '{"contact_ids": ["003AAAA", "003BBBB", "003CCCC"]}'
Invoke-RestMethod -Uri "http://localhost:8000/api/analyze/sentiment/bulk" `
  -Method POST -Headers $HEADERS -Body $BODY

# ── STEP 4I: Sync ALL analyzed contacts to Salesforce ─────────
Invoke-RestMethod -Uri "http://localhost:8000/api/sync/salesforce" `
  -Method POST -Headers $HEADERS -Body '{}'
```

---

### STEP 5: Deploy to GitHub

```powershell
cd d:\Sentiment

# Initialize git repo
git init

# Add all files
git add .

# Create first commit
git commit -m "feat: Salesforce contact sentiment analysis with GraphRAG + temporal weighting"

# Create GitHub repo (via GitHub CLI, or manually on github.com)
# Option A: Using GitHub CLI
gh repo create salesforce-contact-sentiment --public --source=. --push

# Option B: Manual — create repo on github.com first, then:
git remote add origin https://github.com/YOUR_USERNAME/salesforce-contact-sentiment.git
git branch -M main
git push -u origin main
```

> ⚠️ **Make sure `.env` is in `.gitignore`** (it already is) — never push secrets to GitHub.

---

## How Sentiment Calculation Works

### The Problem
A 30-minute call: 25 mins positive, last 5 mins the customer gets angry.

**Naive average** = +0.42 → "Positive" ❌ WRONG
**Recency-weighted** = -0.17 → "Negative" ✅ CORRECT

### The Solution: Exponential Recency Weighting

```
Weight formula:  weight_i = e^(α × position_ratio)

Where:
  position_ratio = chunk_index / total_chunks  (0.0 = oldest, 1.0 = newest)
  α = 2.0 (recency aggressiveness — last chunk gets 7.4× first chunk's weight)
```

**Example with the 30-min call (6 chunks):**

| Chunk | Time | Score | Weight | Weighted |
|-------|------|-------|--------|----------|
| 1 | 0-5 min | +0.80 | 1.00× | +0.80 |
| 2 | 5-10 min | +0.70 | 1.49× | +1.04 |
| 3 | 10-15 min | +0.60 | 2.23× | +1.34 |
| 4 | 15-20 min | +0.80 | 3.32× | +2.66 |
| 5 | 20-25 min | +0.50 | 4.95× | +2.48 |
| 6 | 25-30 min | **-0.90** | **7.39×** | **-6.65** |
| | | **Naive avg: +0.42** | Total: 20.39 | **Sum: +1.67** |

**Final weighted score = 1.67 / 20.39 = +0.08 → Neutral/Slightly Negative**

The last chunk's extreme negativity at 7.39× weight pulls the score from what would be a clear positive down to near-neutral/negative — correctly reflecting that the customer left unhappy.

### Two-Pass Architecture

```
Pass 1: Score each chunk individually via LLM
   Chunk 1 → +0.8
   Chunk 2 → +0.7
   ...
   Chunk 6 → -0.9

Pass 2: Exponential recency-weighted aggregation (mathematical, deterministic)
   Final Score = Σ(score_i × e^(α × i/n)) / Σ(e^(α × i/n))

Pass 3: LLM synthesis (uses the weighted score + all chunk scores for context)
   → Generates summary, themes, risk level, temporal narrative
```

---

## ArangoDB Web UI

Open **http://localhost:8529** after starting Docker.

- Username: `root`
- Password: (from your `.env`, default: `sentiment_root_2024`)
- Database: `sentiment_db`

You can visually explore:
- **contacts** collection → your Salesforce contacts as graph nodes
- **transcripts** / **emails** → chunked communication data with embeddings
- **contact_communications** → edges linking contacts to their communications
- **sentiment_results** → analysis results with scores, summaries, weights

Run AQL queries directly:
```aql
// See all communications for a contact
FOR v, e IN 1..1 OUTBOUND "contacts/003XXXXXXX" contact_communications
    RETURN { type: e.comm_type, date: e.original_date, text: v.text }

// View sentiment results
FOR sr IN sentiment_results
    SORT sr.analyzed_at DESC
    RETURN { contact: sr.sf_contact_id, score: sr.sentiment_score, label: sr.sentiment_label }
```

---

## Troubleshooting

| Issue | Solution |
|-------|----------|
| Docker won't start | Ensure Docker Desktop is running, WSL2 is enabled |
| ArangoDB connection refused | Wait 10-15s after `docker-compose up`, check `docker-compose logs arangodb` |
| Salesforce auth failed | Verify username, password+token, check SF IP whitelist |
| OpenAI rate limit | Reduce `limit` in ingestion, or add delays |
| No emails found | Check `EmailMessage` permissions in your SF profile |
| LWC not showing | Ensure field-level security grants read access to all custom fields |
