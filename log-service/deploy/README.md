# Running the log service in production

This folder runs Kafka, ClickHouse and the log service together on one server. It differs from the laptop
setup (`../docker-compose.yml`) in four ways:

| | Laptop | Production (this folder) |
|---|---|---|
| Kafka | no encryption, no sign-in, port 9092 on the computer | TLS plus a password (SASL_SSL), reachable only inside Docker |
| ClickHouse | password `nigrani-local` | a random password from `.env` |
| `/metrics` | open on localhost | needs `NIGRANI_METRICS_TOKEN` from outside the container |
| Admin API (adds clients) | on if `NIGRANI_ADMIN_TOKEN` is set | `NIGRANI_ADMIN_TOKEN` from `.env`; port 8096 on this server's loopback only, for the dashboard |
| Archive | files on this computer | files on this computer **plus a copy in S3** (optional) |

With `NIGRANI_PRODUCTION=1` (set in `docker-compose.prod.yml`), the log service refuses to start if any laptop
setting is still in use. It lists each one it finds.

## 1. The server

- **Memory:** at least **4 GB**. Each container has a cap: Kafka 1 GB, ClickHouse 1.5 GB, log service 768 MB. In
  the local test with 2,000 lines a second, they used about 1.1 GB together. The rest is left for the
  dashboard and the system. A 1 or 2 GB server is not enough.
- **CPU:** 2 vCPU. **Disk:** 40 GB or more on SSD. Kafka keeps at most about 1 GB, ClickHouse keeps 90 days of
  logs, and the archive grows by about 1–2 % of the raw log size.
- **Software:** Docker Engine with the compose plugin, `openssl`, and `git`.
- **Firewall:** open only 22 (SSH, from your own IP if you can), 80 and 443. Nothing in this folder listens on
  the network: the log service and ClickHouse bind to 127.0.0.1, and Kafka has no host port.

## 2. First start

```bash
git clone <this repo> nigrani && cd nigrani/log-service

# 1. the client folder: the admin API writes clients.json and mappings/ here, as the container's user (uid 10001)
mkdir -p config/mappings && sudo chown -R 10001 config
#    clients come from the dashboard's setup wizard (admin API); by hand instead, see ../README.md section 3

# 2. passwords and certificates (once; never overwrites)
cd deploy && ./make-secrets.sh

# 3. start (builds the log service image the first time)
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps                 # all three "healthy" / "running"
curl -s localhost:8095/health                                # {"ok":true,"kafka":"up",...}
```

`make-secrets.sh` writes `deploy/.env` (Kafka, ClickHouse and metrics passwords) and `deploy/secrets/`. That folder
holds our own certificate authority and Kafka's certificate, which is valid for 825 days. Both are in
`.gitignore`. Keep a copy of `.env` in a password manager. The certificates can always be made again.

## 3. HTTPS in front

Clients send logs to `https://<your domain>/ingest`. The web server that already serves the dashboard forwards
that path to the log service. For Caddy:

```
logs.example.com {
    reverse_proxy /ingest* 127.0.0.1:8095
    reverse_proxy /health  127.0.0.1:8095
}
```

Do not forward `/metrics`. Read it on the server, or send the token:
`curl -H "Authorization: Bearer $NIGRANI_METRICS_TOKEN" localhost:8095/metrics`.

## 4. The dashboard reads from ClickHouse

In the dashboard's `.env` on the same server:

```
LOG_STORE=clickhouse
CLICKHOUSE_URL=http://127.0.0.1:8123
CLICKHOUSE_USER=nigrani
CLICKHOUSE_PASSWORD=<NIGRANI_CLICKHOUSE_PASSWORD from deploy/.env>
```

## 5. Archive copy in S3 (recommended)

The archive moves logs older than 90 days out of ClickHouse into daily `.ndjson.gz` files and keeps them for 400
days. Without S3, those files exist only on this server's disk. With S3, every finished file and its manifest
are also uploaded:

- Each upload sends the file's MD5, so S3 refuses a file that arrives damaged.
- Each file is stored encrypted (SSE-S3) as STANDARD_IA, which is cheaper for files that are rarely read.
- The manifest records the copy: `"s3": "copied"`, plus the key and the time.
- If an upload fails (network, permissions), the archive still runs, and the copy is retried on the next daily
  run. `nigrani_archive_s3_pending_files` in `/metrics` shows how many files are waiting.
- When a file passes 400 days, its S3 copy is deleted first and then the local file. If the S3 delete fails,
  the local file is kept and both are retried the next day.

**One-time AWS setup** (in the AWS console or CLI; this costs a little money: S3 Standard-IA in ap-south-1 is
about $0.014 per GB per month):

1. Create a bucket in `ap-south-1` (Mumbai), which keeps the logs in India. Keep "Block all public access" on,
   and keep default encryption (SSE-S3) on.
2. Add a lifecycle rule as a backstop: expire objects under `nigrani-archive/` after **400 days**. Do not set it
   below 365, because the DPDP Rules require logs to be kept for one year.
3. Create an IAM user for this server alone, with only this policy (replace the bucket name):

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [{
       "Effect": "Allow",
       "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
       "Resource": "arn:aws:s3:::YOUR-BUCKET/nigrani-archive/*"
     }]
   }
   ```

4. Create an access key for that user. Put it and the bucket name in `deploy/.env`
   (`NIGRANI_ARCHIVE_S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`), then run
   `docker compose -f docker-compose.prod.yml up -d`.
5. Check: `docker compose -f docker-compose.prod.yml exec log-service java -jar log-service.jar archive`
   prints `copied N files to S3` when there is something to copy. The startup log also shows
   `archive: files are also copied to s3://…`.

The bucket must never be public. The access key is only in `deploy/.env` on the server, never in git.

## 6. Day to day

| What | Command (in `deploy/`) |
|---|---|
| Status | `docker compose -f docker-compose.prod.yml ps` |
| Logs | `docker compose -f docker-compose.prod.yml logs -f log-service` |
| Update after `git pull` | `docker compose -f docker-compose.prod.yml up -d --build` |
| Add a client | the dashboard's setup wizard does it (admin API). By hand: edit `../config/clients.json`; it applies within 5 seconds, no restart |
| Archive now | `docker compose -f docker-compose.prod.yml exec log-service java -jar log-service.jar archive` |
| Renew Kafka's certificate (every ~2 years) | `./make-secrets.sh --renew && docker compose -f docker-compose.prod.yml restart kafka` |
| Stop | `docker compose -f docker-compose.prod.yml down` (keeps data; **never** add `-v` in production) |

**Change a password:** edit it in `.env`, then run `docker compose -f docker-compose.prod.yml up -d`.

- **Kafka password:** works as soon as Kafka and the log service restart.
- **ClickHouse password:** ClickHouse sets it only when its data folder is first created. To change it later,
  run `ALTER USER nigrani IDENTIFIED BY '…'` in ClickHouse, update `.env`, then restart the log service and the
  dashboard.

## 7. What was tested (locally, December 2026)

- **Normal start:** started from this folder exactly as it is. Kafka requires TLS and the password. The log
  service connected with SASL_SSL and our CA.
- **Load:** a 3-minute load test at 2,000 lines a second through the encrypted Kafka. 360,000 lines were
  accepted and stored, 0 were lost. POST /ingest took 9.7 ms at the median, 56 ms at p95 and 129 ms at p99.
- **Refused as expected:** each of these was rejected:
  - a wrong Kafka password ("Authentication failed");
  - a client that doesn't trust our CA (SSL handshake failure);
  - a plain connection without TLS;
  - the laptop ClickHouse password;
  - `/metrics` without the token (401).
- **Production check:** with laptop settings, the service refused to start and listed all three problems.
- **S3 copy:** tested against an S3-compatible stand-in (RustFS) from inside the production container.
  - 50 back-dated rows were archived and the file was copied.
  - A copy that S3 refused was retried and copied on the next run.
  - The copy in S3 unpacked to the same 50 lines.
  - Pruning removed the S3 copy before the local file.

Not tested yet: a real AWS bucket, and a real 4 GB server. Both need an AWS account change (see the plan).
