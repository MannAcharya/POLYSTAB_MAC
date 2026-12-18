# StabiliserLab — Clean Windows PC Test Checklist

Use this checklist to verify a fresh install on a separate Windows 10/11 PC (with no Python, Node.js, or internet connection required).

## 1. Installation & Launch
- [ ] Run `StabiliserLab-Setup-1.0.0.exe` (or copy `dist\StabiliserLab\` to the target PC).
- [ ] Verify Desktop and Start Menu shortcuts are created.
- [ ] Launch **StabiliserLab** — native window opens with no browser address bar and no console window.
- [ ] Verify `%LOCALAPPDATA%\StabiliserLab\` is created with `config.json`, `data\recipes.db`, `backups\`, and `logs\stabiliserlab.log`.

## 2. Authentication & Security
- [ ] Try signing in with `admin` and a **wrong** password → shows `Incorrect password.`
- [ ] Sign in as `admin` / `admin123` → opens **Overview**.
- [ ] Go to **Users**, click **Reset password** for `admin`, sign out, and verify the new password works.
- [ ] Verify the app is offline and bound only to `127.0.0.1` (not reachable from another PC on the LAN).

## 3. Recipe Design & Persistence
- [ ] Sign in as `labtech` / `labtech123`.
- [ ] On **Design**, set `Lead`, `CRT 30–35`, `Pipe` (leave `Ash %` and `Pb %` blank) and click **Run design**.
- [ ] Verify no `Sample data` badge appears and both **Existing** and **New candidate** tables populate with independent scrollers.
- [ ] Click a recipe (e.g. `N-101`) and verify ingredients display in **`g per 100 g`** (total `100.0 g`).
- [ ] Go to **Library**, select `N-101`, record a measured CRT, and verify it promotes to `EXISTING (measured)`.
- [ ] Close and reopen **StabiliserLab**, run the same design, and verify `N-101` now appears under **Existing recipes (measured in lab)**.

## 4. Accounts, Backup, Upgrade & Uninstall
- [ ] Sign in as `accounts` / `accounts123`, update an ingredient price, save, close/reopen the app, and confirm the new price persists.
- [ ] Sign in as `admin`, click **Backup database** on **Overview**, and verify a `recipes_*.db` file appears in `%LOCALAPPDATA%\StabiliserLab\backups\`.
- [ ] Run `restore_backup.bat` with the app closed and verify restore succeeds.
- [ ] Re-run the installer over an existing install and verify `recipes.db` (users, prices, lab results) is preserved.
- [ ] Run **Uninstall** from Windows Settings / Start Menu and confirm program files are removed cleanly.
