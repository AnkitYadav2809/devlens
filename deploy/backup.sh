#!/usr/bin/env bash
# Daily database backup, keeping the last 7. Run from the repository root, e.g. from cron:
#   15 3 * * *  cd /opt/devlens && ./deploy/backup.sh >> /var/log/devlens-backup.log 2>&1
# Restore:  gunzip -c backups/devlens-YYYYmmdd-HHMM.sql.gz | docker compose exec -T postgres psql -U devlens devlens
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
file="backups/devlens-$(date +%Y%m%d-%H%M).sql.gz"
docker compose exec -T postgres pg_dump -U devlens --no-owner devlens | gzip > "$file.partial"
mv "$file.partial" "$file"
ls -1t backups/devlens-*.sql.gz | tail -n +8 | xargs -r -- rm --
echo "$(date -Is) backed up to $file ($(du -h "$file" | cut -f1))"
