#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cd "$ROOT/frontend"
if [ ! -d node_modules ]; then
  npm install
fi
npm run build

cd "$ROOT"
python3 -m PyInstaller --noconfirm --onedir --windowed --name StabiliserLab \
  --osx-bundle-identifier "com.stabiliserlab.app" \
  --add-data "frontend/dist:dist" \
  --add-data "pipeline/data:pipeline/data" \
  --add-data "pipeline/notebooks:pipeline/notebooks" \
  --hidden-import "04_recipe_engine" \
  --hidden-import "mass_balance_synthesis" \
  --hidden-import "sklearn.ensemble" \
  --hidden-import "sklearn.gaussian_process" \
  --hidden-import "sklearn.pipeline" \
  --hidden-import "sklearn.preprocessing" \
  --hidden-import "openpyxl" \
  desktop.py

if command -v hdiutil >/dev/null 2>&1; then
  rm -f "$ROOT/dist/StabiliserLab-1.0.0.dmg"
  hdiutil create -volname "StabiliserLab" -srcfolder "$ROOT/dist/StabiliserLab.app" -ov -format UDZO "$ROOT/dist/StabiliserLab-1.0.0.dmg"
  echo "Created $ROOT/dist/StabiliserLab-1.0.0.dmg"
else
  echo "Created $ROOT/dist/StabiliserLab.app"
fi
