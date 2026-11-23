# Northwind Bank — Deployment

How the assistant goes from a commit to running on AWS.

> **Status: planned.** `Dockerfile`, `docker-compose.yml`, `.dockerignore` and
> `.github/workflows/deploy.yml` are still empty. This document is the design they will
> implement; update it as each piece is built. Local setup is in [SETUP.md](SETUP.md).

---

## Overview

```
git push to main
   │
   ▼
GitHub Actions ─── assumes IAM role via OIDC (no stored AWS keys)
   │
   ├─ 1. unit tests         pytest tests/            (no AWS calls)
   ├─ 2. eval gate          python -m eval.run       (fails the run on any regression)
   ├─ 3. docker build       image tagged with the commit SHA
   ├─ 4. push               Amazon ECR
   └─ 5. deploy             AWS Systems Manager → EC2: pull image, restart container
                                        │
                                        ▼
                         EC2 (container) ──► RDS PostgreSQL (private subnet)
                              │             ──► Pinecone, Bedrock, S3
                              ├─ secrets from AWS Secrets Manager
                              └─ logs to Amazon CloudWatch
```

A deploy happens only if the tests **and** the eval gate pass. Role-leak rate must be exactly
zero.

---

## 1. Container

### `Dockerfile`

- Base image `python:3.13-slim`.
- Install `requirements.txt` with `python -m pip install --no-cache-dir`.
- Copy `app/`, `worker/`, `infra/` and `scripts/`. **Never copy `.env`** — it is listed in
  `.dockerignore`.
- Run as a non-root user.
- Start with `uvicorn app.main:app --host 0.0.0.0 --port 8000`.
- `HEALTHCHECK` against `/health/live`.

### `.dockerignore`

```
.env
.env.*
!.env.example
.venv/
__pycache__/
.git/
testing/
corpus/
docs/
```

`corpus/` is excluded because documents live in S3, not in the image.

### `docker-compose.yml` (local only)

Runs the image on `http://localhost:8000` with `env_file: .env`, so you can check the
container before CI does. Configuration is passed in at runtime, never baked into the image.

```powershell
docker compose up --build
```

---

## 2. AWS resources for production

Create these once, in `us-east-1`.

| Resource | Purpose |
|---|---|
| **ECR repository** `northwind-bank` | Stores images, tagged by commit SHA. Add a lifecycle rule to keep the last ~10. |
| **EC2 instance** (e.g. `t4g.small`, Amazon Linux 2023) | Runs the container. Docker and the SSM agent installed. |
| **EC2 instance profile** (IAM role) | Lets the instance pull from ECR, read its secrets, call Bedrock, use the S3 bucket, and write CloudWatch logs. |
| **Secrets Manager** secret `northwind/prod` | `DATABASE_URL`, `PINECONE_API_KEY`, `LANGSMITH_API_KEY`. |
| **CloudWatch log group** `/northwind/app` | Container logs (Docker `awslogs` driver). |
| **GitHub OIDC provider + deploy role** | Lets GitHub Actions act in AWS without stored keys. |

### Networking

- **RDS moves to a private subnet**: set *Publicly accessible* to **No**, and change its
  security group inbound rule from "My IP" to **the EC2 instance's security group** on 5432.
  Local development then needs a different route to the database (e.g. a dev instance).
- **EC2 security group**: inbound **443/80** from the internet (or a load balancer) only.
  **No port 22** — administration goes through SSM Session Manager.
- **S3 CORS**: add the production origin (e.g. `https://northwind.example.com`) to the
  bucket's `AllowedOrigins` (SETUP.md step 4).

### Secrets

The developer `.env` is **not** used in production. On start-up the container reads its
secrets from Secrets Manager (through the instance profile) and exposes them as environment
variables, which `Settings` picks up — environment variables take priority over `.env`.

---

## 3. CI authentication — GitHub OIDC

GitHub Actions gets short-lived AWS credentials by assuming an IAM role; no access keys are
stored in GitHub.

1. **IAM → Identity providers → Add provider → OpenID Connect**
   - Provider URL: `https://token.actions.githubusercontent.com`
   - Audience: `sts.amazonaws.com`
2. **Create the deploy role** with a trust policy that accepts only this repository's `main`
   branch:

```json
{
  "Effect": "Allow",
  "Principal": { "Federated": "arn:aws:iam::ACCOUNT_ID:oidc-provider/token.actions.githubusercontent.com" },
  "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {
    "StringEquals": { "token.actions.githubusercontent.com:aud": "sts.amazonaws.com" },
    "StringLike":   { "token.actions.githubusercontent.com:sub": "repo:OWNER/REPO:ref:refs/heads/main" }
  }
}
```

3. **Permissions on the deploy role**: push to the `northwind-bank` ECR repository, and
   `ssm:SendCommand` on the production EC2 instance only.

The deploy role and the developer IAM user are separate on purpose: a leaked laptop key can
neither push images nor touch production.

---

## 4. Pipeline — `.github/workflows/deploy.yml`

Triggered on push to `main`. Jobs run in order; any failure stops the deploy.

| Job | Does | Needs AWS? |
|---|---|---|
| `test` | `pytest tests/` | No |
| `eval` | `python -m eval.run` against the gold set; exits non-zero on regression | Yes (Bedrock, Pinecone) |
| `build-push` | `docker build`, tag `:<commit-sha>`, push to ECR | Yes (ECR) |
| `deploy` | SSM `send-command` to EC2: pull `:<commit-sha>`, stop the old container, start the new one, check `/health/ready` | Yes (SSM) |

Key settings in the workflow:

```yaml
permissions:
  id-token: write     # required for OIDC
  contents: read
```

Use `aws-actions/configure-aws-credentials` with `role-to-assume` set to the deploy role ARN.

---

## 5. Release checklist

- [ ] Tests and eval gate pass locally.
- [ ] `schema.sql` changes for existing tables use `ALTER TABLE ... IF NOT EXISTS`; run
      `scripts/init_db.py` against production before the new code depends on them.
- [ ] New secrets added to Secrets Manager, not only to `.env`.
- [ ] New browser origins added to S3 CORS.
- [ ] After deploy: `/health/live` and `/health/ready` return OK, and a test question shows a
      trace in LangSmith.

## 6. Rollback

Every image is tagged with its commit SHA. To roll back, re-run the SSM deploy command with
the previous SHA, or re-run the workflow for the last good commit. Database changes are
additive (new tables and columns only), so older code keeps working against the newer schema.
