#!/bin/sh
# Backup SQLite online (aman saat layanan jalan) ke ~/backups/kkb, simpan 14 terakhir.
# Cron contoh (tiap hari 03:00):  0 3 * * * /home/admin/tst7981_KisahKalenderBudaya/deploy/stb/backup.sh >> /home/admin/backups/kkb/backup.log 2>&1
set -eu
cd "$(dirname "$0")/../.."
DEST="${BACKUP_DIR:-$HOME/backups/kkb}"
mkdir -p "$DEST" && chmod 700 "$DEST"
TS=$(date +%Y%m%d-%H%M%S)
docker compose exec -T core python -c "import sqlite3;s=sqlite3.connect('/srv/data/kkb.db');b=sqlite3.connect('/srv/data/backup.db');s.backup(b)"
docker compose cp core:/srv/data/backup.db "$DEST/kkb-$TS.db" >/dev/null 2>&1
chmod 600 "$DEST/kkb-$TS.db"
ls -1t "$DEST"/kkb-*.db | tail -n +15 | xargs -r rm --
echo "$(date -Is) backup ok: kkb-$TS.db ($(du -h "$DEST/kkb-$TS.db" | cut -f1))"
