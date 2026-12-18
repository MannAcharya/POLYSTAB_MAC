# StabiliserLab

Offline Windows desktop application for finding, evaluating, and designing PVC stabiliser formulations (**Lead** and **Ca-Zn**) for a target Congo Red Time (CRT), using lab-measured recipes and mass-balance ML predictions.

---

## Architecture

- **Frontend (`frontend/`):** React 18, TypeScript, Vite 6, Tailwind CSS v4, TanStack Table v8, TanStack Query, Zustand, React Hook Form + Zod, Recharts, and Papa Parse (self-hosted `@fontsource-variable/inter`, no CDN).
- **Backend & Desktop Shell (`desktop.py`):** FastAPI + Uvicorn bound to `127.0.0.1` on an ephemeral port, serving `frontend/dist/` and `/api/*` inside a native Windows Edge WebView2 window (`pywebview`).
- **ML Recipe Engine (`pipeline/`):** `RecipeEngine` in [04_recipe_engine.py](file:///d:/PHD/POLYSTAB/pipeline/notebooks/04_recipe_engine.py) combining measured recipe lookup (`real_*.csv`) and forward CRT prediction (`ExtraTrees` + `GaussianProcess` + `GradientBoosting`) over mass-balance synthetic candidates (`synthetic_*.csv`).
- **Database, Backups & Logs (`%LOCALAPPDATA%\StabiliserLab\`):**
  - `data\recipes.db`: SQLite database for users (PBKDF2-HMAC-SHA256 hashed passwords), ingredient prices, generated/measured recipes, lab results, model metadata, and audit log.
  - `backups\`: Automatic daily SQLite backup on startup (retains last 7 backups) + manual backup from Admin Overview.
  - `logs\stabiliserlab.log`: Rotating file log (5 MB × 5 files).
  - `config.json`: Editable paths and backup retention settings.
- **Packaging:** PyInstaller ([StabiliserLab.spec](file:///d:/PHD/POLYSTAB/StabiliserLab.spec)) + Inno Setup ([StabiliserLab.iss](file:///d:/PHD/POLYSTAB/installer/StabiliserLab.iss)).

---

## Client Installation & Uninstall

### Install on a Client Windows PC
1. Run `StabiliserLab-Setup-1.0.0.exe` (or copy the entire `dist\StabiliserLab\` folder).
2. Follow the setup wizard (no admin rights, Python, Node.js, or internet connection required).
3. Launch **StabiliserLab** from the Desktop or Start Menu shortcut.
4. Sign in with a default account (`admin` / `admin123`, `labtech` / `labtech123`, or `accounts` / `accounts123`) and change default passwords in **Admin → Users**.

### Upgrading
Run the new installer over the existing installation. Client data in `%LOCALAPPDATA%\StabiliserLab\` is outside the program folder and is preserved across upgrades.

### Restoring a Backup
1. Close **StabiliserLab**.
2. Run **Restore Database Backup** from the Start Menu (or `restore_backup.bat`).
3. Choose the backup number to restore.

### Uninstall
Open **Windows Settings → Apps → Installed apps → StabiliserLab → Uninstall** (or use the Start Menu uninstall shortcut). Client data in `%LOCALAPPDATA%\StabiliserLab\` is kept unless you delete it manually.

---

## Troubleshooting

- **First design run takes ~30–60 s:** `RecipeEngine` fits its cross-validated ensemble once per family on the first query; subsequent queries are fast.
- **0 recipes returned for Lead:** Check that `Ash %` is ≥ `Pb % (PbO)`, or leave `Ash %` and `Pb %` blank (`Any`).
- **Startup error:** Check `%LOCALAPPDATA%\StabiliserLab\logs\stabiliserlab.log`. On very old Windows 10 machines, install Microsoft Edge WebView2 Runtime if missing.

---

## Developer Build Instructions

### 1. Build Frontend + Desktop Executable
Close any open `StabiliserLab` window, then run:
```powershell
cd d:\PHD\POLYSTAB
.\build_desktop.ps1
```
Output: `d:\PHD\POLYSTAB\dist\StabiliserLab\StabiliserLab.exe`.

### 2. Build Windows Installer (`StabiliserLab-Setup-1.0.0.exe`)
1. Install [Inno Setup 6](https://jrsoftware.org/isinfo.php).
2. Open `d:\PHD\POLYSTAB\installer\StabiliserLab.iss` and click **Build → Compile**.
3. Output: `d:\PHD\POLYSTAB\dist\StabiliserLab-Setup-1.0.0.exe`.

### 3. Build macOS App & DMG (Run on a Mac)
PyInstaller cannot cross-compile macOS apps from Windows. On a Mac with Python 3, Node.js, `pywebview`, and `pyinstaller` installed:
```bash
chmod +x build_mac.sh installer/restore_backup_mac.sh
./build_mac.sh
```
Output: `dist/StabiliserLab.app` and `dist/StabiliserLab-1.0.0.dmg`. Client data is stored in `~/Library/Application Support/StabiliserLab/`.
