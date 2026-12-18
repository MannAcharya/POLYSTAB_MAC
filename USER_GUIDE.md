# StabiliserLab — User Guide

StabiliserLab is an offline Windows desktop application for finding existing PVC stabiliser formulations, predicting new candidate recipes for a target Congo Red Time (CRT), comparing costs, and recording lab test results.

---

## 1. Signing In
Open **StabiliserLab** from your Desktop or Start Menu shortcut.

Default accounts (ask your Admin to change these passwords on first use):
- **Lab tech:** `labtech` / `labtech123`
- **Accounts:** `accounts` / `accounts123`
- **Admin:** `admin` / `admin123`

---

## 2. Finding & Designing Recipes (Lab tech)
1. Go to **Design**.
2. Choose **Family** (`Lead` or `Ca-Zn`), enter **CRT min / max** (minutes), and select **Application** (`Pipe`, `WPC`, `Wall Panel`, `Fitting`, etc.).
3. Leave **Ash %**, **Pb % (PbO)**, **Lubricant**, and **Max cost** blank to search all values, or enter limits if needed. *(For Lead, Ash % is always ≥ Pb %.)*
4. Click **Run design**. *(The first run after opening the app takes ~30–60 seconds to initialize the model; subsequent runs are fast.)*
5. Review the two tables:
   - **Existing recipes (measured in lab):** Proven lab recipes.
   - **New candidate recipes (predicted):** Shortlist candidates (`N-101`, …) with a ~±2 min prediction band.
6. Click any recipe name to view its full ingredient list (**g per 100 g**, total `100 g`). Tick up to 4 checkboxes to **Compare** side-by-side or **Export CSV**.

---

## 3. Recording Lab Results & Editing Formulations (Lab tech)
1. Open **Library** (or **Generated candidates**).
2. Select a recipe to edit ingredient amounts (`g per 100 g`, total must equal `100 g`) or enter a **Measured CRT**, **Test method**, **Temperature**, and **Date** under **Record lab result**.
3. Recording a measured CRT promotes a predicted candidate to **Existing (measured)** so it appears in future searches.

---

## 4. Updating Ingredient Prices (Accounts)
1. Open **Ingredient prices**, enter updated `Rs/kg` prices (or click **Import prices (CSV)** with `Ingredient` and `Price` columns), set **Effective from**, and click **Save changes**.
2. Recipe costs recalculate automatically across the app.

---

## 5. Administration & Backups (Admin)
- **Users:** Add new users, disable/enable accounts, or click **Reset password**.
- **Overview → Backup database:** Creates an immediate backup in `%LOCALAPPDATA%\StabiliserLab\backups\` (an automatic daily backup also runs on startup, keeping the last 7 copies).
- **Restore a backup:** Close StabiliserLab, run **Restore Database Backup** from the Start Menu (or `restore_backup.bat`), and pick a backup number.
