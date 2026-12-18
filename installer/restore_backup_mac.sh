#!/usr/bin/env bash
set -euo pipefail

BASE_DIR="$HOME/Library/Application Support/StabiliserLab"
DATA_DIR="$BASE_DIR/data"
BACKUP_DIR="$BASE_DIR/backups"
DB_FILE="$DATA_DIR/recipes.db"

echo "============================================"
echo "  StabiliserLab - Restore Database Backup"
echo "============================================"
echo

if [ ! -d "$BACKUP_DIR" ]; then
  echo "No backup folder found at: $BACKUP_DIR"
  exit 1
fi

BACKUPS=()
while IFS= read -r line; do
  BACKUPS+=("$line")
done < <(ls -1t "$BACKUP_DIR"/recipes_*.db 2>/dev/null || true)

if [ ${#BACKUPS[@]} -eq 0 ]; then
  echo "No backups found in: $BACKUP_DIR"
  exit 1
fi

echo "Available backups (newest first):"
for i in "${!BACKUPS[@]}"; do
  printf "  %d. %s\n" "$((i + 1))" "$(basename "${BACKUPS[$i]}")"
done
echo

read -r -p "Enter backup number to restore (or press Enter to cancel): " CHOICE
if [ -z "$CHOICE" ]; then
  exit 0
fi

if ! [[ "$CHOICE" =~ ^[0-9]+$ ]] || [ "$CHOICE" -lt 1 ] || [ "$CHOICE" -gt ${#BACKUPS[@]} ]; then
  echo "Invalid selection."
  exit 1
fi

SELECTED="${BACKUPS[$((CHOICE - 1))]}"
echo
read -r -p "Make sure StabiliserLab is closed, then press Enter to restore..."
mkdir -p "$DATA_DIR"
cp "$SELECTED" "$DB_FILE"
echo "Restored $(basename "$SELECTED") to $DB_FILE"
