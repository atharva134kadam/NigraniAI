#!/usr/bin/env bash
# Creates everything secret the production setup needs, on the server, once:
#   deploy/.env                 random passwords (Kafka, ClickHouse, metrics token, TLS key password)
#   deploy/secrets/ca.pem       our own certificate authority (the log service trusts only this)
#   deploy/secrets/ca.key       its private key (only needed to renew; keep it off shared disks)
#   deploy/secrets/kafka.pem    Kafka's TLS key (encrypted) + certificate, for the names "kafka" and "localhost"
# Never overwrites: an existing .env or certificate is kept. Nothing here goes into git (see .gitignore).
#   ./make-secrets.sh            create what is missing
#   ./make-secrets.sh --renew    new Kafka certificate from the same CA (e.g. every 2 years); restart Kafka after
set -euo pipefail
cd "$(dirname "$0")"
umask 077
mkdir -p secrets

rand() { openssl rand -hex 24; }

if [[ ! -f .env ]]; then
  cp .env.example .env
  sed -i.bak \
    -e "s/^NIGRANI_KAFKA_PASSWORD=.*/NIGRANI_KAFKA_PASSWORD=$(rand)/" \
    -e "s/^KAFKA_TLS_KEY_PASSWORD=.*/KAFKA_TLS_KEY_PASSWORD=$(rand)/" \
    -e "s/^NIGRANI_CLICKHOUSE_PASSWORD=.*/NIGRANI_CLICKHOUSE_PASSWORD=$(rand)/" \
    -e "s/^NIGRANI_METRICS_TOKEN=.*/NIGRANI_METRICS_TOKEN=$(rand)/" \
    -e "s/^NIGRANI_ADMIN_TOKEN=.*/NIGRANI_ADMIN_TOKEN=$(rand)/" .env
  rm -f .env.bak
  echo "wrote deploy/.env with new random passwords"
else
  echo "deploy/.env already exists; kept"
fi
# an .env made before the admin API existed: add its token once
if ! grep -q '^NIGRANI_ADMIN_TOKEN=.' .env; then
  sed -i.bak '/^NIGRANI_ADMIN_TOKEN=/d' .env && rm -f .env.bak
  echo "NIGRANI_ADMIN_TOKEN=$(rand)" >> .env
  echo "added NIGRANI_ADMIN_TOKEN to deploy/.env"
fi
KEY_PASSWORD=$(grep '^KAFKA_TLS_KEY_PASSWORD=' .env | cut -d= -f2-)
[[ -n "$KEY_PASSWORD" ]] || { echo "KAFKA_TLS_KEY_PASSWORD is empty in deploy/.env" >&2; exit 1; }

if [[ ! -f secrets/ca.pem ]]; then
  openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -subj "/CN=NigraniAI log service CA" \
    -keyout secrets/ca.key -out secrets/ca.pem 2>/dev/null
  echo "created our certificate authority (10 years)"
fi

if [[ ! -f secrets/kafka.pem || "${1-}" == "--renew" ]]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  openssl req -newkey rsa:3072 -nodes -subj "/CN=kafka" -keyout "$tmp/key.pem" -out "$tmp/req.csr" 2>/dev/null
  printf 'subjectAltName=DNS:kafka,DNS:localhost\nextendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n' > "$tmp/ext"
  openssl x509 -req -in "$tmp/req.csr" -CA secrets/ca.pem -CAkey secrets/ca.key -CAcreateserial \
    -days 825 -sha256 -extfile "$tmp/ext" -out "$tmp/cert.pem" 2>/dev/null
  # Kafka reads one PEM file: the private key (encrypted with KAFKA_TLS_KEY_PASSWORD), then the certificate chain.
  openssl pkcs8 -topk8 -v2 aes-256-cbc -in "$tmp/key.pem" -passout "pass:$KEY_PASSWORD" > "$tmp/kafka.pem"
  cat "$tmp/cert.pem" secrets/ca.pem >> "$tmp/kafka.pem"
  mv "$tmp/kafka.pem" secrets/kafka.pem
  echo "created Kafka's certificate (valid 825 days): $(openssl x509 -in "$tmp/cert.pem" -noout -enddate)"
fi
# The containers run as non-root users: they may read the certificates (the key inside kafka.pem is encrypted),
# never the CA key.
chmod 755 secrets
chmod 644 secrets/ca.pem secrets/kafka.pem
chmod 600 secrets/ca.key .env
echo "done. Next: docker compose -f docker-compose.prod.yml up -d --build"
