#!/bin/bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PMI_PORT:-8890}"
LABEL="it.pmicontrol.platform"
PLIST_DIR="$HOME/Library/LaunchAgents"
PLIST_PATH="$PLIST_DIR/${LABEL}.plist"
DESKTOP_LINK="$HOME/Desktop/PMI Control Platform.webloc"
DATA_DIR="$APP_DIR/data"

echo "=== Installazione PMI Control Platform (sempre attiva su macOS) ==="

if ! command -v python3 >/dev/null 2>&1; then
  echo "ERRORE: python3 non trovato. Installa Python 3 da https://www.python.org/downloads/ e riprova."
  exit 1
fi

mkdir -p "$DATA_DIR" "$PLIST_DIR"

if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
  echo "1/4 Creazione ambiente Python isolato (.venv)..."
  python3 -m venv "$APP_DIR/.venv"
fi

echo "2/4 Installazione dipendenze open-source..."
"$APP_DIR/.venv/bin/python" -m pip install --upgrade pip >/dev/null
"$APP_DIR/.venv/bin/python" -m pip install -r "$APP_DIR/requirements.txt"

echo "3/4 Configurazione avvio automatico in background (LaunchAgent)..."
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${APP_DIR}/.venv/bin/uvicorn</string>
    <string>backend.main:app</string>
    <string>--host</string>
    <string>127.0.0.1</string>
    <string>--port</string>
    <string>${PORT}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${APP_DIR}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${DATA_DIR}/service.log</string>
  <key>StandardErrorPath</key>
  <string>${DATA_DIR}/service_err.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || launchctl unload "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH" >/dev/null 2>&1 || launchctl load -w "$PLIST_PATH"

cat > "$DESKTOP_LINK" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>URL</key>
  <string>http://127.0.0.1:${PORT}/</string>
</dict>
</plist>
EOF

echo "4/4 Attesa avvio servizio su http://127.0.0.1:${PORT}/ ..."
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
    echo "PRONTO! PMI Control Platform è attiva e si riavvierà automaticamente ad ogni accensione del Mac."
    echo "Icona creata sul Desktop: PMI Control Platform.webloc"
    open "http://127.0.0.1:${PORT}/" >/dev/null 2>&1 || true
    exit 0
  fi
  sleep 0.5
done

echo "Avviso: il servizio sta ancora partendo. Controlla il log in $DATA_DIR/service_err.log"
open "http://127.0.0.1:${PORT}/" >/dev/null 2>&1 || true
