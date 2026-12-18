"""
01_data_prep.py
===============
STEP 1 - build the model-ready tables from the workbook + the mass-balance script.

Creates
  data/synthetic/...                       (via mass_balance_synthesis.py, only if missing / --regen)
  data/processed/real_lead.csv   real_cazn.csv        one row per DISTINCT real recipe
  data/processed/synthetic_lead.csv synthetic_cazn.csv  synthetic recipes, same feature columns

Features are few and chemically meaningful (so ~25 real recipes do not overfit):
  Lead : Pb_as_PbO_pct, Ash_pct, Acid_stoich_ratio, Lubricant_pct, CaCO3_pct
  Ca-Zn: Ash_pct, Zn_pct, Ca_pct, Acid_stoich_ratio, Lubricant_pct, CaCO3_pct, Is_Cable, Is_Window
Target: CRT (min) = midpoint of the sheet's CRT range.  OHS / Fusion / Rheo have NO data yet.

Run:
    python notebooks/01_data_prep.py [--regen] [--n 3000]
"""
import argparse
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mass_balance_synthesis as mbs  # noqa: E402

BASE_DIR = HERE.parent
XLSX = BASE_DIR / "data" / "raw" / "Simplified_ML_Project_v3.xlsx"
SYN_DIR = BASE_DIR / "data" / "synthetic"
OUT_DIR = BASE_DIR / "data" / "processed"

LUB = re.compile(r"wax|stearic|stearate|oil|alcohol|glycol|paraffin|stearyl|GTS|PETS", re.I)

FAMILIES = {
    "lead": dict(cols=mbs.LEAD_COLS, species=mbs.LEAD_MATERIAL_SPECIES, reactive=("PbO", "CaOH2"),
                 features=["Pb_as_PbO_pct", "Ash_pct", "Acid_stoich_ratio", "Lubricant_pct", "CaCO3_pct"]),
    "cazn": dict(cols=mbs.CAZN_COLS, species=mbs.CAZN_MATERIAL_SPECIES, reactive=("ZnO", "CaOH2"),
                 features=["Ash_pct", "Zn_pct", "Ca_pct", "Acid_stoich_ratio", "Lubricant_pct", "CaCO3_pct",
                           "Is_Cable", "Is_Window"]),
}


def add_features(df, fam):
    """df must hold the ingredient columns (kg per 100) and the mass-balance columns."""
    cfg = FAMILIES[fam]
    cols = cfg["cols"]
    X = df[cols].values
    df["Acid_stoich_ratio"] = np.nan_to_num(mbs.acid_stoich_ratio(X, cols, cfg["species"], cfg["reactive"]), nan=0.0)
    df["Lubricant_pct"] = df[[c for c in cols if LUB.search(c)]].sum(axis=1)
    df["CaCO3_pct"] = df[[c for c in cols if c.startswith("CaCO3")]].sum(axis=1)
    if fam == "cazn":
        df["Zn_pct"] = df["Zn_pct_charged"]
        df["Ca_pct"] = df["Ca_pct_charged"]
    return df


def build_real(fam):
    cfg = FAMILIES[fam]
    cols = cfg["cols"]
    if fam == "lead":
        real = mbs.lead_load_real_recipes(XLSX)
        mbfun = mbs.lead_mass_balance
    else:
        real = mbs.cazn_load_real_recipes(XLSX)
        mbfun = mbs.cazn_mass_balance
    for c in cols:
        if c not in real:
            real[c] = 0.0
    real[cols] = real[cols].fillna(0.0)
    charge = real[cols].div(real[cols].sum(axis=1), axis=0) * 100
    mb = mbfun(charge)
    df = pd.concat([charge, mb.drop(columns=["Total_charge_kg"])], axis=1)
    df.insert(0, "Product", real.index)
    df["Application"] = real["Application"].values
    df["CRT_text"] = real["CRT_text"].values
    df["CRT"] = [mbs.crt_mid(t) for t in real["CRT_text"]]
    if fam == "cazn":
        df["Is_Cable"] = (real["Family"].values == "Cable").astype(int)
        df["Is_Window"] = (real["Family"].values == "Window").astype(int)
    df = add_features(df, fam)
    # recipes with identical model features (same chemistry, different batch size / wax grade ...) are one
    # data point -> keep one, otherwise leave-one-out would "see" the held-out recipe via its twin
    key = df[cfg["features"]].round(3).astype(str).agg("|".join, axis=1)
    df["Group"] = pd.factorize(key)[0]
    n0 = len(df)
    df = df.drop_duplicates(subset="Group", keep="first").reset_index(drop=True)
    print(f"  {fam}: {n0} sheet columns -> {len(df)} distinct recipes, {int(df['CRT'].notna().sum())} with CRT")
    return df


def build_synth(fam):
    f = SYN_DIR / ("synthetic_mass_balance.csv" if fam == "lead" else "synthetic_mass_balance_cazn.csv")
    df = pd.read_csv(f)
    if fam == "cazn":
        df["Is_Cable"] = (df["Family"] == "Cable").astype(int)
        df["Is_Window"] = (df["Family"] == "Window").astype(int)
    df = add_features(df, fam)
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--regen", action="store_true", help="re-run the mass-balance synthesis")
    ap.add_argument("--n", type=int, default=3000, help="synthetic recipes per family")
    a = ap.parse_args()

    SYN_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    need = [SYN_DIR / "synthetic_mass_balance.csv", SYN_DIR / "synthetic_mass_balance_cazn.csv"]
    if a.regen or not all(p.exists() for p in need):
        print("Running mass-balance synthesis ...")
        mbs.run_lead(XLSX, SYN_DIR, a.n, 100, 42, "stoich")
        mbs.run_cazn(XLSX, SYN_DIR, a.n, 100, 42, "stoich")

    print("\nBuilding tables")
    for fam in FAMILIES:
        real = build_real(fam)
        syn = build_synth(fam)
        keep = ["Product", "Application", "CRT_text", "CRT", "Group"] + FAMILIES[fam]["features"] + FAMILIES[fam]["cols"]
        real[keep].to_csv(OUT_DIR / f"real_{fam}.csv", index=False)
        skeep = ["Parents", "Est_CRT_mid", "Est_Application"] + FAMILIES[fam]["features"] + FAMILIES[fam]["cols"]
        syn[skeep].to_csv(OUT_DIR / f"synthetic_{fam}.csv", index=False)
        print(f"  saved real_{fam}.csv ({len(real)} rows), synthetic_{fam}.csv ({len(syn)} rows)")
    print("\nDone -> data/processed/")


if __name__ == "__main__":
    main()
