# Deploying DevLens

DevLens runs as a handful of containers on one machine: the web server (Caddy, with automatic
HTTPS), the API, the background worker, PostgreSQL with pgvector, Redis, Ollama (the local
model), and optionally Grafana for monitoring. Nothing calls a paid API.

```
internet ──► web (Caddy :80/:443) ──► api ──► postgres, redis, ollama
                                      worker ─┘        (internal only)
             lgtm (Grafana :3000, localhost only) ◄── traces, metrics, logs (OTLP)
```

## Where to run it for free

The local model needs memory: about 3 GB for `qwen2.5:3b`, plus ~3 GB for the rest. Most free
tiers have 1 GB, which is not enough. Options that work:

| Option | Resources | Notes |
|---|---|---|
| **Oracle Cloud Always Free, Ampere A1** (recommended) | 4 ARM cores, 24 GB RAM, 200 GB disk | Runs everything, including the model. Free indefinitely. New accounts sometimes get "out of capacity" for A1: retry later or pick another home region at sign-up. |
| A free VM for the app + Ollama on your own computer | any small VM | Run `--profile app` only on the VM and connect to Ollama over a private network such as Tailscale (free); set `OLLAMA_BASE_URL`. Answers are only as available as your computer. |
| Your own machine / a spare server | 8 GB+ RAM | The same steps; use a free DuckDNS name for HTTPS. |

Speed: on 4 ARM cores, expect roughly what the README measures for a laptop CPU (a debug run
in 2–4 minutes on `qwen2.5:3b`). A GPU makes it 10–30× faster.

## Steps (Oracle Cloud, Ubuntu 24.04 on Ampere A1)

1. **Create the VM**: Compute → Instances → Create. Image: Canonical Ubuntu 24.04 (aarch64).
   Shape: Ampere, VM.Standard.A1.Flex, 4 OCPUs, 24 GB. Add your SSH key. Boot volume: 100 GB+.
2. **Open ports 80 and 443**: in the VCN's security list, add ingress rules for TCP 80 and 443
   (and UDP 443 for HTTP/3) from 0.0.0.0/0. Oracle's Ubuntu image also blocks them in iptables:
   ```bash
   sudo iptables -I INPUT 6 -p tcp -m multiport --dports 80,443 -j ACCEPT
   sudo iptables -I INPUT 6 -p udp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   ```
   Don't open 3000, 5432, 6379 or 11434: they're bound to localhost or internal on purpose.
3. **A domain name** for HTTPS (needed for secure cookies and the microphone): any domain, or a
   free one at duckdns.org pointed at the VM's public IP.
4. **Install Docker**:
   ```bash
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER && newgrp docker
   ```
5. **Get DevLens and configure it**:
   ```bash
   sudo mkdir -p /opt/devlens && sudo chown $USER /opt/devlens
   git clone <your repository URL> /opt/devlens && cd /opt/devlens
   cp deploy/.env.production.example deploy/.env.production
   nano deploy/.env.production   # SITE_ADDRESS, FRONTEND_URL and every CHANGE-ME
   ```
   Generate each secret with `openssl rand -base64 48 | tr -d '\n/+=' | cut -c1-48`.
6. **Start it** (the first build takes 10–20 minutes; the model download a few more):
   ```bash
   docker compose --env-file deploy/.env.production --profile app --profile ollama --profile monitoring up -d --build
   docker compose --env-file deploy/.env.production logs -f ollama-pull   # waits for the models
   ```
7. **Check it**: open `https://your-domain`, register, create a project. Then
   `curl https://your-domain/ready` should say `"status": "ok"`.
8. **Close registration** once your team has accounts: set `ALLOW_REGISTRATION=false` in
   `deploy/.env.production`, then invite people from each project (re-run the `up -d` command).
9. **Backups**: `crontab -e` and add
   `15 3 * * * cd /opt/devlens && ./deploy/backup.sh >> /var/log/devlens-backup.log 2>&1`.
   Copy `backups/` off the machine now and then (it holds sanitized text only, but all of it).

For convenience, put the long command in an alias:
`alias dl='docker compose --env-file deploy/.env.production --profile app --profile ollama --profile monitoring'`,
then `dl up -d --build`, `dl logs -f api`, `dl ps`.

## Updating

```bash
cd /opt/devlens && git pull
dl up -d --build      # migrations run by themselves when the API starts
```

## Monitoring

With `--profile monitoring`, the `lgtm` container runs Grafana with an OpenTelemetry collector,
Prometheus, Tempo and Loki. The API and worker send it traces, metrics and logs over OTLP
(`OTEL_EXPORTER_OTLP_ENDPOINT=http://lgtm:4318`). Grafana is bound to the server's localhost;
reach it through an SSH tunnel:

```bash
ssh -L 3000:localhost:3000 ubuntu@your-server    # then open http://localhost:3000 (admin / GRAFANA_ADMIN_PASSWORD)
```

- **Dashboards → DevLens → DevLens overview**: requests by status, request latency, model call
  latency and volume by feature, tokens, and recent warnings and errors.
- **Explore → Tempo**: one trace per request, with a span per LangGraph step (retrieve, analyze,
  verify quotes, verify claims), each SQL statement, and each call to Ollama.
- **Explore → Loki**: JSON logs; every line has the `request_id` that the response's
  `X-Request-ID` header shows, and the `trace_id` when there's a trace.

What's recorded is metadata only: paths, status codes, timings, SQL statements without their
parameters, model names and token counts. Never questions, answers, documents or tokens.

Without the monitoring profile, logs are still JSON on stdout (`dl logs api`), and the app's own
**Insights** page shows usage, cost and answer quality.

**Uptime alerts** (free): point UptimeRobot or Better Stack at `https://your-domain/health`
(liveness) or `/ready` (database and Redis too).

## Resource use

| Container | Memory limit (default) | Typical |
|---|---|---|
| ollama | 10 GB | ~3 GB with `qwen2.5:3b` + embeddings loaded |
| api | 4 GB | ~1.5 GB (spaCy model, Whisper and OCR load on first use) |
| worker | 4 GB | ~1 GB |
| lgtm | 2 GB | ~1 GB |
| postgres, redis, web | none | a few hundred MB together |

On a machine with less memory: use `STT_MODEL=base`, leave out `--profile monitoring`, and
lower the limits in `deploy/.env.production`.

## Security checklist

- [ ] Every `CHANGE-ME` replaced; `deploy/.env.production` never committed (it's git-ignored).
- [ ] `SITE_ADDRESS` is a domain and `COOKIE_SECURE=true`.
- [ ] Only 80 and 443 open in the firewall.
- [ ] `ALLOW_REGISTRATION=false` after the first accounts exist.
- [ ] Backups scheduled and copied elsewhere.
- [ ] `OLLAMA_MODEL` is a local model, not an Ollama `-cloud` one (those send redacted text out).
