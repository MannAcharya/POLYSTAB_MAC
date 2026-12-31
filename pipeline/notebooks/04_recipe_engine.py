"""
04_recipe_engine.py   -   BACKEND of the recipe software
=========================================================
Input  : family (lead / cazn), target CRT range, optional application + constraints
Output : 1) EXISTING real recipes that already meet the target   (measured CRT, no prediction error)
         2) NEW candidate recipes that should meet it            (predicted CRT +- uncertainty, lab test needed)

How it works
  lookup   : filters data/processed/real_<fam>.csv  (measured recipes)
  generate : takes the mass-balance synthetic recipes (chemically valid), predicts CRT with the forward
             model (ExtraTrees + GaussianProcess + GradientBoosting, trained on REAL recipes only),
             keeps those inside the target, rejects clones of real recipes and wild extrapolations,
             ranks by closeness to target then cost (Rs/kg from the Prices sheet), keeps a diverse top-N.
  Ca-Zn CABLE: no prediction is made (only 6 labelled cable recipes - model is no better than the mean).
               Existing cable recipes can still be looked up.

Needs (created by 01_data_prep.py):  data/processed/real_*.csv, synthetic_*.csv,  data/raw/Simplified_ML_Project_v3.xlsx

CLI examples
  python notebooks/04_recipe_engine.py --family lead --crt 30 32 --application Pipe --top 5
  python notebooks/04_recipe_engine.py --family lead --crt 30 32 --constraint Ash_pct 35 42 --constraint Cost_INR_per_kg - 190
  python notebooks/04_recipe_engine.py --family cazn --crt 12 14 --application Pipe --json
From Python
  from importlib import import_module
  eng = import_module("04_recipe_engine").RecipeEngine("lead")
  result = eng.design(crt_range=(30, 32), application="Pipe", n_new=5)
"""
import argparse
import json
import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesRegressor, GradientBoostingRegressor
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, RBF, WhiteKernel
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mass_balance_synthesis as mbs  # noqa: E402

BASE_DIR = HERE.parent
PROC = BASE_DIR / "data" / "processed"
XLSX = BASE_DIR / "data" / "raw" / "Simplified_ML_Project_v3.xlsx"
RESULTS = BASE_DIR / "results"

CFG = {
    "lead": dict(features=["Pb_as_PbO_pct", "Ash_pct", "Acid_stoich_ratio", "Lubricant_pct", "CaCO3_pct"],
                 cols=mbs.LEAD_COLS, labels=[l for l, _, _ in mbs.LEAD_MATERIALS]),
    # Ca-Zn: Acid_stoich_ratio is 0 for 22/23 labelled recipes (no information) -> not used.
    # Is_Cable is not a feature: cable is handled outside the model.
    "cazn": dict(features=["Ash_pct", "Zn_pct", "Ca_pct", "Lubricant_pct", "CaCO3_pct", "Is_Window"],
                 cols=mbs.CAZN_COLS, labels=[l for l, _, _ in mbs.CAZN_MATERIALS]),
}


def _models(n_feat):
    return {
        "ET": ExtraTreesRegressor(n_estimators=300, min_samples_leaf=2, random_state=42, n_jobs=-1),
        "GP": make_pipeline(StandardScaler(), GaussianProcessRegressor(
            kernel=ConstantKernel(1.0) * RBF(np.ones(n_feat) * 3.0, (0.3, 100.0)) + WhiteKernel(0.1),
            normalize_y=True, n_restarts_optimizer=1, random_state=42)),
        "GB": GradientBoostingRegressor(n_estimators=200, max_depth=3, learning_rate=0.05, subsample=0.8,
                                        min_samples_leaf=2, random_state=42),
    }


class Forward:
    """ensemble forward model: recipe features -> CRT (mean of 3 models, spread = disagreement)."""

    def __init__(self, n_feat, log_target=False):
        self.n_feat = n_feat
        self.log_target = log_target

    def fit(self, X, y):
        yt = np.log(np.clip(y, 1e-3, None)) if self.log_target else y
        self.m = {k: v.fit(X, yt) for k, v in _models(self.n_feat).items()}
        return self

    def predict(self, X):
        P = np.column_stack([np.ravel(m.predict(X)) for m in self.m.values()])
        if self.log_target:
            P = np.exp(np.clip(P, -5.0, 7.0))
        return P.mean(axis=1), P.std(axis=1)


RESTRICTED_SYN_COLS = ("CaStearate_Premium", "Z_1250", "Ceto_Stearyl_Alcohol", "C8_Hydrotalcite", "ZnO_WhiteSeal")


class RecipeEngine:
    def __init__(self, family, verbose=True):
        assert family in CFG
        self.fam, self.cfg = family, CFG[family]
        self.feats, self.cols = self.cfg["features"], self.cfg["cols"]
        real = pd.read_csv(PROC / f"real_{family}.csv")
        syn = pd.read_csv(PROC / f"synthetic_{family}.csv")
        for d in (real, syn):
            for c in self.cols:
                if c not in d:
                    d[c] = 0.0
        if family == "cazn":
            real["Is_Cable"] = real.get("Is_Cable", 0)
            syn["Is_Cable"] = syn["Is_Cable"] if "Is_Cable" in syn else 0
        # cost (Rs/kg) from the Prices sheet; estimated prices where the sheet is empty
        tbl = mbs.load_price_table(XLSX, self.cfg["labels"])
        self.real = mbs.add_costs(real, self.cols, tbl)
        self.syn = mbs.add_costs(syn, self.cols, tbl)

        # model pool: non-cable only for Ca-Zn
        self.is_cable = (self.real["Is_Cable"] > 0.5).values if family == "cazn" else np.zeros(len(self.real), bool)
        lab = self.real["CRT"].notna().values & ~self.is_cable
        self.Xtr = self.real.loc[lab, self.feats].values.astype(float)
        self.ytr = self.real.loc[lab, "CRT"].values.astype(float)
        self.log_target = family == "cazn"
        self.model = Forward(len(self.feats), log_target=self.log_target).fit(self.Xtr, self.ytr)

        # honest error of the forward model (leave-one-out on the real recipes)
        pred = np.zeros(len(self.ytr))
        for i in range(len(self.ytr)):
            tr = np.arange(len(self.ytr)) != i
            pred[i] = Forward(len(self.feats), log_target=self.log_target).fit(self.Xtr[tr], self.ytr[tr]).predict(self.Xtr[i:i + 1])[0][0]
        self.cv_mae = float(np.mean(np.abs(pred - self.ytr)))
        self.cv_r2 = float(1 - np.sum((pred - self.ytr) ** 2) / np.sum((self.ytr - self.ytr.mean()) ** 2))

        # reference space for 'is it a clone of a real recipe?' / 'is it an extrapolation?'
        ref = self.real.loc[~self.is_cable, self.feats].values.astype(float)
        self.mu, self.sd = ref.mean(0), ref.std(0) + 1e-9
        Z = (ref - self.mu) / self.sd
        D = np.linalg.norm(Z[:, None] - Z[None], axis=2) + np.eye(len(Z)) * 1e9
        self.ref_names = self.real.loc[~self.is_cable, "Product"].values
        self.ref_Z = Z
        self.near_clone = 0.15                     # closer than this = same recipe in practice
        self.far_limit = float(np.percentile(D.min(1), 90) * 1.5)   # further than this = extrapolation
        if verbose:
            print(f"[{family}] forward model trained on {len(self.ytr)} real recipes | "
                  f"cross-validated MAE {self.cv_mae:.2f} min, R2 {self.cv_r2:.2f}")

    # ------------------------------------------------------------------ helpers
    def _recipe(self, row):
        r = {c: round(float(row[c]), 2) for c in self.cols if row[c] > 1e-9}
        return dict(sorted(r.items(), key=lambda kv: -kv[1]))

    @staticmethod
    def _bounds(constraints):
        out = {}
        for k, v in (constraints or {}).items():
            lo, hi = (v if len(v) == 2 else (None, None))
            out[k] = (None if lo in (None, "-", "") else float(lo), None if hi in (None, "-", "") else float(hi))
        return out

    def _ok(self, df, bounds):
        m = np.ones(len(df), bool)
        for k, (lo, hi) in bounds.items():
            if k not in df:
                raise KeyError(f"unknown constraint '{k}'. Use one of {self.feats + ['Cost_INR_per_kg']}")
            if lo is not None:
                m &= (df[k] >= lo).values
            if hi is not None:
                m &= (df[k] <= hi).values
        return m

    @staticmethod
    def _app(series, application):
        if not application:
            return np.ones(len(series), bool)
        return series.fillna("").str.contains(application, case=False, regex=False).values

    # ------------------------------------------------------------------ 1. existing recipes
    def lookup(self, crt_range, application=None, constraints=None, top=5):
        lo, hi = crt_range
        r = self.real
        m = r["CRT"].between(lo, hi).values & self._app(r["Application"], application)
        m &= self._ok(r, self._bounds(constraints))
        hit = r[m].copy()
        centre = (lo + hi) / 2
        hit["_d"] = (hit["CRT"] - centre).abs()
        hit = hit.sort_values(["_d", "Cost_INR_per_kg"]).head(top)
        return [{"status": "EXISTING (measured)", "product": x.Product, "application": x.Application,
                 "CRT_measured": x.CRT_text, "cost_INR_per_kg": round(float(x.Cost_INR_per_kg), 1),
                 **{f: round(float(getattr(x, f)), 2) for f in self.feats if f in r},
                 "recipe_kg_per_100": self._recipe(x._asdict() if hasattr(x, "_asdict") else x)}
                for x in hit.itertuples(index=False)] if len(hit) else []

    # ------------------------------------------------------------------ 2. new recipes
    def generate(self, crt_range, application=None, constraints=None, n=5, sort="target"):
        lo, hi = crt_range
        if self.fam == "cazn" and (hi >= 40 or (application and "cable" in application.lower())):
            return [], "Cable CRT cannot be predicted: only 6 labelled cable recipes (model is no better than the mean)."
        s = self.syn
        pool = s[(s["Is_Cable"] < 0.5) if self.fam == "cazn" else np.ones(len(s), bool)].copy()
        note = ""
        if application:
            m = self._app(pool["Est_Application"], application)
            if m.sum() >= 20:
                pool = pool[m]
            else:
                note = f"few synthetic recipes tagged '{application}' - application filter not applied. "
        pool = pool[self._ok(pool, self._bounds(constraints))].copy()
        if pool.empty:
            return [], note + "no synthetic recipe satisfies the constraints."
        clean_mask = np.ones(len(pool), bool)
        for col in RESTRICTED_SYN_COLS:
            if col in pool:
                clean_mask &= (pool[col] <= 1e-6).values
        if clean_mask.any():
            pool = pool[clean_mask].copy()
        mu, spread = self.model.predict(pool[self.feats].values.astype(float))
        pool["Pred_CRT"] = mu
        pool["Unc"] = np.sqrt(self.cv_mae ** 2 + spread ** 2)
        Z = (pool[self.feats].values.astype(float) - self.mu) / self.sd
        D = np.linalg.norm(Z[:, None] - self.ref_Z[None], axis=2)
        pool["NN_dist"], pool["NN_real"] = D.min(1), self.ref_names[D.argmin(1)]
        keep = pool["Pred_CRT"].between(lo, hi) & (pool["NN_dist"] > self.near_clone) & (pool["NN_dist"] < self.far_limit)
        c = pool[keep].copy()
        if c.empty:
            near = pool[(pool["NN_dist"] > self.near_clone) & (pool["NN_dist"] < self.far_limit * 1.5)].copy()
            if near.empty:
                return [], note + "no new recipe predicted inside the target that stays close to known chemistry."
            c = near
            note += f"no candidate landed strictly inside {lo:g}–{hi:g} min; showing closest predicted candidates. "
        centre = (lo + hi) / 2
        c["_d"] = (c["Pred_CRT"] - centre).abs()
        c = c.sort_values(["_d", "Cost_INR_per_kg"] if sort == "target" else ["Cost_INR_per_kg", "_d"])
        # diverse top-n (skip near-duplicates of already chosen ones)
        chosen, Zc = [], (c[self.feats].values.astype(float) - self.mu) / self.sd
        for i in range(len(c)):
            if all(np.linalg.norm(Zc[i] - Zc[j]) > 0.4 for j in chosen):
                chosen.append(i)
            if len(chosen) == n:
                break
        out = []
        for i in chosen:
            x = c.iloc[i]
            out.append({"status": "NEW (predicted - confirm in lab)", "CRT_predicted": round(float(x.Pred_CRT), 1),
                        "CRT_band": [round(float(x.Pred_CRT - x.Unc), 1), round(float(x.Pred_CRT + x.Unc), 1)],
                        "cost_INR_per_kg": round(float(x.Cost_INR_per_kg), 1),
                        "estimated_price_share_%": round(float(x.Estimated_price_share_pct), 0),
                        **{f: round(float(x[f]), 2) for f in self.feats},
                        "closest_real_recipe": x.NN_real, "distance_to_real": round(float(x.NN_dist), 2),
                        "parents": x.Parents, "recipe_kg_per_100": self._recipe(x)})
        return out, note

    # ------------------------------------------------------------------ main entry
    def design(self, crt_range, application=None, constraints=None, n_new=5, n_existing=5, sort="target"):
        existing = self.lookup(crt_range, application, constraints, n_existing)
        new, note = self.generate(crt_range, application, constraints, n_new, sort)
        return {"family": self.fam, "target_CRT": list(crt_range), "application": application,
                "constraints": constraints or {}, "existing": existing, "new": new, "note": note,
                "model_info": {"trained_on": len(self.ytr), "cv_MAE_min": round(self.cv_mae, 2),
                               "cv_R2": round(self.cv_r2, 2)}}


# ═══════════════════════════════════════════════════════════════════
def show(res):
    print("\n" + "=" * 78)
    print(f"  {res['family'].upper()}  target CRT {res['target_CRT'][0]}-{res['target_CRT'][1]} min"
          f"   application: {res['application'] or 'any'}   constraints: {res['constraints'] or 'none'}")
    print("=" * 78)
    print(f"\n  EXISTING recipes meeting the target: {len(res['existing'])}")
    for r in res["existing"]:
        print(f"   - {r['product']:<18} {r['application']:<22} CRT {r['CRT_measured']:<12} Rs {r['cost_INR_per_kg']}/kg")
    print(f"\n  NEW candidate recipes: {len(res['new'])}   (model MAE ~{res['model_info']['cv_MAE_min']} min - lab test needed)")
    for i, r in enumerate(res["new"], 1):
        print(f"   {i}. predicted CRT {r['CRT_predicted']} (band {r['CRT_band'][0]}-{r['CRT_band'][1]})  "
              f"Rs {r['cost_INR_per_kg']}/kg   closest real: {r['closest_real_recipe']} (dist {r['distance_to_real']})")
        print("      " + ", ".join(f"{k} {v}" for k, v in list(r["recipe_kg_per_100"].items())[:10]))
    if res["note"]:
        print(f"\n  NOTE: {res['note']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--family", choices=["lead", "cazn"], required=True)
    ap.add_argument("--crt", nargs=2, type=float, required=True, metavar=("MIN", "MAX"))
    ap.add_argument("--application", default=None)
    ap.add_argument("--constraint", nargs=3, action="append", metavar=("FEATURE", "MIN", "MAX"),
                    help="use '-' for no bound, e.g. --constraint Ash_pct 35 42  or  --constraint Cost_INR_per_kg - 190")
    ap.add_argument("--top", type=int, default=5)
    ap.add_argument("--sort", choices=["target", "cost"], default="target")
    ap.add_argument("--json", action="store_true", help="print JSON (for an API / front end)")
    ap.add_argument("--out", default=None, help="save new recipes to this CSV")
    a = ap.parse_args()
    cons = {k: (lo, hi) for k, lo, hi in (a.constraint or [])}
    eng = RecipeEngine(a.family, verbose=not a.json)
    res = eng.design(tuple(a.crt), a.application, cons, a.top, a.top, a.sort)
    if a.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        show(res)
    if a.out and res["new"]:
        RESULTS.mkdir(exist_ok=True)
        flat = [{**{k: v for k, v in r.items() if k != "recipe_kg_per_100"}, **r["recipe_kg_per_100"]} for r in res["new"]]
        pd.DataFrame(flat).to_csv(a.out, index=False)
        print(f"\n  saved -> {a.out}")


if __name__ == "__main__":
    main()
