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
  --add-data "stabiliser_training_data.csv:." \
  --add-data "materials.csv:." \
  --hidden-import "stabiliser_engine" \
  --hidden-import "sklearn.ensemble" \
  --hidden-import "sklearn.gaussian_process" \
  --hidden-import "sklearn.neighbors" \
  --hidden-import "sklearn.linear_model" \
  --hidden-import "sklearn.dummy" \
  --hidden-import "sklearn.pipeline" \
  --hidden-import "sklearn.preprocessing" \
  desktop.py

if command -v hdiutil >/dev/null 2>&1; then
  rm -f "$ROOT/dist/StabiliserLab-1.0.0.dmg"
  hdiutil create -volname "StabiliserLab" -srcfolder "$ROOT/dist/StabiliserLab.app" -ov -format UDZO "$ROOT/dist/StabiliserLab-1.0.0.dmg"
  echo "Created $ROOT/dist/StabiliserLab-1.0.0.dmg"
else
  echo "Created $ROOT/dist/StabiliserLab.app"
fi
