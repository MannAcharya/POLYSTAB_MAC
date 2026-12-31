"""StabiliserLab ML training, Leave-One-Grade-Group-Out validation, and recipe predictor."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.dummy import DummyRegressor
from sklearn.ensemble import RandomForestRegressor
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, RBF, WhiteKernel
from sklearn.linear_model import Ridge
from sklearn.model_selection import LeaveOneGroupOut
from sklearn.neighbors import KNeighborsRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

INFO_COLS = [
    "record_id",
    "data_type",
    "parent_grade",
    "system",
    "grade_group",
    "allowed_materials_only",
    "applications",
    "Pb_pct_measured",
    "Pb_pct_calculated",
    "ash_pct_measured",
    "ash_pct_estimated",
    "CRT_min_low",
    "CRT_min_high",
    "rm_cost_per_kg",
    "usable_for_training",
]

FORM_HINTS: dict[str, str] = {
    "Stearic Acid 1843 ( ADANI)": "Liquid",
    "Stearic Acid 1843 ( ADANI) PRILLS": "Prills",
    "PE WAX IMPORTED Flakes": "Flakes",
    "PE WAX IMPORTED Powder": "Powder",
    "PE WAX CAPTIVE": "Powder/Flakes",
    "PE WAX HALDIA MP-22": "Powder",
    "PE WAX Haldia 300-22": "Powder",
    "TNPP": "Liquid",
    "RA 250": "Liquid/Solution",
    "Surfix II (CPVC grade)": "Liquid/Paste",
    "Hydrogenated Palm oil": "Solid/Flakes",
    "Hydrogenated Castor Oil": "Flakes/Powder",
    "Ethylene Glycol Monostearate": "Flakes/Powder",
    "Fully refined Paraffin Wax": "Solid/Flakes",
    "BT100 MB": "Granules/Powder",
    "BT93MB": "Granules/Powder",
}


def infer_form(material_name: str) -> str:
    if material_name in FORM_HINTS:
        return FORM_HINTS[material_name]
    low = material_name.lower()
    if "liquid" in low:
        return "Liquid"
    if "prill" in low:
        return "Prills"
    if "flake" in low:
        return "Flakes"
    if "powder" in low:
        return "Powder"
    if "wax" in low or "oil" in low:
        return "Solid/Flakes"
    return "Powder"


def _candidate_models() -> dict[str, Any]:
    return {
        "MeanBaseline": DummyRegressor(strategy="mean"),
        "Ridge": make_pipeline(StandardScaler(), Ridge(alpha=10.0)),
        "NearestNeighbour": make_pipeline(StandardScaler(), KNeighborsRegressor(n_neighbors=3, weights="distance")),
        "RandomForest": RandomForestRegressor(n_estimators=200, min_samples_leaf=2, random_state=42),
        "GaussianProcess": make_pipeline(
            StandardScaler(),
            GaussianProcessRegressor(
                kernel=ConstantKernel(1.0) * RBF(1.0) + WhiteKernel(0.1),
                normalize_y=True,
                n_restarts_optimizer=1,
                random_state=42,
            ),
        ),
    }


def inspect_datasets(data_path: Path, materials_path: Path) -> dict[str, Any]:
    """Inspect training data and materials for consistency without altering values."""
    df = pd.read_csv(data_path)
    mat = pd.read_csv(materials_path)
    rm_cols = [c for c in df.columns if c not in INFO_COLS]
    sums = df[rm_cols].sum(axis=1)
    bad_sums = int(((sums - 100.0).abs() > 0.05).sum())

    real_df = df[df["data_type"] == "Real"]
    usable = real_df[real_df["usable_for_training"] == "Yes"]
    check_first = real_df[real_df["usable_for_training"] != "Yes"]["record_id"].tolist()

    return {
        "total_rows": len(df),
        "real_rows": len(real_df),
        "synthetic_rows": int((df["data_type"] == "Synthetic").sum()),
        "material_count": len(mat),
        "rm_columns_match_materials": set(rm_cols) == set(mat["material"]),
        "bad_sum_rows": bad_sums,
        "check_first_ids": check_first,
        "usable_lead": int((usable["system"] == "Lead").sum()),
        "usable_cazn": int((usable["system"] == "Ca-Zn").sum()),
        "missing_crt_in_usable": int((usable["CRT_min_low"].isna() | usable["CRT_min_high"].isna()).sum()),
        "missing_ash_in_usable": int(usable["ash_pct_measured"].isna().sum()),
        "missing_pb_in_usable_lead": int(usable[usable["system"] == "Lead"]["Pb_pct_measured"].isna().sum()),
        "not_allowed_materials_in_usable": int((usable["allowed_materials_only"] != "Yes").sum()),
        "missing_rates": int(mat["rate_per_kg"].isna().sum()),
        "do_not_use_materials": mat[mat["do_not_use"] == "Yes"]["material"].tolist(),
    }


@dataclass
class ValidationRow:
    system: str
    target: str
    model: str
    n_samples: int
    n_groups: int
    mae: float
    median_ae: float


class StabiliserPredictor:
    """Separate Lead and Ca-Zn predictors + constrained candidate generator."""

    def __init__(self, data_path: Path, materials_path: Path) -> None:
        self.data_path = data_path
        self.materials_path = materials_path
        self.df = pd.read_csv(data_path)
        self.mat = pd.read_csv(materials_path)
        self.rm_cols = [c for c in self.df.columns if c not in INFO_COLS]

        self.rates: dict[str, float | None] = {
            r["material"]: (None if pd.isna(r["rate_per_kg"]) else float(r["rate_per_kg"]))
            for _, r in self.mat.iterrows()
        }
        self.pb_frac: dict[str, float] = {
            r["material"]: float(r["pb_fraction"]) for _, r in self.mat.iterrows()
        }
        self.do_not_use: set[str] = set(
            self.mat[self.mat["do_not_use"] == "Yes"]["material"].tolist()
        )
        self.material_meta: dict[str, dict[str, str]] = {
            r["material"]: {
                "role": str(r["role"]).strip() if pd.notna(r["role"]) and str(r["role"]).strip() else "Additive",
                "form": infer_form(str(r["material"])),
            }
            for _, r in self.mat.iterrows()
        }

        self.models: dict[tuple[str, str], Any] = {}
        self.best_model_names: dict[tuple[str, str], str] = {}
        self.validation_rows: list[ValidationRow] = []
        self.app_validation_rows: list[dict[str, Any]] = []
        self.sys_bounds: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._train_all()

    def _train_all(self) -> None:
        real_usable = self.df[
            (self.df["data_type"] == "Real") & (self.df["usable_for_training"] == "Yes")
        ].copy()
        real_usable["CRT_mid"] = (real_usable["CRT_min_low"] + real_usable["CRT_min_high"]) / 2.0

        for system in ("Lead", "Ca-Zn"):
            sub = real_usable[real_usable["system"] == system].copy()
            X_all = sub[self.rm_cols].values.astype(float)
            self.sys_bounds[system] = (X_all.min(axis=0), X_all.max(axis=0))

            for target, col, is_log in (("crt", "CRT_mid", True), ("ash", "ash_pct_measured", False)):
                valid = sub[col].notna()
                if is_log:
                    valid &= sub[col] > 0
                d = sub[valid].copy()
                X = d[self.rm_cols].values.astype(float)
                y_raw = d[col].values.astype(float)
                y_fit = np.log(y_raw) if is_log else y_raw
                groups = d["grade_group"].astype(str).values
                apps = d["applications"].fillna("").astype(str).values

                logo = LeaveOneGroupOut()
                best_name = "MeanBaseline"
                best_mae = float("inf")
                best_preds = np.zeros_like(y_raw)

                for name, est in _candidate_models().items():
                    preds = np.zeros_like(y_raw)
                    for tr_idx, te_idx in logo.split(X, y_fit, groups):
                        from sklearn.base import clone

                        m = clone(est).fit(X[tr_idx], y_fit[tr_idx])
                        p = m.predict(X[te_idx])
                        preds[te_idx] = np.exp(np.clip(p, -5.0, 7.0)) if is_log else p
                    errs = np.abs(preds - y_raw)
                    mae = float(np.mean(errs))
                    med = float(np.median(errs))
                    self.validation_rows.append(
                        ValidationRow(
                            system=system,
                            target=target,
                            model=name,
                            n_samples=len(y_raw),
                            n_groups=len(np.unique(groups)),
                            mae=round(mae, 3),
                            median_ae=round(med, 3),
                        )
                    )
                    if mae < best_mae:
                        best_mae = mae
                        best_name = name
                        best_preds = preds

                # Per-application breakdown for the winning model
                app_buckets: dict[str, list[float]] = {}
                for a_str, err in zip(apps, np.abs(best_preds - y_raw)):
                    for app in [x.strip() for x in a_str.split(";") if x.strip()]:
                        app_buckets.setdefault(app, []).append(float(err))
                for app, errs in sorted(app_buckets.items()):
                    if len(errs) >= 3:
                        self.app_validation_rows.append(
                            {
                                "system": system,
                                "target": target,
                                "model": best_name,
                                "application": app,
                                "n": len(errs),
                                "mae": round(float(np.mean(errs)), 3),
                                "median_ae": round(float(np.median(errs)), 3),
                            }
                        )

                # Fit final best model on all usable real rows for this system/target
                final_est = _candidate_models()[best_name].fit(X, y_fit)
                self.models[(system, target)] = final_est
                self.best_model_names[(system, target)] = best_name

    def calc_pb(self, comp: dict[str, float]) -> float:
        return sum(comp.get(m, 0.0) * self.pb_frac.get(m, 0.0) for m in self.rm_cols)

    def calc_cost(self, comp: dict[str, float]) -> tuple[float, bool]:
        total = 0.0
        partial = False
        for m, pct in comp.items():
            if pct <= 0:
                continue
            rate = self.rates.get(m)
            if rate is None:
                partial = True
            else:
                total += (pct / 100.0) * rate
        return round(total, 2), partial

    def _predict_row(self, system: str, vec: np.ndarray) -> tuple[float, float]:
        x2d = vec.reshape(1, -1)
        log_crt = float(self.models[(system, "crt")].predict(x2d)[0])
        crt = float(np.exp(np.clip(log_crt, -5.0, 7.0)))
        ash = float(self.models[(system, "ash")].predict(x2d)[0])
        return round(crt, 1), round(ash, 2)

    @staticmethod
    def _apps_set(app_str: Any) -> set[str]:
        return {a.strip().lower() for a in str(app_str or "").split(";") if a.strip()}

    def _valid_parents(self, system: str, application: str | None) -> pd.DataFrame:
        p = self.df[
            (self.df["data_type"] == "Real")
            & (self.df["system"] == system)
            & (self.df["allowed_materials_only"] == "Yes")
            & self.df["CRT_min_low"].notna()
            & self.df["CRT_min_high"].notna()
            & self.df["ash_pct_measured"].notna()
        ].copy()
        if system == "Lead":
            p = p[p["Pb_pct_measured"].notna()]
        # Never use a parent containing a do_not_use material
        dnu = [c for c in self.do_not_use if c in p.columns]
        if dnu:
            p = p[(p[dnu] <= 1e-9).all(axis=1)]
        if application:
            q = application.strip().lower()
            matched = p[p["applications"].fillna("").str.lower().str.contains(q, regex=False)]
            if not matched.empty:
                return matched
        return p

    def _normalize_vec(self, system: str, raw_vec: np.ndarray) -> np.ndarray | None:
        lo_b, hi_b = self.sys_bounds[system]
        v = np.clip(raw_vec, 0.0, None)
        for idx, col in enumerate(self.rm_cols):
            if col in self.do_not_use:
                v[idx] = 0.0
            else:
                v[idx] = np.clip(v[idx], lo_b[idx], hi_b[idx])
        s = float(v.sum())
        if s <= 1e-9:
            return None
        v = (v / s) * 100.0
        # Re-check bounds after normalization
        for idx, col in enumerate(self.rm_cols):
            if col in self.do_not_use:
                v[idx] = 0.0
        v = np.round(v, 3)
        # Fix rounding residual on largest component
        diff = round(100.0 - float(v.sum()), 3)
        if abs(diff) > 0:
            v[int(np.argmax(v))] += diff
        return v

    def _build_justification(
        self,
        is_existing: bool,
        system: str,
        application: str,
        crt: float | None,
        ash: float,
        cost: float,
        cost_partial: bool,
        comp: dict[str, float],
        parents_used: list[str],
        crt_min: float,
        crt_max: float,
        outside_ranges: bool = False,
    ) -> str:
        top_ing = [k for k, _ in sorted(comp.items(), key=lambda kv: -kv[1])[:3]]
        roles: list[str] = []
        for k in comp:
            r = self.material_meta.get(k, {}).get("role", "")
            if r and r not in roles:
                roles.append(r.split(".")[0][:60])
        parts: list[str] = []
        if is_existing:
            parts.append(f"Measured CRT {crt:.1f} min for {application} (target {crt_min:g}–{crt_max:g} min).")
        else:
            prefix = "Nearest candidate (outside requested ranges): " if outside_ranges else ""
            parts.append(
                f"{prefix}Predicted CRT {crt:.1f} min (log-CRT {self.best_model_names[(system, 'crt')]}) "
                f"from {', '.join(parents_used)}."
            )
        if top_ing:
            parts.append(f"Main components: {', '.join(top_ing)}.")
        if roles:
            parts.append(f"Roles: {'; '.join(roles[:2])}.")
        parts.append(f"Ash {ash:.1f}%, RM cost Rs {round(cost)}/kg{' (est.)' if cost_partial else ''}.")
        return " ".join(parts)

    def design(
        self,
        system: str,
        crt_min: float,
        crt_max: float,
        ash_min: float | None = None,
        ash_max: float | None = None,
        pb_min: float | None = None,
        pb_max: float | None = None,
        application: str | None = None,
        max_cost: float | None = None,
        n_new: int = 5,
    ) -> dict[str, Any]:
        # 1. Existing real recipes
        real_df = self.df[self.df["data_type"] == "Real"].copy()
        real_df = real_df[real_df["system"] == system]
        existing_out: list[dict[str, Any]] = []
        for _, row in real_df.iterrows():
            if pd.isna(row["CRT_min_low"]) or pd.isna(row["CRT_min_high"]):
                continue
            crt_mid = float((row["CRT_min_low"] + row["CRT_min_high"]) / 2.0)
            if not (crt_min <= crt_mid <= crt_max):
                continue
            ash_val = float(row["ash_pct_measured"]) if pd.notna(row["ash_pct_measured"]) else float(row["ash_pct_estimated"])
            if ash_min is not None and ash_val < ash_min:
                continue
            if ash_max is not None and ash_val > ash_max:
                continue
            pb_val = float(row["Pb_pct_measured"]) if pd.notna(row["Pb_pct_measured"]) else 0.0
            if system == "Lead":
                if pb_min is not None and pb_val < pb_min:
                    continue
                if pb_max is not None and pb_val > pb_max:
                    continue
            if application:
                apps = self._apps_set(row["applications"])
                if application.strip().lower() not in apps and not any(application.strip().lower() in a for a in apps):
                    continue
            comp = {c: round(float(row[c]), 3) for c in self.rm_cols if float(row[c]) > 1e-6}
            cost, cost_partial = self.calc_cost(comp)
            if max_cost is not None and cost > max_cost:
                continue
            app_label = str(row["applications"] or application or "")
            existing_out.append(
                {
                    "id": str(row["parent_grade"]),
                    "status": "existing",
                    "family": system,
                    "application": app_label,
                    "crt": round(crt_mid, 1),
                    "band": 0,
                    "ash": round(ash_val, 2),
                    "pb": round(pb_val, 2),
                    "baseCost": cost,
                    "ingredients": comp,
                    "justification": self._build_justification(
                        True, system, app_label, crt_mid, ash_val, cost, cost_partial, comp, [], crt_min, crt_max
                    ),
                }
            )

        # 2. Generate candidates from valid parents (perturb <=15% or blend 2 sharing application)
        parents = self._valid_parents(system, application)
        if parents.empty:
            return {
                "existing": existing_out,
                "generated": [],
                "outside_ranges": False,
                "note": "No eligible parent recipes found for this system/application.",
            }

        rng = np.random.default_rng(42)
        p_rows = parents.to_dict("records")
        raw_candidates: list[tuple[np.ndarray, list[str], float]] = []

        # Single-parent perturbations (up to +/-15%)
        for pr in p_rows:
            vec = np.array([float(pr[c]) for c in self.rm_cols], dtype=float)
            pb_offset = (float(pr["Pb_pct_measured"]) - float(pr["Pb_pct_calculated"])) if system == "Lead" else 0.0
            nz = vec > 1e-6
            for _ in range(25):
                factors = np.ones_like(vec)
                factors[nz] = rng.uniform(0.85, 1.15, size=int(nz.sum()))
                cand = self._normalize_vec(system, vec * factors)
                if cand is not None:
                    raw_candidates.append((cand, [str(pr["parent_grade"])], pb_offset))

        # Two-parent blends sharing at least one application
        for i in range(len(p_rows)):
            apps_i = self._apps_set(p_rows[i]["applications"])
            vec_i = np.array([float(p_rows[i][c]) for c in self.rm_cols], dtype=float)
            off_i = (float(p_rows[i]["Pb_pct_measured"]) - float(p_rows[i]["Pb_pct_calculated"])) if system == "Lead" else 0.0
            for j in range(i + 1, len(p_rows)):
                apps_j = self._apps_set(p_rows[j]["applications"])
                if apps_i and apps_j and not (apps_i & apps_j):
                    continue
                vec_j = np.array([float(p_rows[j][c]) for c in self.rm_cols], dtype=float)
                off_j = (float(p_rows[j]["Pb_pct_measured"]) - float(p_rows[j]["Pb_pct_calculated"])) if system == "Lead" else 0.0
                for w in (0.25, 0.5, 0.75):
                    cand = self._normalize_vec(system, w * vec_i + (1.0 - w) * vec_j)
                    if cand is not None:
                        raw_candidates.append(
                            (cand, [str(p_rows[i]["parent_grade"]), str(p_rows[j]["parent_grade"])], w * off_i + (1.0 - w) * off_j)
                        )

        # Evaluate, deduplicate, and score
        evaluated: list[dict[str, Any]] = []
        seen_sigs: set[tuple[tuple[str, float], ...]] = set()
        crt_mid_target = (crt_min + crt_max) / 2.0
        crt_span = max(1.0, (crt_max - crt_min) / 2.0)

        for vec, p_names, pb_off in raw_candidates:
            comp = {c: round(float(vec[k]), 2) for k, c in enumerate(self.rm_cols) if vec[k] > 0.05}
            if not comp:
                continue
            # Ensure exact sum 100 after rounding to 2 decimals
            diff = round(100.0 - sum(comp.values()), 2)
            if abs(diff) > 0:
                top_k = max(comp, key=lambda k: comp[k])
                comp[top_k] = round(comp[top_k] + diff, 2)
            sig = tuple(sorted(comp.items()))
            if sig in seen_sigs:
                continue
            seen_sigs.add(sig)

            crt_pred, ash_pred = self._predict_row(system, vec)
            pb_pred = round(self.calc_pb(comp) + pb_off, 2) if system == "Lead" else 0.0
            cost, cost_partial = self.calc_cost(comp)

            in_crt = crt_min <= crt_pred <= crt_max
            in_ash = (ash_min is None or ash_pred >= ash_min) and (ash_max is None or ash_pred <= ash_max)
            in_pb = system != "Lead" or ((pb_min is None or pb_pred >= pb_min) and (pb_max is None or pb_pred <= pb_max))
            in_cost = max_cost is None or cost <= max_cost
            in_all = in_crt and in_ash and in_pb and in_cost

            penalty = abs(crt_pred - crt_mid_target) / crt_span
            if ash_min is not None and ash_pred < ash_min:
                penalty += (ash_min - ash_pred) / 5.0
            if ash_max is not None and ash_pred > ash_max:
                penalty += (ash_pred - ash_max) / 5.0
            if system == "Lead":
                if pb_min is not None and pb_pred < pb_min:
                    penalty += (pb_min - pb_pred) / 5.0
                if pb_max is not None and pb_pred > pb_max:
                    penalty += (pb_pred - pb_max) / 5.0
            if max_cost is not None and cost > max_cost:
                penalty += (cost - max_cost) / 20.0

            evaluated.append(
                {
                    "vec": vec,
                    "comp": comp,
                    "parents": p_names,
                    "crt": crt_pred,
                    "ash": ash_pred,
                    "pb": pb_pred,
                    "cost": cost,
                    "cost_partial": cost_partial,
                    "in_all": in_all,
                    "penalty": penalty,
                }
            )

        in_range = [e for e in evaluated if e["in_all"]]
        in_range.sort(key=lambda e: (e["penalty"], e["cost"]))
        outside_ranges = False
        note = ""
        chosen = in_range[:n_new]

        if not chosen and evaluated:
            outside_ranges = True
            evaluated.sort(key=lambda e: (e["penalty"], e["cost"]))
            chosen = evaluated[:n_new]
            note = "No candidate met all target ranges; showing nearest predicted recipes (outside ranges)."

        mae_band = next(
            (r.mae for r in self.validation_rows if r.system == system and r.target == "crt" and r.model == self.best_model_names[(system, "crt")]),
            2.0,
        )
        band = round(mae_band, 1)

        generated_out: list[dict[str, Any]] = []
        for e in chosen:
            app_str = application or "General"
            generated_out.append(
                {
                    "status": "generated",
                    "family": system,
                    "application": app_str,
                    "crt": e["crt"],
                    "band": band,
                    "ash": e["ash"],
                    "pb": e["pb"],
                    "baseCost": e["cost"],
                    "closest": " + ".join(e["parents"]),
                    "outside_ranges": outside_ranges,
                    "ingredients": e["comp"],
                    "justification": self._build_justification(
                        False, system, app_str, e["crt"], e["ash"], e["cost"], e["cost_partial"],
                        e["comp"], e["parents"], crt_min, crt_max, outside_ranges=outside_ranges
                    ),
                }
            )

        return {
            "existing": existing_out[:10],
            "generated": generated_out,
            "outside_ranges": outside_ranges,
            "note": note,
        }
