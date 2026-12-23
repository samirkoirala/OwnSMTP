# OwnSMTP

Self-hosted HTTP API for sending email through your own SMTP account.

## Docker Compose

Pull the image:

```bash
docker pull ghcr.io/samirkoirala/ownsmtp:1.1.2
```

Create `docker-compose.yml`:

```yaml
services:
  smtp-relay:
    image: ghcr.io/samirkoirala/ownsmtp:${SMTP_RELAY_VERSION:-1.1.2}
    restart: unless-stopped
    env_file:
      - .env
    ports:
      - "${PRIVATE_BIND_IP:-127.0.0.1}:8000:8000"
    read_only: true
    tmpfs:
      - /tmp:size=16m,mode=1777
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
```

Start the service:

```bash
cp .env.example .env
docker compose up -d
curl http://127.0.0.1:8000/readyz
```

## Environment

Create `.env`:

```env
PRIVATE_BIND_IP=127.0.0.1
SMTP_RELAY_VERSION=1.1.2
API_KEY=replace-with-output-of-openssl-rand-hex-32
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_AUTH=true
SMTP_USERNAME=no-reply@yourdomain.com
SMTP_PASSWORD=replace-with-app-password
SMTP_FROM_EMAIL=no-reply@yourdomain.com
SMTP_FROM_NAME=Your Company
ALLOWED_FROM_DOMAINS=yourdomain.com
SMTP_SECURITY=starttls
SMTP_TIMEOUT_SECONDS=15
LOG_LEVEL=INFO
DISABLE_DOCS=false
```

Generate `API_KEY` with:

```bash
openssl rand -hex 32
```

## Attachments

Add `attachments` (up to 20) to `POST /v1/emails`. Each one has either `content` or `url`:

```bash
curl http://127.0.0.1:8000/v1/emails \
  -H "X-API-Key: $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "recipient_email": ["person@example.com"],
    "subject": "Your invoice",
    "body": "<p>Attached.</p>",
    "attachments": [
      {"filename": "hello.txt", "content": "SGVsbG8="},
      {"url": "https://my-bucket.s3.us-east-1.amazonaws.com/invoice.pdf?X-Amz-Signature=..."}
    ]
  }'
```

- `content`: base64-encoded file. `filename` is required. Limit: 10 MB total, measured after decoding.
- `url`: public or presigned Amazon S3 HTTPS URL. The relay downloads the file and attaches it.
  `filename` defaults to the object name. Limit: 25 MB total.

Your SMTP provider may enforce a lower message size, and base64 encoding adds about 37%.

## Kubernetes

Edit the values in [`deploy/kubernetes.yaml`](deploy/kubernetes.yaml), then deploy:

```bash
kubectl apply -f deploy/kubernetes.yaml
kubectl rollout status deployment/smtp-relay
kubectl port-forward service/smtp-relay 8000:8000
curl http://127.0.0.1:8000/readyz
```
