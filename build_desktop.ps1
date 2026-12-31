$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

Set-Location (Join-Path $root "frontend")
npm run build

Set-Location $root
python -m PyInstaller --noconfirm --onedir --windowed --name StabiliserLab `
  --add-data "frontend/dist;dist" `
  --add-data "stabiliser_training_data.csv;." `
  --add-data "materials.csv;." `
  --hidden-import "stabiliser_engine" `
  --hidden-import "sklearn.ensemble" `
  --hidden-import "sklearn.gaussian_process" `
  --hidden-import "sklearn.neighbors" `
  --hidden-import "sklearn.linear_model" `
  --hidden-import "sklearn.dummy" `
  --hidden-import "sklearn.pipeline" `
  --hidden-import "sklearn.preprocessing" `
  desktop.py
