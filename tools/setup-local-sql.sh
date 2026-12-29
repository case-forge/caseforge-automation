#!/usr/bin/env bash

set -euo pipefail

BACPAC="${1:-}"
CONTAINER="caseforge-local-sql"
PORT=14330
DB_NAME="caseforge-clientdb"
SA_PASSWORD_FILE="${LOCAL_SQL_SA_PASSWORD_FILE:-$HOME/.config/caseforge-local-sql/sa-password}"
SQLPACKAGE_DIR="$HOME/.local/sqlpackage"
IMAGE="mcr.microsoft.com/mssql/server:2022-latest"

info()  { echo "  [info]  $*"; }
ok()    { echo "  [ ok ]  $*"; }
err()   { echo "  [ERR]   $*" >&2; }

if [[ -z "$BACPAC" ]]; then
    err "Usage: $0 /path/to/file.bacpac"
    err "       Run tmp/fetch-bacpac.py first to download it from SharePoint."
    exit 1
fi

if [[ ! -f "$BACPAC" ]]; then
    err "bacpac not found: $BACPAC"
    exit 1
fi

if ! command -v docker &>/dev/null; then
    err "docker not found. Install Docker and retry."
    exit 1
fi

if ! command -v unzip &>/dev/null; then
    err "unzip not found. Run: sudo apt-get install -y unzip"
    exit 1
fi

if [[ -n "${LOCAL_SQL_SA_PASSWORD:-}" ]]; then
    SA_PASSWORD="$LOCAL_SQL_SA_PASSWORD"
    info "Using SA password from LOCAL_SQL_SA_PASSWORD"
elif [[ -s "$SA_PASSWORD_FILE" ]]; then
    SA_PASSWORD="$(<"$SA_PASSWORD_FILE")"
    info "Using saved SA password from $SA_PASSWORD_FILE"
else
    SA_PASSWORD="$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')Aa1!"
    mkdir -p "$(dirname "$SA_PASSWORD_FILE")"
    ( umask 077; printf '%s\n' "$SA_PASSWORD" > "$SA_PASSWORD_FILE" )
    chmod 600 "$SA_PASSWORD_FILE"
    ok "Generated a random SA password, saved to $SA_PASSWORD_FILE (mode 600)"
fi

info "Pulling SQL Server image (skipped if already cached)..."
docker pull "$IMAGE"

info "Stopping and removing any previous caseforge-local-sql container..."
docker rm -f "$CONTAINER" 2>/dev/null || true

info "Starting SQL Server on port $PORT with RAM-backed data/log (tmpfs)..."
docker run -d \
    --name "$CONTAINER" \
    -e "ACCEPT_EULA=Y" \
    -e "SA_PASSWORD=$SA_PASSWORD" \
    -e "MSSQL_PID=Developer" \
    --tmpfs /var/opt/mssql/data:rw,size=2g \
    --tmpfs /var/opt/mssql/log:rw,size=512m \
    --tmpfs /var/opt/mssql/secrets:rw,size=64m \
    -p "${PORT}:1433" \
    "$IMAGE"

info "Waiting for SQL Server to accept connections (up to 60 s)..."
for i in $(seq 1 30); do
    if docker exec "$CONTAINER" \
        /opt/mssql-tools18/bin/sqlcmd \
        -S localhost -U sa -P "$SA_PASSWORD" -C \
        -Q "SELECT 1" &>/dev/null 2>&1; then
        ok "SQL Server ready after $((i * 2)) s."
        break
    fi
    if [[ $i -eq 30 ]]; then
        err "SQL Server did not start in time. Check: docker logs $CONTAINER"
        exit 1
    fi
    sleep 2
done

if [[ ! -x "$SQLPACKAGE_DIR/sqlpackage" ]]; then
    info "Installing sqlpackage to $SQLPACKAGE_DIR ..."
    mkdir -p "$SQLPACKAGE_DIR"
    TMP_ZIP=$(mktemp --suffix=.zip)
    curl -fsSL -L -o "$TMP_ZIP" \
        "https://aka.ms/sqlpackage-linux"
    unzip -q -o "$TMP_ZIP" -d "$SQLPACKAGE_DIR"
    chmod +x "$SQLPACKAGE_DIR/sqlpackage"
    rm "$TMP_ZIP"
    ok "sqlpackage installed."
else
    ok "sqlpackage already present at $SQLPACKAGE_DIR."
fi

info "Importing $(basename "$BACPAC") into database '$DB_NAME' ..."
info "(This typically takes 1–5 minutes for a ~400-client database.)"
"$SQLPACKAGE_DIR/sqlpackage" \
    /Action:Import \
    /TargetServerName:"localhost,${PORT}" \
    /TargetDatabaseName:"$DB_NAME" \
    /TargetUser:sa \
    /TargetPassword:"$SA_PASSWORD" \
    /TargetTrustServerCertificate:true \
    /SourceFile:"$BACPAC"
ok "Import complete."

info "Validating import (row counts for key tables)..."
docker exec "$CONTAINER" \
    /opt/mssql-tools18/bin/sqlcmd \
    -S localhost -U sa -P "$SA_PASSWORD" -C \
    -d "$DB_NAME" \
    -Q "
SELECT 'matters'       AS tbl, COUNT(*) AS rows FROM dbo.matters       UNION ALL
SELECT 'people'        AS tbl, COUNT(*) AS rows FROM dbo.people        UNION ALL
SELECT 'person_aliases',       COUNT(*) FROM dbo.person_aliases        UNION ALL
SELECT 'matter_parties',       COUNT(*) FROM dbo.matter_parties;
"

CS="Driver={ODBC Driver 18 for SQL Server};Server=localhost,${PORT};Database=${DB_NAME};Uid=sa;Pwd=${SA_PASSWORD};Encrypt=no;TrustServerCertificate=yes;Connection Timeout=20;"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Local SQL ready.  All data is in RAM — lost when the container stops."
echo ""
echo "  To activate for this session:"
echo "    export LOCAL_SQL_CONNECTION_STRING='${CS}'"
echo ""
echo "  To persist across sessions (add to .secrets/caseforge-env):"
echo "    echo \"LOCAL_SQL_CONNECTION_STRING='${CS}'\" >> .secrets/caseforge-env"
echo ""
echo "  Container management:"
echo "    docker stop $CONTAINER          # pause (data survives while stopped)"
echo "    docker start $CONTAINER         # resume"
echo "    docker rm -f $CONTAINER         # destroy (all data gone)"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
