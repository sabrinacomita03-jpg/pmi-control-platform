#!/bin/bash
set -euo pipefail

LABEL="it.pmicontrol.platform"
PLIST_PATH="$HOME/Library/LaunchAgents/${LABEL}.plist"

echo "Disattivazione servizio automatico PMI Control Platform..."
launchctl bootout "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || launchctl unload "$PLIST_PATH" >/dev/null 2>&1 || true
rm -f "$PLIST_PATH"
echo "Servizio automatico rimosso. I tuoi dati locali NON sono stati cancellati."
