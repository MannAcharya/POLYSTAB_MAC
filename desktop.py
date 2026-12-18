"""Desktop entry point for StabiliserLab (FastAPI + SQLite + RecipeEngine + PyWebView)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import uvicorn
import webview
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel


# ─────────────────────────── paths, config & logging ───────────────────────────
def resource_root() -> Path:
    """Return PyInstaller bundle directory or repository root."""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else Path(__file__).resolve().parent


def find_dist_dir(root: Path) -> Path:
    """Locate the built Vite dist/ folder in bundled or dev layouts."""
    for candidate in (root / "dist", root / "frontend" / "dist"):
        if (candidate / "index.html").is_file():
            return candidate
    raise FileNotFoundError(
        "Frontend build not found. Run 'npm run build' in frontend/ first."
    )


def find_pipeline_dir(root: Path) -> Path:
    """Locate pipeline/ directory in bundled or dev layouts."""
    for candidate in (root / "pipeline", Path(__file__).resolve().parent / "pipeline"):
        if (candidate / "notebooks" / "04_recipe_engine.py").is_file():
            return candidate
    raise FileNotFoundError("Pipeline directory not found.")


def app_data_dir() -> Path:
    """Return writable per-user directory for persisted data, logs, and backups."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    d = base / "StabiliserLab"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_config(base_dir: Path) -> dict[str, Any]:
    """Load or initialize config.json in the user data directory."""
    cfg_path = base_dir / "config.json"
    defaults: dict[str, Any] = {
        "data_dir": str(base_dir / "data"),
        "backup_dir": str(base_dir / "backups"),
        "log_dir": str(base_dir / "logs"),
        "backup_retention_days": 7,
    }
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except Exception:
            pass
    else:
        cfg_path.write_text(json.dumps(defaults, indent=2), encoding="utf-8")

    for k in ("data_dir", "backup_dir", "log_dir"):
        Path(defaults[k]).mkdir(parents=True, exist_ok=True)
    return defaults


def setup_logging(log_dir: Path) -> logging.Logger:
    """Configure rotating file logging."""
    logger = logging.getLogger("stabiliserlab")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            log_dir / "stabiliserlab.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        )
        logger.addHandler(handler)
    return logger


def free_port() -> int:
    """Bind an ephemeral localhost port and return it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_server(port: int, timeout: float = 15.0) -> None:
    """Wait until the local HTTP server accepts TCP connections."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"Local server did not start on port {port}")


# ─────────────────────────── password hashing ───────────────────────────
def hash_password(password: str, salt: str | None = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 120_000)
    return f"{s}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, expected = stored.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return hmac.compare_digest(dk.hex(), expected)


# ─────────────────────────── SQLite persistence ───────────────────────────
SEED_INGREDIENTS = [
    ("Tribasic lead sulphate", "Lead stabiliser", 210.0, 205.0, "Initial", "system"),
    ("Dibasic lead phosphite", "Lead stabiliser", 235.0, 235.0, "Initial", "system"),
    ("Calcium stearate", "Lubricant / co-stabiliser", 118.0, 121.0, "Initial", "system"),
    ("Zinc stearate", "Co-stabiliser", 165.0, 165.0, "Initial", "system"),
    ("Stearic acid", "Lubricant", 96.0, 96.0, "Initial", "system"),
    ("PE wax", "Lubricant", None, None, "not set", "none"),
    ("Calcium carbonate", "Filler", 14.0, 14.0, "Initial", "system"),
]

SEED_MODELS = [
    ("lead", "Lead", "GOOD FOR SHORTLISTING", "ok", 27, "about 2 min", "about 0.7", "20 Nov 2026"),
    ("czn", "Ca-Zn non-cable", "MEDIUM: USE AS A GUIDE", "warn", 17, "about 2.2 min", "about 0.3", "20 Nov 2026"),
    ("cable", "Ca-Zn cable", "LOW: ROUGH GUIDE ONLY", "bad", 6, "about 40 %", "not reliable", "20 Nov 2026"),
]


class AppStore:
    def __init__(self, db_path: Path, backup_dir: Path, retention_days: int, logger: logging.Logger) -> None:
        self.db_path = db_path
        self.backup_dir = backup_dir
        self.retention_days = retention_days
        self.logger = logger
        self._lock = threading.Lock()
        self._init_schema()
        self._seed_defaults()
        self.run_daily_backup()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), check_same_thread=False)

    def _init_schema(self) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS recipes (
                    id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    family TEXT NOT NULL,
                    application TEXT NOT NULL,
                    crt REAL,
                    band REAL NOT NULL DEFAULT 0,
                    ash REAL NOT NULL DEFAULT 0,
                    pb REAL NOT NULL DEFAULT 0,
                    base_cost REAL,
                    closest TEXT,
                    ingredients_json TEXT NOT NULL,
                    measured_json TEXT,
                    sig TEXT NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    role TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    last_sign_in TEXT NOT NULL DEFAULT 'never',
                    active INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS ingredients (
                    name TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    price REAL,
                    previous REAL,
                    updated TEXT NOT NULL,
                    by TEXT NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    time TEXT NOT NULL,
                    user TEXT NOT NULL,
                    role TEXT NOT NULL,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    kind TEXT NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS models (
                    key TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    badge TEXT NOT NULL,
                    tone TEXT NOT NULL,
                    real INTEGER NOT NULL,
                    error TEXT NOT NULL,
                    r2 TEXT NOT NULL,
                    trained TEXT NOT NULL
                )
                """
            )
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS lab_results (
                    recipe TEXT PRIMARY KEY,
                    family TEXT NOT NULL,
                    model TEXT NOT NULL,
                    crt REAL NOT NULL,
                    by TEXT NOT NULL,
                    include INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
            )

    def _seed_defaults(self) -> None:
        with self._lock, self._conn() as c:
            if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                for uname, role, pw in (
                    ("admin", "Admin", "admin123"),
                    ("labtech", "Lab tech", "labtech123"),
                    ("accounts", "Accounts", "accounts123"),
                ):
                    c.execute(
                        "INSERT INTO users (username, role, password_hash, last_sign_in, active) VALUES (?, ?, ?, 'never', 1)",
                        (uname, role, hash_password(pw)),
                    )
            if c.execute("SELECT COUNT(*) FROM ingredients").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO ingredients (name, type, price, previous, updated, by) VALUES (?, ?, ?, ?, ?, ?)",
                    SEED_INGREDIENTS,
                )
            if c.execute("SELECT COUNT(*) FROM models").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO models (key, name, badge, tone, real, error, r2, trained) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    SEED_MODELS,
                )

    def run_daily_backup(self, force: bool = False) -> Path | None:
        """Create a daily SQLite backup and prune backups older than retention_days."""
        try:
            stamp = datetime.now().strftime("%Y-%m-%d")
            target = self.backup_dir / f"recipes_{stamp}.db"
            if force and target.exists():
                target = self.backup_dir / f"recipes_{datetime.now().strftime('%Y-%m-%d_%H%M%S')}.db"
            if not target.exists() or force:
                with self._lock, self._conn() as src, sqlite3.connect(str(target)) as dst:
                    src.backup(dst)
                self.logger.info("Database backup created: %s", target.name)

            backups = sorted(
                self.backup_dir.glob("recipes_*.db"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in backups[self.retention_days :]:
                old.unlink(missing_ok=True)
            return target
        except Exception as exc:
            self.logger.error("Backup failed: %s", exc)
            return None

    # ── Helpers ──
    @staticmethod
    def _stamp() -> str:
        return datetime.now().strftime("%d %b %Y %H:%M")

    @staticmethod
    def _signature(family: str, application: str, ingredients: dict[str, float]) -> str:
        norm = {k: round(float(v), 2) for k, v in sorted(ingredients.items()) if v > 0}
        return json.dumps([family, application, norm], sort_keys=True)

    @staticmethod
    def _row_to_recipe(row: tuple[Any, ...]) -> dict[str, Any]:
        (
            rid, status, family, application, crt, band, ash, pb,
            base_cost, closest, ing_json, meas_json, _sig,
        ) = row
        out: dict[str, Any] = {
            "id": rid,
            "status": status,
            "family": family,
            "application": application,
            "crt": crt,
            "band": band,
            "ash": ash,
            "pb": pb,
            "baseCost": base_cost,
            "ingredients": json.loads(ing_json),
        }
        if closest:
            out["closest"] = closest
        if meas_json:
            out["measured"] = json.loads(meas_json)
        return out

    def _add_audit(self, c: sqlite3.Connection, user: str, role: str, action: str, detail: str, kind: str) -> None:
        c.execute(
            "INSERT INTO audit (time, user, role, action, detail, kind) VALUES (?, ?, ?, ?, ?, ?)",
            (self._stamp(), user, role, action, detail, kind),
        )

    # ── Bootstrap & Auth ──
    def bootstrap(self) -> dict[str, Any]:
        with self._lock, self._conn() as c:
            users = [
                {"username": r[0], "role": r[1], "lastSignIn": r[2], "active": bool(r[3])}
                for r in c.execute("SELECT username, role, last_sign_in, active FROM users ORDER BY username").fetchall()
            ]
            ingredients = [
                {"name": r[0], "type": r[1], "price": r[2], "previous": r[3], "updated": r[4], "by": r[5]}
                for r in c.execute("SELECT name, type, price, previous, updated, by FROM ingredients").fetchall()
            ]
            recipes = [
                self._row_to_recipe(r)
                for r in c.execute("SELECT * FROM recipes").fetchall()
            ]
            audit = [
                {"id": r[0], "time": r[1], "user": r[2], "role": r[3], "action": r[4], "detail": r[5], "kind": r[6]}
                for r in c.execute("SELECT id, time, user, role, action, detail, kind FROM audit ORDER BY id DESC LIMIT 200").fetchall()
            ]
            models = [
                {"key": r[0], "name": r[1], "badge": r[2], "tone": r[3], "real": r[4], "error": r[5], "r2": r[6], "trained": r[7]}
                for r in c.execute("SELECT key, name, badge, tone, real, error, r2, trained FROM models").fetchall()
            ]
            lab_results = [
                {"recipe": r[0], "family": r[1], "model": r[2], "crt": r[3], "by": r[4], "include": bool(r[5])}
                for r in c.execute("SELECT recipe, family, model, crt, by, include FROM lab_results").fetchall()
            ]
        return {
            "users": users,
            "ingredients": ingredients,
            "recipes": recipes,
            "audit": audit,
            "models": models,
            "labResults": lab_results,
        }

    def authenticate(self, username: str, password: str) -> tuple[dict[str, Any] | None, str | None]:
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT username, role, password_hash, active FROM users WHERE username = ?",
                (username.strip(),),
            ).fetchone()
            if not row:
                return None, "Unknown username."
            uname, role, pw_hash, active = row
            if not active:
                return None, "This account is disabled. Ask an admin."
            if not verify_password(password, pw_hash):
                return None, "Incorrect password."
            c.execute(
                "UPDATE users SET last_sign_in = ? WHERE username = ?",
                (self._stamp(), uname),
            )
        return {"username": uname, "role": role}, None

    def add_user(self, username: str, role: str, password: str, actor: str, actor_role: str) -> None:
        with self._lock, self._conn() as c:
            if c.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise HTTPException(status_code=409, detail="This username is taken.")
            c.execute(
                "INSERT INTO users (username, role, password_hash, last_sign_in, active) VALUES (?, ?, ?, 'never', 1)",
                (username, role, hash_password(password)),
            )
            self._add_audit(c, actor, actor_role, "Added user", f"{username} ({role})", "user")

    def toggle_user(self, username: str, actor: str, actor_role: str) -> bool:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT active FROM users WHERE username = ?", (username,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="User not found.")
            new_active = 0 if row[0] else 1
            c.execute("UPDATE users SET active = ? WHERE username = ?", (new_active, username))
            self._add_audit(
                c, actor, actor_role,
                "Enabled user" if new_active else "Disabled user",
                username, "user",
            )
            return bool(new_active)

    def reset_password(self, username: str, new_password: str, actor: str, actor_role: str) -> None:
        with self._lock, self._conn() as c:
            if not c.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise HTTPException(status_code=404, detail="User not found.")
            c.execute(
                "UPDATE users SET password_hash = ? WHERE username = ?",
                (hash_password(new_password), username),
            )
            self._add_audit(c, actor, actor_role, "Reset password", username, "user")

    # ── Prices ──
    def save_prices(self, changes: dict[str, float | None], effective: str, actor: str, actor_role: str) -> None:
        with self._lock, self._conn() as c:
            for name, new_price in changes.items():
                row = c.execute("SELECT price FROM ingredients WHERE name = ?", (name,)).fetchone()
                if not row:
                    continue
                old_price = row[0]
                if old_price == new_price:
                    continue
                c.execute(
                    "UPDATE ingredients SET previous = ?, price = ?, updated = ?, by = ? WHERE name = ?",
                    (old_price, new_price, effective, actor, name),
                )
                detail = (
                    f"{name} set to {new_price:.2f}"
                    if old_price is None and new_price is not None
                    else f"{name} {old_price:.2f} to {0.0 if new_price is None else new_price:.2f}"
                )
                self._add_audit(c, actor, actor_role, "Updated price", detail, "price")

    # ── Recipes & Lab ──
    def list_recipes(self) -> list[dict[str, Any]]:
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT * FROM recipes").fetchall()
        return [self._row_to_recipe(r) for r in rows]

    def upsert_generated(self, recipe: dict[str, Any]) -> dict[str, Any]:
        sig = self._signature(recipe["family"], recipe["application"], recipe["ingredients"])
        with self._lock, self._conn() as c:
            existing = c.execute("SELECT * FROM recipes WHERE sig = ?", (sig,)).fetchone()
            if existing:
                return self._row_to_recipe(existing)

            row = c.execute("SELECT v FROM meta WHERE k = 'gen_seq'").fetchone()
            seq = int(row[0]) + 1 if row else 101
            c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('gen_seq', ?)", (str(seq),))
            rid = f"N-{seq:03d}"
            saved = {**recipe, "id": rid}
            c.execute(
                """
                INSERT INTO recipes
                (id, status, family, application, crt, band, ash, pb, base_cost, closest, ingredients_json, measured_json, sig)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid, saved["status"], saved["family"], saved["application"],
                    saved["crt"], saved["band"], saved["ash"], saved["pb"],
                    saved["baseCost"], saved.get("closest"),
                    json.dumps(saved["ingredients"]), None, sig,
                ),
            )
            return saved

    def upsert_recipe(self, old_id: str, recipe: dict[str, Any], actor: str = "system", actor_role: str = "") -> dict[str, Any]:
        sig = self._signature(recipe["family"], recipe["application"], recipe["ingredients"])
        meas_json = json.dumps(recipe["measured"]) if recipe.get("measured") else None
        with self._lock, self._conn() as c:
            if old_id != recipe["id"]:
                c.execute("DELETE FROM recipes WHERE id = ?", (old_id,))
            c.execute(
                """
                INSERT OR REPLACE INTO recipes
                (id, status, family, application, crt, band, ash, pb, base_cost, closest, ingredients_json, measured_json, sig)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    recipe["id"], recipe["status"], recipe["family"], recipe["application"],
                    recipe.get("crt"), recipe.get("band", 0), recipe.get("ash", 0),
                    recipe.get("pb", 0), recipe.get("baseCost"), recipe.get("closest"),
                    json.dumps(recipe.get("ingredients", {})), meas_json, sig,
                ),
            )
            if actor_role:
                action = "Saved draft" if recipe["status"] == "draft" else "Edited formulation"
                self._add_audit(c, actor, actor_role, action, f"{recipe['id']}, ingredient amounts saved", "formulation")
        return recipe

    def record_lab(self, recipe_id: str, measured: dict[str, Any], actor: str, actor_role: str) -> dict[str, Any] | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if not row:
                return None
            rec = self._row_to_recipe(row)
            c.execute(
                "UPDATE recipes SET status = 'existing', crt = ?, band = 0, measured_json = ? WHERE id = ?",
                (float(measured["crt"]), json.dumps(measured), recipe_id),
            )
            model_key = "lead" if rec["family"] == "Lead" else ("cable" if rec["application"] == "Cable" else "czn")
            c.execute(
                "INSERT OR REPLACE INTO lab_results (recipe, family, model, crt, by, include) VALUES (?, ?, ?, ?, ?, 1)",
                (recipe_id, rec["family"], model_key, float(measured["crt"]), actor),
            )
            self._add_audit(c, actor, actor_role, "Recorded lab result", f"{recipe_id} measured CRT added", "lab")
            updated = c.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            return self._row_to_recipe(updated) if updated else None

    def matching_existing(self, t: "DesignTarget") -> list[dict[str, Any]]:
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM recipes WHERE status = 'existing' AND family = ?",
                (t.family,),
            ).fetchall()
        hits: list[dict[str, Any]] = []
        for row in rows:
            r = self._row_to_recipe(row)
            crt = r.get("crt")
            if crt is None or not (t.crtMin <= crt <= t.crtMax):
                continue
            if t.application and t.application.lower() not in r["application"].lower():
                continue
            if t.ashMin is not None and r["ash"] < t.ashMin:
                continue
            if t.ashMax is not None and r["ash"] > t.ashMax:
                continue
            if t.family == "Lead":
                if t.pbMin is not None and r["pb"] < t.pbMin:
                    continue
                if t.pbMax is not None and r["pb"] > t.pbMax:
                    continue
            if t.maxCost is not None and r.get("baseCost") is not None and r["baseCost"] > t.maxCost:
                continue
            hits.append(r)
        return hits

    # ── Models & Audit ──
    def toggle_lab_include(self, recipe_id: str) -> None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT include FROM lab_results WHERE recipe = ?", (recipe_id,)).fetchone()
            if row:
                c.execute("UPDATE lab_results SET include = ? WHERE recipe = ?", (0 if row[0] else 1, recipe_id))

    def retrain_models(self, key: str, actor: str, actor_role: str) -> None:
        today_str = datetime.now().strftime("%d %b %Y")
        with self._lock, self._conn() as c:
            keys = [r[0] for r in c.execute("SELECT key FROM models").fetchall()] if key == "all" else [key]
            for k in keys:
                cnt = c.execute(
                    "SELECT COUNT(*) FROM lab_results WHERE include = 1 AND model = ?", (k,)
                ).fetchone()[0]
                c.execute(
                    "UPDATE models SET trained = ?, real = real + ? WHERE key = ?",
                    (today_str, cnt, k),
                )
                c.execute("DELETE FROM lab_results WHERE include = 1 AND model = ?", (k,))
            label = "All models" if key == "all" else key
            self._add_audit(c, actor, actor_role, "Retrained model", label, "model")

    def log_audit(self, user: str, role: str, action: str, detail: str, kind: str) -> None:
        with self._lock, self._conn() as c:
            self._add_audit(c, user, role, action, detail, kind)


# ─────────────────────────── ML RecipeEngine bridge ───────────────────────────
class DesignTarget(BaseModel):
    family: str
    crtMin: float
    crtMax: float
    ashMin: float | None = None
    ashMax: float | None = None
    pbMin: float | None = None
    pbMax: float | None = None
    application: str
    lubricant: str = "Any"
    maxCost: float | None = None


class LoginPayload(BaseModel):
    username: str
    password: str


class AddUserPayload(BaseModel):
    username: str
    role: str
    password: str
    actor: str = "admin"
    actorRole: str = "Admin"


class ToggleUserPayload(BaseModel):
    actor: str = "admin"
    actorRole: str = "Admin"


class ResetPasswordPayload(BaseModel):
    password: str
    actor: str = "admin"
    actorRole: str = "Admin"


class SavePricesPayload(BaseModel):
    changes: dict[str, float | None]
    effective: str
    actor: str = "accounts"
    actorRole: str = "Accounts"


class SaveRecipePayload(BaseModel):
    oldId: str
    recipe: dict[str, Any]
    actor: str = "labtech"
    actorRole: str = "Lab tech"


class LabRecordPayload(BaseModel):
    crt: float
    method: str
    temp: float
    date: str
    by: str = "labtech"
    actorRole: str = "Lab tech"
    recipe: dict[str, Any] | None = None


class AuditPayload(BaseModel):
    user: str
    role: str
    action: str
    detail: str
    kind: str


class RetrainPayload(BaseModel):
    key: str
    actor: str = "admin"
    actorRole: str = "Admin"


class EngineManager:
    def __init__(self, pipeline_dir: Path, logger: logging.Logger) -> None:
        self.pipeline_dir = pipeline_dir
        self.logger = logger
        self._lock = threading.Lock()
        self._engines: dict[str, Any] = {}

    def get(self, family_key: str) -> Any:
        with self._lock:
            if family_key not in self._engines:
                notebooks_dir = str(self.pipeline_dir / "notebooks")
                if notebooks_dir not in sys.path:
                    sys.path.insert(0, notebooks_dir)
                from importlib import import_module

                self.logger.info("Initializing RecipeEngine(%s)...", family_key)
                mod = import_module("04_recipe_engine")
                self._engines[family_key] = mod.RecipeEngine(family_key, verbose=False)
                self.logger.info("RecipeEngine(%s) ready.", family_key)
            return self._engines[family_key]


def _parse_crt(val: Any) -> float | None:
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"[-+]?\d*\.?\d+", str(val or ""))
    return float(m.group(0)) if m else None


def _lube_matches(ingredients: dict[str, float], lubricant: str) -> bool:
    if not lubricant or lubricant == "Any":
        return True
    keys = [k.lower() for k, v in ingredients.items() if v > 0]
    if lubricant in ingredients and ingredients[lubricant] > 0:
        return True
    token_map = {
        "Calcium stearate": ("castearate", "calcium stearate"),
        "Stearic acid": ("stearic",),
        "PE wax": ("pe_wax", "pe wax"),
    }
    tokens = token_map.get(lubricant, (lubricant.lower(),))
    return any(any(tok in k for tok in tokens) for k in keys)


def create_app(dist_dir: Path, pipeline_dir: Path, store: AppStore, logger: logging.Logger) -> FastAPI:
    """Create FastAPI app serving API routes and built frontend assets."""
    app = FastAPI(title="StabiliserLab")
    engines = EngineManager(pipeline_dir, logger)

    @app.get("/api/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/bootstrap")
    def bootstrap() -> dict[str, Any]:
        return store.bootstrap()

    @app.post("/api/login")
    def login(p: LoginPayload) -> dict[str, Any]:
        user, err = store.authenticate(p.username, p.password)
        if err:
            return {"ok": False, "error": err}
        return {"ok": True, "user": user}

    @app.post("/api/users")
    def add_user(p: AddUserPayload) -> dict[str, bool]:
        store.add_user(p.username.strip(), p.role, p.password, p.actor, p.actorRole)
        return {"ok": True}

    @app.post("/api/users/{username}/toggle")
    def toggle_user(username: str, p: ToggleUserPayload) -> dict[str, Any]:
        active = store.toggle_user(username, p.actor, p.actorRole)
        return {"ok": True, "active": active}

    @app.post("/api/users/{username}/password")
    def reset_pw(username: str, p: ResetPasswordPayload) -> dict[str, bool]:
        store.reset_password(username, p.password, p.actor, p.actorRole)
        return {"ok": True}

    @app.put("/api/prices")
    def save_prices(p: SavePricesPayload) -> dict[str, bool]:
        store.save_prices(p.changes, p.effective, p.actor, p.actorRole)
        return {"ok": True}

    @app.get("/api/recipes")
    def list_recipes() -> list[dict[str, Any]]:
        return store.list_recipes()

    @app.put("/api/recipes")
    def save_recipe(p: SaveRecipePayload) -> dict[str, Any]:
        saved = store.upsert_recipe(p.oldId, p.recipe, p.actor, p.actorRole)
        return {"ok": True, "recipe": saved}

    @app.post("/api/recipes/{recipe_id}/lab")
    def record_lab(recipe_id: str, payload: LabRecordPayload) -> dict[str, Any]:
        measured = {
            "crt": payload.crt,
            "method": payload.method,
            "temp": payload.temp,
            "date": payload.date,
            "by": payload.by,
        }
        updated = store.record_lab(recipe_id, measured, payload.by, payload.actorRole)
        if updated is None and payload.recipe is not None:
            rec = {
                **payload.recipe,
                "id": recipe_id,
                "status": "existing",
                "crt": payload.crt,
                "band": 0,
                "measured": measured,
            }
            updated = store.upsert_recipe(recipe_id, rec, payload.by, payload.actorRole)
        return {"ok": updated is not None, "recipe": updated}

    @app.post("/api/lab/{recipe_id}/toggle")
    def toggle_lab(recipe_id: str) -> dict[str, bool]:
        store.toggle_lab_include(recipe_id)
        return {"ok": True}

    @app.post("/api/models/retrain")
    def retrain(p: RetrainPayload) -> dict[str, bool]:
        store.retrain_models(p.key, p.actor, p.actorRole)
        return {"ok": True}

    @app.post("/api/audit")
    def add_audit(p: AuditPayload) -> dict[str, bool]:
        store.log_audit(p.user, p.role, p.action, p.detail, p.kind)
        return {"ok": True}

    @app.post("/api/backup")
    def backup_now() -> dict[str, Any]:
        path = store.run_daily_backup(force=True)
        return {"ok": path is not None, "file": path.name if path else None}

    @app.post("/api/design")
    def run_design(t: DesignTarget) -> dict[str, Any]:
        fam_key = "lead" if t.family == "Lead" else "cazn"
        eng = engines.get(fam_key)

        constraints: dict[str, tuple[Any, Any]] = {}
        if t.ashMin is not None or t.ashMax is not None:
            constraints["Ash_pct"] = (
                t.ashMin if t.ashMin is not None else "-",
                t.ashMax if t.ashMax is not None else "-",
            )
        if t.family == "Lead" and (t.pbMin is not None or t.pbMax is not None):
            constraints["Pb_as_PbO_pct"] = (
                t.pbMin if t.pbMin is not None else "-",
                t.pbMax if t.pbMax is not None else "-",
            )
        if t.maxCost is not None:
            constraints["Cost_INR_per_kg"] = ("-", t.maxCost)

        res = eng.design(
            crt_range=(t.crtMin, t.crtMax),
            application=t.application or None,
            constraints=constraints,
            n_new=8,
            n_existing=10,
        )

        existing_out: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for r in res.get("existing", []):
            ing = r.get("recipe_kg_per_100", {})
            if not _lube_matches(ing, t.lubricant):
                continue
            rid = str(r["product"])
            seen_ids.add(rid)
            existing_out.append(
                {
                    "id": rid,
                    "status": "existing",
                    "family": t.family,
                    "application": r.get("application") or t.application,
                    "crt": _parse_crt(r.get("CRT_measured")),
                    "band": 0,
                    "ash": float(r.get("Ash_pct", 0.0)),
                    "pb": float(r.get("Pb_as_PbO_pct", 0.0)),
                    "baseCost": float(r.get("cost_INR_per_kg", 0.0)),
                    "ingredients": ing,
                }
            )

        for r in store.matching_existing(t):
            if r["id"] not in seen_ids and _lube_matches(r["ingredients"], t.lubricant):
                existing_out.append(r)
                seen_ids.add(r["id"])

        generated_out: list[dict[str, Any]] = []
        for r in res.get("new", []):
            ing = r.get("recipe_kg_per_100", {})
            if not _lube_matches(ing, t.lubricant):
                continue
            lo_b, hi_b = r.get("CRT_band", [r["CRT_predicted"], r["CRT_predicted"]])
            band = round(max(0.0, (float(hi_b) - float(lo_b)) / 2.0), 1)
            candidate = {
                "status": "generated",
                "family": t.family,
                "application": t.application,
                "crt": float(r["CRT_predicted"]),
                "band": band,
                "ash": float(r.get("Ash_pct", 0.0)),
                "pb": float(r.get("Pb_as_PbO_pct", 0.0)),
                "baseCost": float(r.get("cost_INR_per_kg", 0.0)),
                "closest": str(r.get("closest_real_recipe", "")),
                "ingredients": ing,
            }
            saved = store.upsert_generated(candidate)
            if saved["status"] == "existing":
                if saved["id"] not in seen_ids:
                    existing_out.append(saved)
                    seen_ids.add(saved["id"])
            else:
                generated_out.append(saved)

        return {"existing": existing_out, "generated": generated_out, "note": res.get("note") or ""}

    app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="static")
    return app


def _show_fatal_error(msg: str) -> None:
    try:
        if sys.platform == "darwin":
            import subprocess
            safe = msg.replace('"', '\\"')
            subprocess.run(["osascript", "-e", f'display alert "StabiliserLab Error" message "{safe}" as critical'], check=False)
            return
        if os.name == "nt":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "StabiliserLab Error", 0x10)
            return
    except Exception:
        pass
    print(msg, file=sys.stderr)


def main() -> None:
    base_dir = app_data_dir()
    cfg = load_config(base_dir)
    logger = setup_logging(Path(cfg["log_dir"]))

    try:
        root = resource_root()
        dist_dir = find_dist_dir(root)
        pipeline_dir = find_pipeline_dir(root)
        store = AppStore(
            Path(cfg["data_dir"]) / "recipes.db",
            Path(cfg["backup_dir"]),
            int(cfg.get("backup_retention_days", 7)),
            logger,
        )
        port = free_port()

        config = uvicorn.Config(
            create_app(dist_dir, pipeline_dir, store, logger),
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        try:
            wait_for_server(port)
            webview.create_window(
                "StabiliserLab",
                f"http://127.0.0.1:{port}/",
                width=1280,
                height=820,
                min_size=(960, 640),
            )
            webview.start()
        finally:
            server.should_exit = True
            thread.join(timeout=2.0)
    except Exception as exc:
        logger.exception("Fatal startup error")
        _show_fatal_error(
            f"StabiliserLab could not start.\n\nDetails: {exc}\n\nLog file: {Path(cfg['log_dir']) / 'stabiliserlab.log'}"
        )


if __name__ == "__main__":
    main()
