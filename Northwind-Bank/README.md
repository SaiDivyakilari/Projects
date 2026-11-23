# Northwind Bank — Internal Operations Assistant

A retrieval-augmented (RAG) assistant that answers bank staff questions from internal policy
documents — lending, savings, fees, card disputes, account opening and AML/KYC — with
citations, role-based access control and human approval for sensitive actions.

Two rules shape the design:

- **Role isolation.** Staff only ever see content at or below their role
  (`teller < ops_officer < compliance`). A teller must never see the compliance-only AML
  thresholds. This is enforced in the vector search itself, not by asking the model.
- **Supersession.** Circulars amend specific sections of a policy (NB-CIR-2026-04 replaces
  §3.2 and §5.1 of NB-POL-001). Answers must use the current rule.

---

## Status

| Area | State |
|---|---|
| Bedrock access (Titan V2 embeddings, Nova 2 Lite chat) | Working — `testing/Bedrock_model_testing.py` |
| Configuration (`app/config.py`) | Working — `Settings` + `get_settings()` |
| Database (RDS PostgreSQL 18) | Working — 6 tables created by `scripts/init_db.py` |
| Database helpers (`app/db.py`) | Working — pool, query helpers, `audit_event()` |
| S3 seeding, ingestion, Pinecone | Next |
| RAG, guardrails, LangGraph, memory | Planned |
| FastAPI app and UI | Planned |
| Tests, eval gate | Planned |
| Docker, CI/CD, AWS deployment | Planned |

Build order: [docs/IMPLEMENTATION_ORDER.md](docs/IMPLEMENTATION_ORDER.md).

---

## Quick start

Full instructions, including AWS, RDS and Pinecone setup: [docs/SETUP.md](docs/SETUP.md).

```powershell
# 1. Environment
py -3.13 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt

# 2. Configuration — then fill in the values
Copy-Item .env.example .env

# 3. Check Bedrock access
python testing\Bedrock_model_testing.py

# 4. Create the database tables on RDS
python scripts\init_db.py
```

After editing `.env`, open a new terminal: environment variables loaded into an existing
terminal override the file.

---

## Documentation

| Document | Contents |
|---|---|
| [SETUP.md](docs/SETUP.md) | Step-by-step setup of AWS, Bedrock, S3, Pinecone, RDS, LangSmith and `.env`, with troubleshooting |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, request flow, vector store, ingestion, data model, evaluation |
| [IMPLEMENTATION_ORDER.md](docs/IMPLEMENTATION_ORDER.md) | The order in which to build each file |
| [DEPLOYMENT.md](docs/DEPLOYMENT.md) | Docker, CI/CD with GitHub Actions, and production on AWS |

---

## Project structure

```
Northwind-Bank/
│
├── .github/workflows/
│   └── deploy.yml              CI: tests → eval gate → build → ECR → EC2
│
├── app/
│   ├── __init__.py
│   ├── main.py                 routes, app wiring
│   ├── config.py               Settings class + get_settings(), model IDs
│   ├── schemas.py              Pydantic request & response models
│   ├── db.py                   Postgres pool, query helpers, audit_event()
│   ├── aws.py                  boto3 clients, presigned URLs, Bedrock
│   ├── vector.py               Pinecone, role-filtered search
│   ├── rag.py                  retrieval, rerank, supersession
│   ├── memory.py               chat history
│   ├── guardrails.py           input & output guardrails
│   ├── graph.py                LangGraph workflow
│   ├── observability.py        LangSmith config
│   ├── templates/
│   │   └── index.html
│   └── static/
│       ├── css/styles.css
│       └── js/app.js
│
├── worker/
│   ├── __init__.py
│   ├── extract.py              pdfplumber, layout=True
│   ├── chunker.py              chunking + metadata
│   └── ingest.py               extract → chunk → embed → upsert
│
├── eval/
│   ├── __init__.py
│   ├── gold_set.jsonl          labelled questions
│   ├── scorers.py              recall, faithfulness, role-leak
│   └── run.py                  exits non-zero on regression
│
├── tests/                      pytest unit tests (no AWS calls)
│   ├── __init__.py
│   ├── test_guardrails.py
│   ├── test_chunker.py
│   └── test_rag.py
│
├── testing/                    manual smoke tests (make real, paid AWS calls)
│   ├── Bedrock_model_testing.py
│   └── config_test.py
│
├── corpus/                     7 bank PDFs
├── infra/
│   └── schema.sql              6 tables: documents, document_supersessions,
│                               chat_messages, approvals, feedback, audit_events
├── scripts/
│   ├── init_db.py              creates the tables on RDS (safe to re-run)
│   └── seed_s3.py              uploads corpus to S3, registers documents
├── docs/
│   ├── SETUP.md
│   ├── ARCHITECTURE.md
│   ├── DEPLOYMENT.md
│   └── IMPLEMENTATION_ORDER.md
│
├── .env                        gitignored
├── .env.example
├── .gitignore
├── .dockerignore
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── requirements-dev.txt
└── README.md
```

---

## Technology stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend | Python, FastAPI, Uvicorn | API and application server |
| Frontend | HTML, CSS, JavaScript | Browser-based user interface |
| Orchestration | LangGraph | Stateful RAG workflow with guardrail nodes |
| LLM | Amazon Bedrock — Nova 2 Lite (`us.` inference profile) | Response generation |
| Embeddings | Amazon Bedrock — Titan Text Embeddings V2 | Document and query vectors (1,024 dimensions) |
| Vector database | Pinecone | Semantic retrieval over document chunks |
| Object storage | Amazon S3 | Original documents, presigned upload |
| Relational database | Amazon RDS (PostgreSQL 18) | Registry, supersessions, conversations, approvals, feedback, audit |
| Secrets | AWS Secrets Manager | Pinecone, LangSmith and database credentials |
| Observability & evals | **LangSmith** | Request tracing and gold-set evaluation runs |
| Containerization | Docker | Portable application runtime |
| Image registry | Amazon ECR | Private image storage, tagged by commit |
| Compute | Amazon EC2 | Runs the deployed container |
| CI/CD | GitHub Actions | Build, test, eval gate, publish, deploy |
| CI authentication | GitHub OIDC → IAM role | Short-lived credentials, no stored access keys |
| Deployment | AWS Systems Manager | Pull-and-restart, no inbound SSH |
| Logs | Amazon CloudWatch | Container logs and instance metrics |
