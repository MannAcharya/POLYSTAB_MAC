"""
01b_mass_balance_synthesis.py
=============================
Mass-balance / stoichiometric synthesis of Lead-stabiliser recipes.

Replaces the old "random synthesization" step.  Every synthetic recipe is
pushed through an explicit reaction + element balance, so each row carries
chemistry that is physically consistent (mass closes, stearic acid is never
over-consumed, Pb and Ash follow from the formulae).

Pipeline
--------
 1. Read real recipes from the 'Lead Format' sheet (kg per batch → normalised to 100)
 2. Mass balance each recipe  (reactions → products → Pb / PbO-eq / Ash / water loss)
 3. VALIDATE the balance against the sheet's own 'Pb % Theoretical' and 'Ash % Theoretical'
 4. Generate new recipes (blend + perturb real ones), keep only those whose
    balance indicators lie inside the range seen in real recipes
 5. Save  data/synthetic/synthetic_mass_balance.csv

Run:
    python notebooks/01b_mass_balance_synthesis.py [path/to/Simplified_ML_Project_v3.xlsx]

Reactions modelled (in-situ, in the heated mixer)
-------------------------------------------------
 R1  2 C17H35COOH + PbO      -> Pb(C17H35COO)2 + H2O      (lead stearate)
 R2  2 C17H35COOH + Ca(OH)2  -> Ca(C17H35COO)2 + 2 H2O    (calcium stearate)
 R3  6 C17H35COOH + 3PbO.PbSO4.H2O -> 3 Pb(St)2 + PbSO4 + 4 H2O   (OFF by default:
     TBLS is normally added as a stabiliser and stays largely unreacted)
 CaCO3, PE wax, Bisphenol A are treated as inert in the mixer.

Basis conventions (match the sheet)
-----------------------------------
 * "Pb % Theoretical" in your sheet is Pb expressed AS PbO (PbO-equivalent), per
   100 kg CHARGED.  This script reports both true Pb% and PbO-eq%.
 * Ash = residue after ashing: Pb compounds -> PbO (PbSO4 stays PbSO4),
   Ca compounds -> CaO, fillers as-is.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import openpyxl

# ═══════════════════════════════════════════════════════════════════
# CONFIGURATION
# ═══════════════════════════════════════════════════════════════════
BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_XLSX = BASE_DIR / "data" / "raw" / "Simplified_ML_Project_v3.xlsx"
OUT_DIR = BASE_DIR / "data" / "synthetic"

N_SYNTHETIC = 5000
SEED = 42

# Fraction of the stoichiometric reaction that actually proceeds (1.0 = complete,
# limited by whichever reagent runs out first).  Tune these with plant data.
EXTENT = {"R1_PbO": 1.0, "R2_Lime": 1.0, "R3_TBLS": 0.0}

# Water of reaction leaves the batch at process temperature
WATER_LEAVES = True

# Feasibility window for derived indicators = real-recipe range widened by this
INDICATOR_MARGIN = 0.10

CORE = ["Stearic_Acid", "PbO", "TBLS", "PE_Wax",
        "CaCO3", "Bisphenol", "Lime", "Credox", "RA250"]

# Excel material name -> model column.  Anything not listed becomes
# "Other_organic" (waxes, palm oil, glycol stearate, processing aids ...):
# it counts in the 100 kg total but contributes no Pb / Ca / ash.
# It is balanced for validation but not used as a synthesis variable.
NAME_MAP = {
    "Stearic Acid 1843 ( ADANI)": "Stearic_Acid",
    "Stearic Acid 1843 ( ADANI) PRILLS": "Stearic_Acid",
    "Litharge": "PbO",
    "TBLS": "TBLS", "TBLS CAPTIVE": "TBLS",
    "PE WAX CAPTIVE": "PE_Wax", "PE WAX IMPORTED Powder": "PE_Wax",
    "PE WAX IMPORTED Flakes": "PE_Wax", "PE WAX HALDIA MP-22": "PE_Wax",
    "PE WAX Haldia 300-22": "PE_Wax",
    "Calcium Carbonate Omya Ground": "CaCO3",
    "Bisphenol A": "Bisphenol",
    "Lime": "Lime",
    "CREDOX": "Credox",
    "RA 250": "RA250",
    "Titanium Di Oxide": "TiO2",
    # lead / calcium soaps etc. (validation only)
    "Lead Stearate CAPTIVE": "PbSt2", "Lead stearate ( NLS)": "PbSt2",
    "DBLS": "DBLS",
    "Calcium stearate captive for Ecostab": "CaSt2",
    "Calcium Stearate PREMIUM": "CaSt2",
}

# ═══════════════════════════════════════════════════════════════════
# CHEMISTRY TABLES
# ═══════════════════════════════════════════════════════════════════
AW = {"H": 1.008, "C": 12.011, "O": 15.999, "S": 32.06, "Ca": 40.078, "Pb": 207.2}


def molar_mass(formula: dict) -> float:
    return sum(AW[e] * n for e, n in formula.items())


F = {
    "PbO":     {"Pb": 1, "O": 1},
    "TBLS":    {"Pb": 4, "S": 1, "O": 8, "H": 2},          # 3PbO.PbSO4.H2O
    "PbSO4":   {"Pb": 1, "S": 1, "O": 4},
    "StAcid":  {"C": 18, "H": 36, "O": 2},
    "PbSt2":   {"Pb": 1, "C": 36, "H": 70, "O": 4},
    "CaSt2":   {"Ca": 1, "C": 36, "H": 70, "O": 4},
    "CaOH2":   {"Ca": 1, "O": 2, "H": 2},
    "CaCO3":   {"Ca": 1, "C": 1, "O": 3},
    "CaO":     {"Ca": 1, "O": 1},
    "H2O":     {"H": 2, "O": 1},
    "BPA":     {"C": 15, "H": 16, "O": 2},
}
M = {k: molar_mass(v) for k, v in F.items()}

# ── Raw-material -> species it contains (mass fraction of each species) ──
#    DBLS modelled as 2PbO.Pb(St)2 (dibasic lead stearate).
_dbls_M = 2 * M["PbO"] + M["PbSt2"]
MATERIAL_SPECIES = {
    "Stearic_Acid": {"StAcid": 1.0},
    "PbO":          {"PbO": 1.0},
    "TBLS":         {"TBLS": 1.0},
    "PE_Wax":       {"inert": 1.0},
    "CaCO3":        {"CaCO3": 1.0},
    "Bisphenol":    {"BPA": 1.0},
    "Lime":         {"CaOH2": 1.0},
    "Credox":       {"CredoxM": 1.0},
    "RA250":        {"RA250M": 1.0},
    "TiO2":         {"TiO2": 1.0},
    "Other_organic": {"inert": 1.0},
    "PbSt2":        {"PbSt2": 1.0},
    "CaSt2":        {"CaSt2": 1.0},
    "DBLS":         {"PbO": 2 * M["PbO"] / _dbls_M, "PbSt2": M["PbSt2"] / _dbls_M},
}
# Ash residue (kg residue per kg species) and Pb / Ca mass fractions
ASH_RESIDUE = {
    "PbO": 1.0,
    "TBLS": (3 * M["PbO"] + M["PbSO4"]) / M["TBLS"],   # PbSO4 survives ashing
    "PbSt2": M["PbO"] / M["PbSt2"],
    "CaSt2": M["CaO"] / M["CaSt2"],
    "CaOH2": M["CaO"] / M["CaOH2"],
    "CaCO3": M["CaO"] / M["CaCO3"],
    "StAcid": 0.0, "BPA": 0.0, "inert": 0.0, "PbSO4": 1.0,
    "TiO2": 1.0,
    # ASSUMPTION - Credox and RA250 have no composition data in the workbook.
    # These ash residues (kg ash / kg material) were back-calculated from the
    # sheet's own 'Ash % Theoretical' row (recipes containing them show a
    # consistent ~0.45-0.55 kg/kg gap).  Replace with supplier data when you have it.
    "CredoxM": 0.54, "RA250M": 0.45,
}
ALL_SPECIES = ["StAcid", "PbO", "TBLS", "PbSt2", "CaSt2", "CaOH2", "CaCO3",
               "BPA", "inert", "PbSO4", "TiO2", "CredoxM", "RA250M"]
PB_FRAC = {
    "PbO": AW["Pb"] / M["PbO"], "TBLS": 4 * AW["Pb"] / M["TBLS"],
    "PbSt2": AW["Pb"] / M["PbSt2"], "PbSO4": AW["Pb"] / M["PbSO4"],
}
PBO_EQ_FRAC = {  # lead expressed as PbO, per kg species
    "PbO": 1.0, "TBLS": 4 * M["PbO"] / M["TBLS"],
    "PbSt2": M["PbO"] / M["PbSt2"], "PbSO4": M["PbO"] / M["PbSO4"],
}


# ═══════════════════════════════════════════════════════════════════
# MASS BALANCE  (vectorised: input = array of kg per 100 kg charge)
# ═══════════════════════════════════════════════════════════════════
def mass_balance(charge: pd.DataFrame) -> pd.DataFrame:
    """charge: columns = material names from MATERIAL_SPECIES, kg / 100 kg charge."""
    charge = charge.copy()
    for c in MATERIAL_SPECIES:
        if c not in charge:
            charge[c] = 0.0
    charge = charge.fillna(0.0)
    total_in = charge[list(MATERIAL_SPECIES)].sum(axis=1)

    # 1) kg of every species in the charge
    sp = {k: np.zeros(len(charge)) for k in ALL_SPECIES}
    for mat, comp in MATERIAL_SPECIES.items():
        for s, frac in comp.items():
            sp[s] += charge[mat].values * frac

    # 2) kg -> kmol for reactive species
    n = {s: sp[s] / M[s] for s in ["StAcid", "PbO", "TBLS", "CaOH2"]}
    acid = n["StAcid"].copy()

    # R1: 2 St-H + PbO -> PbSt2 + H2O
    x1 = np.minimum(n["PbO"], acid / 2.0) * EXTENT["R1_PbO"]
    acid -= 2 * x1
    # R2: 2 St-H + Ca(OH)2 -> CaSt2 + 2 H2O
    x2 = np.minimum(n["CaOH2"], acid / 2.0) * EXTENT["R2_Lime"]
    acid -= 2 * x2
    # R3: 6 St-H + TBLS -> 3 PbSt2 + PbSO4 + 4 H2O
    x3 = np.minimum(n["TBLS"], acid / 6.0) * EXTENT["R3_TBLS"]
    acid -= 6 * x3

    # 3) product masses (kg)
    out = {
        "StAcid": acid * M["StAcid"],
        "PbO": (n["PbO"] - x1) * M["PbO"],
        "TBLS": (n["TBLS"] - x3) * M["TBLS"],
        "PbSt2": sp["PbSt2"] + (x1 + 3 * x3) * M["PbSt2"],
        "CaSt2": sp["CaSt2"] + x2 * M["CaSt2"],
        "CaOH2": (n["CaOH2"] - x2) * M["CaOH2"],
        "CaCO3": sp["CaCO3"], "BPA": sp["BPA"], "inert": sp["inert"],
        "PbSO4": sp["PbSO4"] + x3 * M["PbSO4"],
        "TiO2": sp["TiO2"], "CredoxM": sp["CredoxM"], "RA250M": sp["RA250M"],
    }
    water = (x1 + 2 * x2 + 4 * x3) * M["H2O"]
    mass_out = sum(out.values()) + (0 if WATER_LEAVES else water)  # product mass after water loss
    mass_closure = total_in.values - (sum(out.values()) + water)   # must be ~0

    # 4) elemental / analytical results
    pb = sum(out[s] * PB_FRAC[s] for s in PB_FRAC)
    pbo_eq = sum(out[s] * PBO_EQ_FRAC[s] for s in PBO_EQ_FRAC)
    ash = sum(out[s] * ASH_RESIDUE[s] for s in out)

    res = pd.DataFrame(index=charge.index)
    res["Total_charge_kg"] = total_in.values
    res["Water_loss_kg"] = water if WATER_LEAVES else 0.0
    res["Mass_closure_err_kg"] = mass_closure
    res["Product_mass_kg"] = mass_out
    res["Pb_pct_charged"] = pb / total_in.values * 100          # true Pb
    res["Pb_as_PbO_pct"] = pbo_eq / total_in.values * 100       # sheet convention
    res["Ash_pct"] = ash / total_in.values * 100
    res["Ash_pct_product_basis"] = ash / mass_out * 100
    res["LeadStearate_kg"] = out["PbSt2"]
    res["CaStearate_kg"] = out["CaSt2"]
    res["Free_StearicAcid_kg"] = out["StAcid"]
    res["Free_PbO_kg"] = out["PbO"]
    res["Free_Lime_kg"] = out["CaOH2"]
    res["StAcid_conversion"] = 1 - out["StAcid"] / np.maximum(sp["StAcid"], 1e-12)
    return res


# ═══════════════════════════════════════════════════════════════════
# READ REAL RECIPES
# ═══════════════════════════════════════════════════════════════════
def load_real_recipes(xlsx_path):
    ws = openpyxl.load_workbook(xlsx_path, data_only=True)["Lead Format"]
    rows = []
    for c in range(2, ws.max_column + 1):
        name = ws.cell(1, c).value
        if name is None:
            continue
        rec = {"Product": name}
        unmapped = []
        for r in range(2, 30):                       # material rows
            mat, qty = ws.cell(r, 1).value, ws.cell(r, c).value
            if mat is None or not qty:
                continue
            key = NAME_MAP.get(mat)
            if key is None:
                unmapped.append(mat)
                key = "Other_organic"
            rec[key] = rec.get(key, 0.0) + float(qty)
        rec["Sheet_Pb_pct"] = ws.cell(31, c).value
        rec["Sheet_Ash_pct"] = ws.cell(32, c).value
        rec["CRT_text"] = ws.cell(33, c).value
        rec["Unmapped"] = "; ".join(unmapped)
        rows.append(rec)
    return pd.DataFrame(rows).set_index("Product")


# ═══════════════════════════════════════════════════════════════════
# VALIDATION  (does the stoichiometry reproduce YOUR sheet?)
# ═══════════════════════════════════════════════════════════════════
def validate(real: pd.DataFrame, mb: pd.DataFrame):
    v = pd.DataFrame({
        "Sheet_Pb": real["Sheet_Pb_pct"], "MB_Pb_as_PbO": mb["Pb_as_PbO_pct"].round(2),
        "Sheet_Ash": real["Sheet_Ash_pct"], "MB_Ash": mb["Ash_pct"].round(2),
        "Unmapped_materials": real["Unmapped"],
    })
    v["dPb"] = (v["MB_Pb_as_PbO"] - v["Sheet_Pb"]).round(2)
    v["dAsh"] = (v["MB_Ash"] - v["Sheet_Ash"]).round(2)
    return v


# ═══════════════════════════════════════════════════════════════════
# SYNTHESIS
# ═══════════════════════════════════════════════════════════════════
def synthesise(seed_recipes: pd.DataFrame, n_target, rng):
    """Blend 2-3 real recipes (Dirichlet weights), add multiplicative noise,
    renormalise to 100 kg, then keep only chemically plausible rows."""
    S = seed_recipes[CORE].fillna(0.0).values
    S = S / S.sum(axis=1, keepdims=True) * 100
    lo, hi = S.min(0), S.max(0)
    span = hi - lo
    lo_b = np.maximum(0, lo - 0.10 * span)
    hi_b = hi + 0.10 * span

    # real-recipe indicator window (the feasibility region)
    ind = ["Pb_as_PbO_pct", "Ash_pct", "StAcid_conversion", "Free_PbO_kg"]
    real_mb = mass_balance(pd.DataFrame(S, columns=CORE))
    r_lo, r_hi = real_mb[ind].min(), real_mb[ind].max()
    w = (r_hi - r_lo) * INDICATOR_MARGIN
    r_lo, r_hi = r_lo - w, r_hi + w
    r_lo[["StAcid_conversion", "Free_PbO_kg"]] = r_lo[["StAcid_conversion", "Free_PbO_kg"]].clip(lower=0)
    r_hi["StAcid_conversion"] = min(r_hi["StAcid_conversion"], 1.0)

    kept, tried = [], 0
    while sum(len(k) for k in kept) < n_target and tried < 50:
        tried += 1
        m = 4000
        k = rng.integers(2, 4, size=m)                       # blend 2 or 3 recipes
        W = np.zeros((m, len(S)))
        for i in range(m):
            idx = rng.choice(len(S), size=k[i], replace=False)
            W[i, idx] = rng.dirichlet(np.ones(k[i]))
        X = W @ S
        X *= rng.lognormal(0, 0.06, size=X.shape)            # small jitter
        X = np.clip(X, lo_b, hi_b)
        X = X / X.sum(axis=1, keepdims=True) * 100           # sum = 100 kg

        mb = mass_balance(pd.DataFrame(X, columns=CORE))
        ok = (
            (mb["Mass_closure_err_kg"].abs() < 1e-6)
            & (mb["Free_StearicAcid_kg"] >= -1e-9)
            & (mb["Free_PbO_kg"] >= -1e-9)
            & mb[ind].ge(r_lo - 1e-9).all(axis=1) & mb[ind].le(r_hi + 1e-9).all(axis=1)
        )
        df = pd.concat([pd.DataFrame(X, columns=CORE), mb], axis=1)[ok.values]
        kept.append(df)

    out = pd.concat(kept).head(n_target).reset_index(drop=True)
    out.insert(0, "Source", "mass_balance_synthetic")
    return out, (lo_b, hi_b), (r_lo, r_hi)


# ═══════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    xlsx = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_XLSX
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)

    print("=" * 70)
    print("  MASS-BALANCE SYNTHESIS  (Lead format)")
    print("=" * 70)

    real = load_real_recipes(xlsx)
    all_cols = list(MATERIAL_SPECIES)
    for c in all_cols:
        if c not in real:
            real[c] = 0.0
    real[all_cols] = real[all_cols].fillna(0.0)

    # per-100-kg normalisation (some sheet columns are 102, 200, 1030 kg ...)
    charge = real[all_cols].div(real[all_cols].sum(axis=1), axis=0) * 100
    mb_real = mass_balance(charge)

    # ── 1. validation ────────────────────────────────────────────
    val = validate(real, mb_real)
    print("\n  STEP 1 - Validation vs sheet 'Theoretical' rows")
    print(val.dropna(subset=["Sheet_Pb"]).to_string())
    ok = val.dropna(subset=["Sheet_Pb"])
    print(f"\n  Mean |dPb| = {ok['dPb'].abs().mean():.2f}   "
          f"Mean |dAsh| = {ok['dAsh'].abs().mean():.2f}  (wt-% points)")
    val.to_csv(OUT_DIR / "mass_balance_validation.csv")

    # ── 2. seeds = real recipes made ONLY of the 9 core materials ──
    other = ["PbSt2", "CaSt2", "DBLS", "TiO2", "Other_organic"]
    seeds = charge[charge[other].sum(axis=1) == 0].copy()
    print(f"\n  STEP 2 - Seed recipes using only the 9 core materials: "
          f"{len(seeds)} of {len(real)}")

    # ── 3. synthesise ────────────────────────────────────────────
    syn, (lo_b, hi_b), (r_lo, r_hi) = synthesise(seeds, N_SYNTHETIC, rng)
    print(f"\n  STEP 3 - Generated {len(syn):,} mass-balance-consistent recipes")
    print(f"\n  {'Component':<14}{'Lower':>8}{'Upper':>8}")
    for c, l, h in zip(CORE, lo_b, hi_b):
        print(f"  {c:<14}{l:>8.2f}{h:>8.2f}")

    print("\n  Indicator window used to accept recipes:")
    print(pd.DataFrame({"min": r_lo, "max": r_hi}).round(3).to_string())

    syn.to_csv(OUT_DIR / "synthetic_mass_balance.csv", index=False)
    mb_real.assign(Product=real.index).to_csv(OUT_DIR / "real_recipes_mass_balance.csv", index=False)

    print(f"\n  Saved -> {OUT_DIR / 'synthetic_mass_balance.csv'}")
    print("\n  NOTE: CRT / OHS / FusionTime / Rheo / Torque are NOT stoichiometric.")
    print("        This file gives composition + Pb + Ash (+ reaction products).")
    print("=" * 70)