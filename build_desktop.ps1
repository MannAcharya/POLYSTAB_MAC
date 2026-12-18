$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

Set-Location (Join-Path $root "frontend")
npm run build

Set-Location $root
python -m PyInstaller --noconfirm --onedir --windowed --name StabiliserLab `
  --add-data "frontend/dist;dist" `
  --add-data "pipeline/data;pipeline/data" `
  --add-data "pipeline/notebooks;pipeline/notebooks" `
  --hidden-import "04_recipe_engine" `
  --hidden-import "mass_balance_synthesis" `
  --hidden-import "sklearn.ensemble" `
  --hidden-import "sklearn.gaussian_process" `
  --hidden-import "sklearn.pipeline" `
  --hidden-import "sklearn.preprocessing" `
  --hidden-import "openpyxl" `
  desktop.py
