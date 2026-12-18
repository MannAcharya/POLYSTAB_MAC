"""
03_improved_forward_model.py
============================
Drop-in next step after 01_data_prep.py (put it in the same notebooks/ folder).

What is new vs 02_forward_model_training.py
  1. Target variants   : raw CRT  vs  log(CRT)   (log stops the 60-140 min cable recipes dominating Ca-Zn)
  2. Ca-Zn "split"     : separate treatment of Cable (Is_Cable=1) and non-cable recipes
  3. Ensemble          : average of ExtraTrees + GaussianProcess + PLS
  4. Honest validation : repeated 5-fold CV (many different splits), metrics averaged over repeats.
                         Nothing is tuned on the numbers you report, and ALL models are printed,
                         so you can see how much the "best" one benefits from selection luck.
  5. Better metrics    : MAE, R2, within +-2 min (absolute), within +-15 % (relative),
                         and for Ca-Zn the results split into Cable / non-cable.
  6. Engineered features: 'eng' set adds Stoich*Lubricant, Stoich^2, Zn/Ca ratio ... (compared with 'base')
  7. --extra           : add any extra numeric columns you put into real_*.csv
                         (e.g. Plasticizer_phr, Dosage_phr, Zn_Ca_ratio, Hydrotalcite_pct ...)
  Synthetic data is NOT used for fitting (its labels are parent averages and added nothing).

Run:
    python notebooks/03_improved_forward_model.py
    python notebooks/03_improved_forward_model.py --family lead --repeats 20
    python notebooks/03_improved_forward_model.py --extra Plasticizer_phr,Dosage_phr
Outputs -> results/improved_results.csv, results/improved_loo_predictions_<fam>.csv,
           results/improved_pred_vs_actual_<fam>.png, results/saved_models/improved_forward_<fam>.pkl
"""
import argparse
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.base import BaseEstimator, RegressorMixin, clone
from sklearn.compose import TransformedTargetRegressor
from sklearn.cross_decomposition import PLSRegression
from sklearn.ensemble import ExtraTreesRegressor, GradientBoostingRegressor, RandomForestRegressor
from sklearn.gaussian_process import GaussianProcessRegressor
from sklearn.gaussian_process.kernels import ConstantKernel, RBF, WhiteKernel
from sklearn.linear_model import RidgeCV
from sklearn.model_selection import KFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore")

BASE_DIR = Path(__file__).resolve().parent.parent
PROC = BASE_DIR / "data" / "processed"
RESULTS = BASE_DIR / "results"
MODELS = RESULTS / "saved_models"
for d in (RESULTS, MODELS):
    d.mkdir(parents=True, exist_ok=True)

FEATURES = {
    "lead": ["Pb_as_PbO_pct", "Ash_pct", "Acid_stoich_ratio", "Lubricant_pct", "CaCO3_pct"],
    "cazn": ["Ash_pct", "Zn_pct", "Ca_pct", "Acid_stoich_ratio", "Lubricant_pct", "CaCO3_pct",
             "Is_Cable", "Is_Window"],
}
TOL_ABS = 2.0     # minutes
TOL_REL = 0.15    # 15 %


# ═══════════════════════════════════════════════════════════════════
# helper estimators
# ═══════════════════════════════════════════════════════════════════
class AvgEnsemble(BaseEstimator, RegressorMixin):
    """plain average of several regressors (works with pipelines that return 2-D output)."""

    def __init__(self, estimators=None):
        self.estimators = estimators

    def fit(self, X, y):
        self.fitted_ = [clone(e).fit(X, y) for e in self.estimators]
        return self

    def predict(self, X):
        return np.mean([np.ravel(m.predict(X)) for m in self.fitted_], axis=0)


class SplitCable(BaseEstimator, RegressorMixin):
    """Ca-Zn only. Non-cable rows -> `base` model. Cable rows -> mean of the cable training targets
    (with ~6 cable recipes nothing more complex is defensible).  Expects y already transformed (log)."""

    def __init__(self, base=None, cable_idx=0):
        self.base = base
        self.cable_idx = cable_idx

    def fit(self, X, y):
        X, y = np.asarray(X), np.ravel(y)
        cab = X[:, self.cable_idx] > 0.5
        self.has_cable_ = cab.sum() > 0
        self.cable_mean_ = y[cab].mean() if self.has_cable_ else None
        use = ~cab if (self.has_cable_ and (~cab).sum() >= 5) else np.ones(len(y), bool)
        self.model_ = clone(self.base).fit(X[use], y[use])
        return self

    def predict(self, X):
        X = np.asarray(X)
        p = np.ravel(self.model_.predict(X))
        if self.has_cable_:
            cab = X[:, self.cable_idx] > 0.5
            p = np.where(cab, self.cable_mean_, p)
        return p


# ═══════════════════════════════════════════════════════════════════
# model zoo
# ═══════════════════════════════════════════════════════════════════
def base_models(n_feat):
    et = ExtraTreesRegressor(n_estimators=400, min_samples_leaf=2, random_state=42, n_jobs=-1)
    gp = make_pipeline(StandardScaler(), GaussianProcessRegressor(
        kernel=ConstantKernel(1.0) * RBF(length_scale=np.ones(n_feat) * 3.0, length_scale_bounds=(0.3, 100.0))
        + WhiteKernel(0.1), normalize_y=True, n_restarts_optimizer=2, random_state=42))
    pls = make_pipeline(StandardScaler(), PLSRegression(n_components=min(2, n_feat)))
    return {
        "Ridge": make_pipeline(StandardScaler(), RidgeCV(alphas=np.logspace(-2, 3, 30))),
        "PLS": pls,
        "GaussianProcess": gp,
        "RandomForest": RandomForestRegressor(n_estimators=400, min_samples_leaf=2, random_state=42, n_jobs=-1),
        "GradientBoosting": GradientBoostingRegressor(n_estimators=200, max_depth=3, learning_rate=0.05,
                                                      subsample=0.8, min_samples_leaf=2, random_state=42),
        "ExtraTrees": et,
        "Ensemble(ET+GP+PLS)": AvgEnsemble([et, gp, pls]),
    }


def logged(m):
    return TransformedTargetRegressor(regressor=m, func=np.log, inverse_func=np.exp, check_inverse=False)


def build_all(fam, feats):
    out = {}
    for name, m in base_models(len(feats)).items():
        out[f"{name} | raw"] = clone(m)
        out[f"{name} | log"] = logged(clone(m))
        if fam == "cazn":
            out[f"{name} | log+split"] = logged(SplitCable(base=clone(m), cable_idx=feats.index("Is_Cable")))
    return out


# ═══════════════════════════════════════════════════════════════════
# validation
# ═══════════════════════════════════════════════════════════════════
def cv_predict(model, X, y, repeats, seed=0):
    """repeated 5-fold out-of-fold predictions -> array (repeats, n)."""
    P = np.zeros((repeats, len(y)))
    for r in range(repeats):
        for tr, te in KFold(5, shuffle=True, random_state=seed + r).split(X):
            m = clone(model).fit(X[tr], y[tr])
            P[r, te] = np.ravel(m.predict(X[te]))
    return P


def score(y, P, mask=None):
    """metrics averaged over the repeats (each repeat scored separately)."""
    if mask is not None:
        y, P = y[mask], P[:, mask]
    if len(y) == 0:
        return {}
    rows = []
    for p in P:
        e = p - y
        rows.append([np.mean(np.abs(e)),
                     1 - np.sum(e ** 2) / np.sum((y - y.mean()) ** 2) if len(y) > 1 else np.nan,
                     np.mean(np.abs(e) <= TOL_ABS) * 100,
                     np.mean(np.abs(e) / y <= TOL_REL) * 100])
    a = np.nanmean(rows, axis=0)
    return {"MAE": a[0], "R2": a[1], f"within_{TOL_ABS:g}min_%": a[2], f"within_{int(TOL_REL*100)}pct_%": a[3]}


# ═══════════════════════════════════════════════════════════════════
def engineer(df, fam):
    """physically motivated extra columns built only from the existing features."""
    e = {}
    eps = 1e-6
    e["Stoich_x_Lub"] = df["Acid_stoich_ratio"] * df["Lubricant_pct"]
    e["Stoich_sq"] = df["Acid_stoich_ratio"] ** 2
    e["Lub_plus_CaCO3"] = df["Lubricant_pct"] + df["CaCO3_pct"]
    if fam == "lead":
        e["Pb_per_Ash"] = df["Pb_as_PbO_pct"] / (df["Ash_pct"] + 1.0)
    else:
        e["Zn_Ca_ratio"] = df["Zn_pct"] / (df["Ca_pct"] + eps)
        e["Zn_plus_Ca"] = df["Zn_pct"] + df["Ca_pct"]
        e["Stoich_x_Cable"] = df["Acid_stoich_ratio"] * df["Is_Cable"]
    for k, v in e.items():
        df[k] = v
    return list(e)


def run(fam, repeats, extra):
    from sklearn.dummy import DummyRegressor
    df = pd.read_csv(PROC / f"real_{fam}.csv").dropna(subset=["CRT"]).reset_index(drop=True)
    eng = engineer(df, fam)
    ex = [c for c in extra if c in df.columns]
    miss = [c for c in extra if c not in df.columns]
    if miss:
        print(f"  (extra columns not found in real_{fam}.csv, ignored: {miss})")
    base_f = FEATURES[fam] + ex
    fsets = {"base": base_f, "eng": base_f + eng}
    y, names = df["CRT"].values.astype(float), df["Product"].values
    cable = (df["Is_Cable"].values > 0.5) if fam == "cazn" else None

    print("=" * 78)
    print(f"  {fam.upper()}   {len(df)} recipes, CRT {y.min():.0f}-{y.max():.0f} min, {repeats} x 5-fold CV")
    print(f"  feature sets: base={len(fsets['base'])} cols, eng={len(fsets['eng'])} cols")
    print("=" * 78)

    rows, preds, models, Xs = [], {}, {}, {}
    P0 = cv_predict(DummyRegressor(), df[base_f].values, y, repeats)
    rows.append({"Family": fam, "Model": "Mean (baseline)", "Subset": "all", **score(y, P0)})
    if fam == "cazn":
        rows.append({"Family": fam, "Model": "Mean (baseline)", "Subset": "non-cable", **score(y, P0, ~cable)})
        rows.append({"Family": fam, "Model": "Mean (baseline)", "Subset": "cable", **score(y, P0, cable)})
    for fs, feats in fsets.items():
        X = df[feats].values.astype(float)
        for name, m in build_all(fam, feats).items():
            key = f"{name} [{fs}]"
            P = cv_predict(m, X, y, repeats)
            preds[key], models[key], Xs[key] = P, m, (X, feats)
            rows.append({"Family": fam, "Model": key, "Subset": "all", **score(y, P)})
            if fam == "cazn":
                rows.append({"Family": fam, "Model": key, "Subset": "non-cable", **score(y, P, ~cable)})
                rows.append({"Family": fam, "Model": key, "Subset": "cable", **score(y, P, cable)})
    res = pd.DataFrame(rows).round(3)

    pd.set_option("display.width", 200)
    head = f"within_{int(TOL_REL*100)}pct_%" if fam == "cazn" else f"within_{TOL_ABS:g}min_%"
    for sub in res.Subset.unique():
        print(f"\n  --- subset: {sub} (top 12 by {head}) ---")
        print(res[res.Subset == sub].drop(columns=["Family", "Subset"])
              .sort_values([head, "MAE"], ascending=[False, True]).head(12).to_string(index=False))

    allr = res[(res.Subset == "all") & (res.Model != "Mean (baseline)")].sort_values([head, "MAE"], ascending=[False, True])
    best, base = allr.iloc[0], res[(res.Subset == "all") & (res.Model == "Mean (baseline)")].iloc[0]
    med = allr[["MAE", "R2", head]].median()
    print(f"\n  Baseline MAE {base.MAE:.2f}")
    print(f"  BEST   : {best.Model}  MAE {best.MAE:.2f}  R2 {best.R2:.2f}  {head} {best[head]:.0f}")
    print(f"  MEDIAN of all variants (honest level): MAE {med.MAE:.2f}  R2 {med.R2:.2f}  {head} {med[head]:.0f}")
    print("  The best of ~40 variants is optimistically biased - trust the gap between best and median.")

    X, feats = Xs[best.Model]
    p = preds[best.Model].mean(axis=0)
    out = pd.DataFrame({"Product": names, "CRT_actual": y, "CRT_cv_pred": p.round(2),
                        "abs_err": np.abs(p - y).round(2), "rel_err_%": (np.abs(p - y) / y * 100).round(1)})
    out.to_csv(RESULTS / f"improved_loo_predictions_{fam}.csv", index=False)
    print("\n  Worst 6 recipes (look at what they have in common - that is your missing variable):")
    print(out.sort_values("rel_err_%", ascending=False).head(6).to_string(index=False))

    final = clone(models[best.Model]).fit(X, y)
    joblib.dump({"model": final, "features": feats, "family": fam, "model_name": best.Model,
                 "cv_MAE": float(best.MAE), "n_train": len(df)}, MODELS / f"improved_forward_{fam}.pkl")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(5.5, 5.5))
    ax.scatter(y, p, s=28)
    lim = [min(y.min(), p.min()) * 0.9, max(y.max(), p.max()) * 1.1]
    ax.plot(lim, lim, "--", color="grey")
    ax.set_xlabel("Actual CRT (min)")
    ax.set_ylabel("Predicted CRT (min, CV)")
    ax.set_title(f"{fam.upper()} - {best.Model}\nMAE {best.MAE:.2f} min, R2 {best.R2:.2f}", fontsize=9)
    if fam == "cazn":
        ax.set_xscale("log"); ax.set_yscale("log")
    fig.tight_layout()
    fig.savefig(RESULTS / f"improved_pred_vs_actual_{fam}.png", dpi=140)
    plt.close(fig)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--family", choices=["lead", "cazn", "both"], default="both")
    ap.add_argument("--repeats", type=int, default=10, help="number of repeated 5-fold CV runs")
    ap.add_argument("--extra", default="", help="comma-separated extra feature columns present in real_*.csv")
    a = ap.parse_args()
    extra = [c.strip() for c in a.extra.split(",") if c.strip()]
    fams = ["lead", "cazn"] if a.family == "both" else [a.family]
    out = pd.concat([run(f, a.repeats, extra) for f in fams])
    out.to_csv(RESULTS / "improved_results.csv", index=False)
    print(f"\n  Saved -> {RESULTS / 'improved_results.csv'}")


if __name__ == "__main__":
    main()