"""
mass_balance_synthesis.py
=========================
ONE file replacing  01b_mass_balance_synthesis.py (Lead),
                    01c_mass_balance_synthesis_cazn.py (Ca-Zn)  and  price_utils.py.

For each family it
 1. reads the real recipes of the 'Lead Format' / 'Ca-Zn Format' sheet (normalised to 100 kg),
 2. runs a stoichiometric mass balance on every recipe,
 3. VALIDATES Pb / Ash against the sheet's own 'Theoretical' rows,
 4. generates mass-balance-consistent synthetic recipes (blend + jitter + feasibility filter),
 5. adds cost columns (Rs/kg) from the 'Prices' sheet - un-priced materials get a flagged
    ESTIMATE from the closest priced analog (see ANALOGS) and are checked against the
    'Cost Summary' sheet,
 6. saves CSV + an Excel sheet laid out like the source sheet.

Run (from the 'notebooks' folder, or anywhere with the xlsx path):
    python mass_balance_synthesis.py                       # both families, default workbook path
    python mass_balance_synthesis.py my.xlsx --family lead
    python mass_balance_synthesis.py --family cazn --n 2000 --seed 7

Reactions modelled (in-situ, in the heated mixer)
-------------------------------------------------
 Lead:   R1  2 StH + PbO     -> PbSt2 + H2O
         R2  2 StH + Ca(OH)2 -> CaSt2 + 2 H2O
         R3  6 StH + TBLS    -> 3 PbSt2 + PbSO4 + 4 H2O   (OFF by default)
 Ca-Zn:  R1  2 StH + ZnO     -> ZnSt2 + H2O
         R2  2 StH + Ca(OH)2 -> CaSt2 + 2 H2O
 Waxes, oils, antioxidants etc. are inert organics (dilute the batch, no Pb / Zn / Ca / ash).

Basis conventions (match the sheet)
-----------------------------------
 * Lead 'Pb % Theoretical' = Pb expressed AS PbO (PbO-equivalent) per 100 kg CHARGED.
 * Ash = residue after ashing (Pb -> PbO, PbSO4 stays, Ca -> CaO, Zn -> ZnO, fillers as-is).
 * Cost = sum(kg x Rs/kg) / total kg, same basis as the 'Cost Summary' sheet.
"""
import argparse
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import openpyxl
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
from openpyxl.utils import get_column_letter


# ═══════════════════════════════════════════════════════════════════
# CONFIGURATION  (command-line options override N_SYNTHETIC / EXCEL_COLUMNS / SEED)
# ═══════════════════════════════════════════════════════════════════
HERE = Path(__file__).resolve().parent
XLSX_NAME = "Simplified_ML_Project_v3_slim.xlsx"
if HERE.name == "notebooks":                         # original project layout
    BASE_DIR = HERE.parent
    DEFAULT_XLSX = BASE_DIR / "data" / "raw" / XLSX_NAME
    OUT_DIR = BASE_DIR / "data" / "synthetic"
else:                                                # script just sitting next to the workbook
    DEFAULT_XLSX = HERE / XLSX_NAME
    OUT_DIR = HERE / "synthetic"

N_SYNTHETIC = 5000
EXCEL_COLUMNS = 500      # recipes written to the Excel sheet (CSV always has all)
SEED = 42

WATER_LEAVES = True                 # water of reaction leaves the batch at process temperature
INDICATOR_MARGIN = 0.10             # feasibility window = real-recipe range widened by this
BLEND_WITHIN_FAMILY = True          # Ca-Zn: blend Pipe with Pipe, Cable with Cable ... (recommended)

# Fraction of each stoichiometric reaction that actually proceeds (1.0 = complete, limited by
# whichever reagent runs out first).  Tune these with plant data.


# ═══════════════════════════════════════════════════════════════════
# SHARED CHEMISTRY
# ═══════════════════════════════════════════════════════════════════
AW = {"H": 1.008, "C": 12.011, "O": 15.999, "S": 32.06, "Ca": 40.078, "Pb": 207.2, "Zn": 65.38}


def molar_mass(formula: dict) -> float:
    return sum(AW[e] * n for e, n in formula.items())


F = {
    # lead system
    "PbO":     {"Pb": 1, "O": 1},
    "TBLS":    {"Pb": 4, "S": 1, "O": 8, "H": 2},          # 3PbO.PbSO4.H2O
    "PbSO4":   {"Pb": 1, "S": 1, "O": 4},
    "PbSt2":   {"Pb": 1, "C": 36, "H": 70, "O": 4},
    "BPA":     {"C": 15, "H": 16, "O": 2},
    # Ca-Zn system
    "ZnO":     {"Zn": 1, "O": 1},
    "ZnSt2":   {"Zn": 1, "C": 36, "H": 70, "O": 4},
    "CaAcac":  {"Ca": 1, "C": 10, "H": 14, "O": 4},        # Ca(acac)2
    # shared
    "StAcid":  {"C": 18, "H": 36, "O": 2},
    "CaSt2":   {"Ca": 1, "C": 36, "H": 70, "O": 4},
    "CaOH2":   {"Ca": 1, "O": 2, "H": 2},
    "CaCO3":   {"Ca": 1, "C": 1, "O": 3},
    "CaO":     {"Ca": 1, "O": 1},
    "H2O":     {"H": 2, "O": 1},
}
M = {k: molar_mass(v) for k, v in F.items()}


def _factor(sp_dict, table):
    return sum(frac * table.get(sp, 0.0) for sp, frac in sp_dict.items())


def crt_mid(text):
    """'140' / '12 min.' -> number;  '34-36' -> midpoint;  '34-36 / 33-35 min.' -> 35;  missing -> NaN"""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return np.nan
    nums = re.findall(r"\d+(?:\.\d+)?", str(text))
    if not nums:
        return np.nan
    return float(np.mean([float(x) for x in nums[:2]]))


# ── Stoichiometric sizing of the stearic-acid charge ───────────────────────────────────────
#    2 StH + PbO -> PbSt2 + H2O ;  2 StH + Ca(OH)2 -> CaSt2 + 2 H2O ;  2 StH + ZnO -> ZnSt2 + H2O
#    acid needed [kg] = 2 x kmol(PbO + Ca(OH)2 [+ ZnO]) x M(StH).   "ratio" = charged / needed.
def _reactive_kmol_per_kg(cols, species, reactive):
    """kmol of acid-consuming species per kg of each material column."""
    return np.array([sum(f / M[s] for s, f in species[c].items() if s in reactive) for c in cols])


def _acid_idx(cols, species):
    return [i for i, c in enumerate(cols) if "StAcid" in species[c]]


def acid_stoich_ratio(X, cols, species, reactive):
    """charged stearic acid / stoichiometrically required acid.  NaN if no acid or nothing to react."""
    X = np.asarray(X, float)
    need = 2.0 * (X @ _reactive_kmol_per_kg(cols, species, reactive)) * M["StAcid"]
    acid = X[:, _acid_idx(cols, species)].sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where((acid > 1e-9) & (need > 1e-9), acid / need, np.nan)


def acid_ratio_window(S, cols, species, reactive, margin=None):
    """Range of the acid/stoich ratio seen in the REAL recipes, widened by INDICATOR_MARGIN
    (+/-15 % around the value if only one real recipe has both acid and a reactive oxide)."""
    margin = INDICATOR_MARGIN if margin is None else margin
    r = acid_stoich_ratio(S, cols, species, reactive)
    r = r[~np.isnan(r)]
    if len(r) == 0:
        return None
    lo, hi = float(r.min()), float(r.max())
    if hi - lo < 1e-9:
        return lo * 0.85, hi * 1.15
    w = (hi - lo) * margin
    return max(0.0, lo - w), hi + w


def stoich_acid_sizing(X, cols, species, reactive, window, rng):
    """Re-set the stearic-acid charge of every recipe that contains acid AND a reactive oxide so that
    acid = ratio x stoichiometric need, with ratio drawn from the real-recipe window.
    (Acid-free recipes stay acid-free; recipes with nothing to react with keep their acid.)"""
    if window is None:
        return X
    X = np.array(X, float)
    ac = _acid_idx(cols, species)
    acid = X[:, ac].sum(axis=1)
    need = 2.0 * (X @ _reactive_kmol_per_kg(cols, species, reactive)) * M["StAcid"]
    ok = (acid > 1e-9) & (need > 1e-9)
    target = rng.uniform(window[0], window[1], size=len(X)) * need
    scale = np.where(ok, target / np.maximum(acid, 1e-12), 1.0)
    X[:, ac] *= scale[:, None]
    return X


# ═══════════════════════════════════════════════════════════════════
# PRICES  (from price_utils.py)
# ═══════════════════════════════════════════════════════════════════
# Prices sheet of Simplified_ML_Project_v3.xlsx (Rs/kg).  Materials used in recipes that have NO
# price there are ESTIMATED from the closest priced analog and FLAGGED so you can overwrite them.
# Your 'Cost Summary' counts un-priced materials as ZERO, so it under-states cost; we give both:
#   Cost_INR_per_kg_sheet_prices_only -> comparable with your Cost Summary
#   Cost_INR_per_kg                   -> includes the estimated prices

# material label -> (analog materials to average/median, rationale, confidence)
# Edit freely: these are PLACEHOLDERS, not quotes.
# material label -> (analog materials to average/median, rationale, confidence)
# Edit freely: these are PLACEHOLDERS, not quotes.
_HT = ["Alkamiser P 93 / Sorbacid 944", "Magcellor 1 / Sorbacid 911"]
_SPECIAL_WAX = ["PE Wax AC 316A", "PE Wax AC 629", "PE Wax AC 6A"]
ANALOGS = {
    "Alkamizer 1 / Sorbacid 911": (["Magcellor 1 / Sorbacid 911"], "same Sorbacid 911 grade as Magcellor 1", "medium"),
    "Calcium Carbonate":          (["Calcium Carbonate Omya Ground"], "same chemical as Omya ground CaCO3", "medium"),
    "Lead stearate ( NLS)":       (["Lead Stearate CAPTIVE"], "same chemical; captive lead stearate price used", "medium"),
    "MP 100":                     (["Mono Pentaerythritol"], "MP = mono-pentaerythritol grade", "medium"),
    "THEIC":                      (["Mono Pentaerythritol"], "polyol-type co-stabiliser; closest priced analog", "low"),
    "C8 Hydrotalcite":            (_HT, "mean of priced hydrotalcite-type scavengers", "low"),
    "Alkamizer WP":               (_HT, "mean of priced hydrotalcite-type scavengers", "low"),
    "Sasol Wax H1":               (_SPECIAL_WAX, "median of priced specialty (AC) PE waxes", "low"),
    "HIWAX 4202":                 (_SPECIAL_WAX, "median of priced specialty (AC) PE waxes", "low"),
    "Mineral Wax FT108A":         (_SPECIAL_WAX, "median of priced specialty (AC) PE waxes", "low"),
    "Ceto Stearyl Alcohol":       (["Hydrogenated Palm oil", "Hydrogenated Castor Oil"], "mean of priced fatty lubricants", "low"),
    "Blue Tonar":                 (["Titanium Di Oxide"], "no close analog; TiO2 (colourant) used", "very low"),
    "BT100 MB":                   (["Titanium Di Oxide"], "no close analog; TiO2 (colourant) used", "very low"),
    "BT93MB":                     (["Titanium Di Oxide"], "no close analog; TiO2 (colourant) used", "very low"),
    "RA 250":                     (None, "no analog; median of all priced materials", "very low"),
    "Surfix II (CPVC grade)":     (None, "no analog; median of all priced materials", "very low"),
    "Processing Aid K 120 PF":    (None, "no analog; median of all priced materials", "very low"),
}


def read_prices_sheet(xlsx_path):
    ws = openpyxl.load_workbook(xlsx_path, data_only=True)["Prices"]
    price = {}
    for r in range(2, ws.max_row + 1):
        name, v = ws.cell(r, 1).value, ws.cell(r, 2).value
        if name:
            price[name] = float(v) if isinstance(v, (int, float)) else None
    return price


def load_price_table(xlsx_path, labels):
    """DataFrame (one row per label, same order): Material, Price, Estimated, Confidence, Basis."""
    sheet = read_prices_sheet(xlsx_path)
    priced = {k: v for k, v in sheet.items() if v}
    global_median = float(np.median(list(priced.values())))
    rows = []
    for lab in labels:
        if sheet.get(lab):
            rows.append((lab, sheet[lab], 0, "sheet", "Prices sheet (Oct 2026)"))
            continue
        analog, why, conf = ANALOGS.get(lab, (None, "no analog; median of all priced materials", "very low"))
        if analog is None:
            p = global_median
        else:
            vals = [priced[a] for a in analog]
            p = float(np.median(vals)) if len(vals) >= 3 else float(np.mean(vals))
        rows.append((lab, round(p, 2), 1, conf, "ESTIMATE: " + why))
    return pd.DataFrame(rows, columns=["Material", "Price", "Estimated", "Confidence", "Basis"])


def add_costs(df, cols, price_table):
    """df: kg per 100 kg in `cols` (same order as price_table).  Adds 3 cost columns."""
    q = df[cols].values
    p = price_table["Price"].values
    est = price_table["Estimated"].values
    tot = q.sum(axis=1)
    full = q @ p
    sheet_only = q @ (p * (1 - est))
    out = df.copy()
    out["Cost_INR_per_kg_sheet_prices_only"] = sheet_only / tot
    out["Cost_INR_per_kg"] = full / tot
    out["Estimated_price_share_pct"] = np.where(full > 0, (full - sheet_only) / full * 100, 0.0)
    return out


def validate_against_cost_summary(xlsx_path, real_cost_sheet_only):
    """Compare our sheet-prices-only cost of the REAL recipes with your 'Cost Summary' sheet."""
    ws = openpyxl.load_workbook(xlsx_path, data_only=True)["Cost Summary"]
    ref = {ws.cell(r, 1).value: ws.cell(r, 4).value for r in range(2, ws.max_row + 1)
           if ws.cell(r, 1).value and isinstance(ws.cell(r, 4).value, (int, float))}
    common = [k for k in real_cost_sheet_only.index if k in ref]
    diffs = np.array([real_cost_sheet_only[k] - ref[k] for k in common])
    return len(common), (np.abs(diffs).max() if len(diffs) else np.nan)


# ═══════════════════════════════════════════════════════════════════
# LEAD  -  CONFIG, MATERIALS, CHEMISTRY
# ═══════════════════════════════════════════════════════════════════
# Fraction of the stoichiometric reaction that actually proceeds (1.0 = complete,
# limited by whichever reagent runs out first).  Tune these with plant data.
LEAD_EXTENT = {"R1_PbO": 1.0, "R2_Lime": 1.0, "R3_TBLS": 0.0}

# ── All 28 materials, in the SAME ORDER as rows 2-29 of the 'Lead Format' sheet ──
#    (sheet label, model column, species it contains as mass fractions)
#    Species are defined in the CHEMISTRY TABLES below.
#    Waxes / oils / alcohols / processing aids are treated as inert organics
#    (they dilute the batch but give no Pb, Ca or ash).
LEAD_MATERIALS = [
    ("Calcium Carbonate Omya Ground",       "CaCO3",               {"CaCO3": 1.0}),
    ("Bisphenol A",                         "Bisphenol_A",         {"BPA": 1.0}),
    ("Litharge",                            "Litharge_PbO",        {"PbO": 1.0}),
    ("Stearic Acid 1843 ( ADANI)",          "Stearic_Acid",        {"StAcid": 1.0}),
    ("TBLS CAPTIVE",                        "TBLS_Captive",        {"TBLS": 1.0}),
    ("PE WAX CAPTIVE",                      "PE_Wax_Captive",      {"inert": 1.0}),
    ("Lime",                                "Lime",                {"CaOH2": 1.0}),
    ("RA 250",                              "RA250",               {"RA250M": 1.0}),
    ("CREDOX",                              "Credox",              {"CredoxM": 1.0}),
    ("Calcium stearate captive for Ecostab", "CaStearate_Captive", {"CaSt2": 1.0}),
    ("TBLS",                                "TBLS",                {"TBLS": 1.0}),
    ("Lead Stearate CAPTIVE",               "LeadStearate_Captive", {"PbSt2": 1.0}),
    ("Fully refined Paraffin Wax",          "Paraffin_Wax",        {"inert": 1.0}),
    ("Hydrogenated Palm oil",               "Palm_Oil",            {"inert": 1.0}),
    ("Lead stearate ( NLS)",                "LeadStearate_NLS",    {"PbSt2": 1.0}),
    ("Ethylene Glycol Monostearate",        "EG_Monostearate",     {"inert": 1.0}),
    ("PE WAX IMPORTED Powder",              "PE_Wax_Imp_Powder",   {"inert": 1.0}),
    ("Calcium Stearate PREMIUM",            "CaStearate_Premium",  {"CaSt2": 1.0}),
    ("DBLS",                                "DBLS",                "DBLS"),   # resolved below
    ("Surfix II (CPVC grade)",              "Surfix_II",           {"inert": 1.0}),
    ("PE WAX HALDIA MP-22",                 "PE_Wax_Haldia_MP22",  {"inert": 1.0}),
    ("Titanium Di Oxide",                   "TiO2",                {"TiO2": 1.0}),
    ("PE WAX IMPORTED Flakes",              "PE_Wax_Imp_Flakes",   {"inert": 1.0}),
    ("PE WAX Haldia 300-22",                "PE_Wax_Haldia_300",   {"inert": 1.0}),
    ("Stearic Acid 1843 ( ADANI) PRILLS",   "Stearic_Acid_Prills", {"StAcid": 1.0}),
    ("Processing Aid K 120 PF",             "Proc_Aid_K120PF",     {"inert": 1.0}),
    ("Hydrogenated Castor Oil",             "Castor_Oil",          {"inert": 1.0}),
    ("Ceto Stearyl Alcohol",                "Ceto_Stearyl_Alcohol", {"inert": 1.0}),
]
LEAD_LABEL_TO_COL = {lab: col for lab, col, _ in LEAD_MATERIALS}
LEAD_COLS = [col for _, col, _ in LEAD_MATERIALS]
assert len(LEAD_MATERIALS) == 28

# ── Raw-material -> species it contains (mass fraction of each species) ──
#    DBLS modelled as 2PbO.Pb(St)2 (dibasic lead stearate).
_dbls_M = 2 * M["PbO"] + M["PbSt2"]
_DBLS = {"PbO": 2 * M["PbO"] / _dbls_M, "PbSt2": M["PbSt2"] / _dbls_M}
LEAD_MATERIAL_SPECIES = {col: (_DBLS if sp == "DBLS" else sp) for _, col, sp in LEAD_MATERIALS}
# Ash residue (kg residue per kg species) and Pb / Ca mass fractions
LEAD_ASH_RESIDUE = {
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
LEAD_SPECIES = ["StAcid", "PbO", "TBLS", "PbSt2", "CaSt2", "CaOH2", "CaCO3",
               "BPA", "inert", "PbSO4", "TiO2", "CredoxM", "RA250M"]
LEAD_PB_FRAC = {
    "PbO": AW["Pb"] / M["PbO"], "TBLS": 4 * AW["Pb"] / M["TBLS"],
    "PbSt2": AW["Pb"] / M["PbSt2"], "PbSO4": AW["Pb"] / M["PbSO4"],
}
LEAD_PBO_EQ_FRAC = {  # lead expressed as PbO, per kg species
    "PbO": 1.0, "TBLS": 4 * M["PbO"] / M["TBLS"],
    "PbSt2": M["PbO"] / M["PbSt2"], "PbSO4": M["PbO"] / M["PbSO4"],
}
# ═══════════════════════════════════════════════════════════════════
# MASS BALANCE  (vectorised: input = array of kg per 100 kg charge)
# ═══════════════════════════════════════════════════════════════════
def lead_mass_balance(charge: pd.DataFrame) -> pd.DataFrame:
    """charge: columns = material names from LEAD_MATERIAL_SPECIES, kg / 100 kg charge."""
    charge = charge.copy()
    for c in LEAD_MATERIAL_SPECIES:
        if c not in charge:
            charge[c] = 0.0
    charge = charge.fillna(0.0)
    total_in = charge[list(LEAD_MATERIAL_SPECIES)].sum(axis=1)

    # 1) kg of every species in the charge
    sp = {k: np.zeros(len(charge)) for k in LEAD_SPECIES}
    for mat, comp in LEAD_MATERIAL_SPECIES.items():
        for s, frac in comp.items():
            sp[s] += charge[mat].values * frac

    # 2) kg -> kmol for reactive species
    n = {s: sp[s] / M[s] for s in ["StAcid", "PbO", "TBLS", "CaOH2"]}
    acid = n["StAcid"].copy()

    # R1: 2 St-H + PbO -> PbSt2 + H2O
    x1 = np.minimum(n["PbO"], acid / 2.0) * LEAD_EXTENT["R1_PbO"]
    acid -= 2 * x1
    # R2: 2 St-H + Ca(OH)2 -> CaSt2 + 2 H2O
    x2 = np.minimum(n["CaOH2"], acid / 2.0) * LEAD_EXTENT["R2_Lime"]
    acid -= 2 * x2
    # R3: 6 St-H + TBLS -> 3 PbSt2 + PbSO4 + 4 H2O
    x3 = np.minimum(n["TBLS"], acid / 6.0) * LEAD_EXTENT["R3_TBLS"]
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
    pb = sum(out[s] * LEAD_PB_FRAC[s] for s in LEAD_PB_FRAC)
    pbo_eq = sum(out[s] * LEAD_PBO_EQ_FRAC[s] for s in LEAD_PBO_EQ_FRAC)
    ash = sum(out[s] * LEAD_ASH_RESIDUE[s] for s in out)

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
def lead_load_real_recipes(xlsx_path):
    ws = openpyxl.load_workbook(xlsx_path, data_only=True)["Lead Format"]
    rows = []
    for c in range(2, ws.max_column + 1):
        name = ws.cell(1, c).value
        if name is None:
            continue
        rec = {col: 0.0 for col in LEAD_COLS}
        rec["Product"] = name
        for r in range(2, 30):                       # material rows 2-29
            mat, qty = ws.cell(r, 1).value, ws.cell(r, c).value
            if mat is None or not qty:
                continue
            if mat not in LEAD_LABEL_TO_COL:
                raise KeyError(f"Unknown material in sheet row {r}: {mat!r} - add it to LEAD_MATERIALS")
            rec[LEAD_LABEL_TO_COL[mat]] += float(qty)
        rec["Sheet_Pb_pct"] = ws.cell(31, c).value
        rec["Sheet_Ash_pct"] = ws.cell(32, c).value
        rec["CRT_text"] = ws.cell(33, c).value
        rec["Application"] = ws.cell(38, c).value
        rows.append(rec)
    return pd.DataFrame(rows).set_index("Product")


# ═══════════════════════════════════════════════════════════════════
# VALIDATION  (does the stoichiometry reproduce YOUR sheet?)
# ═══════════════════════════════════════════════════════════════════
def lead_validate(real: pd.DataFrame, mb: pd.DataFrame):
    v = pd.DataFrame({
        "Sheet_Pb": real["Sheet_Pb_pct"], "MB_Pb_as_PbO": mb["Pb_as_PbO_pct"].round(2),
        "Sheet_Ash": real["Sheet_Ash_pct"], "MB_Ash": mb["Ash_pct"].round(2),
    })
    v["dPb"] = (v["MB_Pb_as_PbO"] - v["Sheet_Pb"]).round(2)
    v["dAsh"] = (v["MB_Ash"] - v["Sheet_Ash"]).round(2)
    return v


# ═══════════════════════════════════════════════════════════════════
# SYNTHESIS
# ═══════════════════════════════════════════════════════════════════
def lead_synthesise(seed_recipes: pd.DataFrame, n_target, rng, seed_crt, seed_app, method="stoich"):
    """Blend 2-3 real recipes (Dirichlet weights), add multiplicative noise,
    renormalise to 100 kg, then keep only chemically plausible rows."""
    names = list(seed_recipes.index)
    crt_vec = np.asarray(seed_crt, float)
    S = seed_recipes[LEAD_COLS].fillna(0.0).values
    S = S / S.sum(axis=1, keepdims=True) * 100
    lo, hi = S.min(0), S.max(0)
    span = hi - lo
    lo_b = np.maximum(0, lo - 0.10 * span)
    hi_b = hi + 0.10 * span
    acid_win = acid_ratio_window(S, LEAD_COLS, LEAD_MATERIAL_SPECIES, ("PbO", "CaOH2"))

    # real-recipe indicator window (the feasibility region)
    ind = ["Pb_as_PbO_pct", "Ash_pct", "StAcid_conversion", "Free_PbO_kg"]
    real_mb = lead_mass_balance(pd.DataFrame(S, columns=LEAD_COLS))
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
        if method == "stoich":      # stearic acid sized from the reaction stoichiometry
            X = stoich_acid_sizing(X, LEAD_COLS, LEAD_MATERIAL_SPECIES, ("PbO", "CaOH2"), acid_win, rng)
            X = np.clip(X, lo_b, hi_b)
        X = X / X.sum(axis=1, keepdims=True) * 100           # sum = 100 kg

        mb = lead_mass_balance(pd.DataFrame(X, columns=LEAD_COLS))
        ok = (
            (mb["Mass_closure_err_kg"].abs() < 1e-6)
            & (mb["Free_StearicAcid_kg"] >= -1e-9)
            & (mb["Free_PbO_kg"] >= -1e-9)
            & mb[ind].ge(r_lo - 1e-9).all(axis=1) & mb[ind].le(r_hi + 1e-9).all(axis=1)
        )
        if method == "stoich" and acid_win is not None:   # keep only recipes inside the real acid window
            rr = acid_stoich_ratio(X, LEAD_COLS, LEAD_MATERIAL_SPECIES, ("PbO", "CaOH2"))
            ok = ok & (np.isnan(rr) | ((rr >= acid_win[0] - 1e-9) & (rr <= acid_win[1] + 1e-9)))
        df = pd.concat([pd.DataFrame(X, columns=LEAD_COLS), mb], axis=1)
        # --- parent bookkeeping (used for the ESTIMATED CRT / Application rows)
        has = ~np.isnan(crt_vec)                              # a seed may have no CRT on file
        wc = W * has
        with np.errstate(invalid="ignore", divide="ignore"):
            df["Est_CRT_mid"] = (wc @ np.nan_to_num(crt_vec)) / wc.sum(axis=1)
        df["Est_Application"] = [seed_app[i] for i in W.argmax(axis=1)]
        df["Parents"] = [" + ".join(f"{names[j]} {W[i, j]*100:.0f}%"
                                    for j in np.argsort(-W[i]) if W[i, j] > 0)
                         for i in range(m)]
        kept.append(df[ok.values])

    out = pd.concat(kept).head(n_target).reset_index(drop=True)
    out.insert(0, "Source", "mass_balance_synthetic")
    return out, (lo_b, hi_b), (r_lo, r_hi)



# ═══════════════════════════════════════════════════════════════════
# EXCEL OUTPUT - same layout as the 'Lead Format' sheet
#   rows = materials, columns = recipes, then Total / Pb / Ash / CRT ...
#   Total, Pb % and Ash % are LIVE FORMULAS (edit a quantity -> they update)
# ═══════════════════════════════════════════════════════════════════
LEAD_EXCEL_ROWS = [(lab, col, _factor(LEAD_MATERIAL_SPECIES[col], LEAD_PBO_EQ_FRAC),
               _factor(LEAD_MATERIAL_SPECIES[col], LEAD_ASH_RESIDUE)) for lab, col, _ in LEAD_MATERIALS]


def _lead_basis(col):
    sp = LEAD_MATERIAL_SPECIES[col]
    if "RA250M" in sp or "CredoxM" in sp:
        return "ASSUMPTION: back-calculated from your sheet's Ash row - replace with supplier data"
    if "inert" in sp:
        return "treated as inert organic (no Pb, no ash)"
    if "TBLS" in sp:
        return "3PbO.PbSO4.H2O: 4 PbO-eq per formula unit; PbSO4 survives ashing"
    if "PbO" in sp and "PbSt2" in sp:
        return "DBLS modelled as 2PbO.Pb(stearate)2"
    if "PbSt2" in sp:
        return "Pb(stearate)2: ash = PbO"
    if "CaSt2" in sp:
        return "Ca(stearate)2: ash = CaO"
    return {"PbO": "PbO = PbO", "CaCO3": "CaCO3 -> CaO + CO2", "CaOH2": "Ca(OH)2 -> CaO + H2O",
            "TiO2": "TiO2 is not burned off", "StAcid": "organic (no ash); reacts with PbO / lime",
            "BPA": "organic (no ash)"}.get(next(iter(sp)), "")


def lead_write_excel(syn: pd.DataFrame, path: Path, n_cols: int):
    d = syn.head(n_cols).reset_index(drop=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Synthetic Lead Format"

    arial = lambda size=10, **k: Font(name="Arial", size=size, **k)
    yellow = PatternFill("solid", fgColor="FFFF00")
    peach = PatternFill("solid", fgColor="FCE4D6")
    thin = Side(style="thin", color="000000")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)

    n_mat = len(LEAD_EXCEL_ROWS)
    r_first, r_last = 2, 1 + n_mat                       # material rows
    r_tot, r_pb, r_ash = r_last + 1, r_last + 2, r_last + 3
    r_crt = r_ash + 1
    r_ohs, r_ft, r_tq, r_rheo, r_app, r_par = (r_crt + 1, r_crt + 2, r_crt + 3,
                                                r_crt + 4, r_crt + 5, r_crt + 6)

    # ── Factors sheet (referenced by the formulas) ───────────────
    fs = wb.create_sheet("Factors")
    fs.append(["Material", "PbO-equivalent (kg PbO / kg)", "Ash residue (kg / kg)", "Basis"])
    for label, col, pbf, ashf in LEAD_EXCEL_ROWS:
        fs.append([label, round(pbf, 5), round(ashf, 5), _lead_basis(col)])
    for row in fs.iter_rows():
        for c in row:
            c.font = arial(bold=(c.row == 1))
    fs.column_dimensions["A"].width = 32
    fs.column_dimensions["B"].width = 28
    fs.column_dimensions["C"].width = 24
    fs.column_dimensions["D"].width = 85
    fs.cell(n_mat + 3, 1, "Pb % Theoretical = lead expressed as PbO (same convention as your sheet), "
                          "per 100 kg charged. PbO-eq and ash are conserved through the stearate "
                          "reactions, so these formulas hold regardless of reaction extent.").font = arial(italic=True)

    # ── main sheet ───────────────────────────────────────────────
    ws.cell(1, 1, "Polystab (Lead)\nFlakes/Prills/Powder (SYNTHETIC - mass balance)")
    for i, (label, col, _, _) in enumerate(LEAD_EXCEL_ROWS):
        ws.cell(r_first + i, 1, label)
    labels = {r_tot: "Total", r_pb: "Pb% Theoretical", r_ash: "Ash % Theoretical",
              r_crt: "CRT (estimated)", r_ohs: "OHS Min", r_ft: "Fusion Time",
              r_tq: "Fusion Torque", r_rheo: "Rheo Stability", r_app: "Application (estimated)",
              r_par: "Blended from (parent recipes)"}
    for r, t in labels.items():
        ws.cell(r, 1, t)

    for j, row in d.iterrows():
        c = j + 2
        L = get_column_letter(c)
        ws.cell(1, c, f"SYN-{j+1:04d}")
        for i, (_, col, _, _) in enumerate(LEAD_EXCEL_ROWS):
            v = float(row[col])
            ws.cell(r_first + i, c, round(v, 3) if v > 0.0005 else None).number_format = "General"
        ws.cell(r_tot, c, f"=SUM({L}{r_first}:{L}{r_last})")
        rng_ = f"{L}{r_first}:{L}{r_last}"
        ws.cell(r_pb, c, f"=SUMPRODUCT({rng_},Factors!$B$2:$B${n_mat+1})/{L}{r_tot}*100")
        ws.cell(r_ash, c, f"=SUMPRODUCT({rng_},Factors!$C$2:$C${n_mat+1})/{L}{r_tot}*100")
        for r in (r_tot, r_pb, r_ash):
            ws.cell(r, c).number_format = "0.00"
        mid = row["Est_CRT_mid"]
        if pd.notna(mid):
            lo = int(round(mid)) - 1
            ws.cell(r_crt, c, f"{lo}-{lo+2} min.")
        ws.cell(r_app, c, row["Est_Application"])
        ws.cell(r_par, c, row["Parents"])

    # ── styling to mirror your sheet ─────────────────────────────
    last_col = len(d) + 1
    for r in range(1, r_par + 1):
        for c in range(1, last_col + 1):
            cell = ws.cell(r, c)
            cell.font = arial(bold=(r == 1 or r == r_tot or c == 1 and r in (r_tot,)))
            cell.border = box
            if c > 1:
                cell.alignment = Alignment(horizontal="right" if r < r_crt else "center",
                                           vertical="center", wrap_text=(r == r_par))
            if r == 1 or r == r_tot:
                cell.fill = yellow
            if r in (r_pb, r_ash):
                cell.fill = peach
        if r in (r_pb, r_ash):
            ws.cell(r, 1).font = arial(bold=True)
    ws.cell(1, 1).alignment = Alignment(wrap_text=True, vertical="center")
    ws.cell(r_par, 1).font = arial(italic=True)
    for c in range(2, last_col + 1):
        ws.cell(1, c).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r_par, c).font = arial(italic=True, size=8)
    ws.row_dimensions[1].height = 32
    ws.row_dimensions[r_par].height = 48
    ws.column_dimensions["A"].width = 44
    for c in range(2, last_col + 1):
        ws.column_dimensions[get_column_letter(c)].width = 14
    ws.freeze_panes = "B2"

    # note under the table
    note_r = r_par + 2
    notes = [
        "NOTES",
        "Quantities are kg per 100 kg charge. Total, Pb% Theoretical and Ash % Theoretical are live formulas using the 'Factors' sheet.",
        "CRT (estimated) and Application (estimated) are NOT measured: CRT = weighted average of the parent recipes' CRT midpoints, shown as a 2-min range; Application = that of the largest parent.",
        "OHS Min, Fusion Time, Fusion Torque and Rheo Stability are blank - they are not stoichiometric and there is no data for them in the source workbook.",
        "RA 250 and CREDOX ash factors are assumptions (see Factors sheet).",
    ]
    for k, t in enumerate(notes):
        ws.cell(note_r + k, 1, t).font = arial(bold=(k == 0), italic=(k > 0))

    # ── Mass Balance sheet (same orientation, values from Python) ──
    mbws = wb.create_sheet("Mass Balance")
    mb_rows = [("Water of reaction lost (kg)", "Water_loss_kg"),
               ("Lead stearate formed + charged (kg)", "LeadStearate_kg"),
               ("Calcium stearate formed (kg)", "CaStearate_kg"),
               ("Free stearic acid left (kg)", "Free_StearicAcid_kg"),
               ("Free PbO left (kg)", "Free_PbO_kg"),
               ("Free lime left (kg)", "Free_Lime_kg"),
               ("Stearic-acid conversion", "StAcid_conversion"),
               ("True Pb % (charged basis)", "Pb_pct_charged"),
               ("Ash % (product basis, after water loss)", "Ash_pct_product_basis"),
               ("Mass closure error (kg)", "Mass_closure_err_kg")]
    mbws.cell(1, 1, "Mass-balance results")
    for j in range(len(d)):
        mbws.cell(1, j + 2, f"SYN-{j+1:04d}")
    for i, (lab, col) in enumerate(mb_rows):
        mbws.cell(i + 2, 1, lab)
        for j in range(len(d)):
            mbws.cell(i + 2, j + 2, round(float(d.loc[j, col]), 4))
    for row in mbws.iter_rows():
        for c in row:
            c.font = arial(bold=(c.row == 1))
    mbws.column_dimensions["A"].width = 42
    mbws.freeze_panes = "B2"

    wb.save(path)



# ═══════════════════════════════════════════════════════════════════
# CA-ZN  -  CONFIG, MATERIALS, CHEMISTRY
# ═══════════════════════════════════════════════════════════════════
CAZN_EXTENT = {"R1_ZnO": 1.0, "R2_Lime": 1.0}     # fraction of stoichiometric reaction that proceeds

# ═══════════════════════════════════════════════════════════════════
# ALL 42 CAZN_MATERIALS - same order as rows 2-43 of the 'Ca-Zn Format' sheet
#   (sheet label, model column, species it contains)
# ═══════════════════════════════════════════════════════════════════
HT = {"HT": 1.0}          # hydrotalcite-type acid scavenger (Alkamizer / Magcellor / Sorbacid / C8)
LIME_PURITY = 0.936       # calibrated: gives effective lime ash 0.708 (moisture / carbonation)
CAZN_MATERIALS = [
    ("Zinc Stearate For Ecostab Captive",    "ZnStearate_Captive",  {"ZnSt2": 1.0}),
    ("Calcium stearate captive for Ecostab", "CaStearate_Captive",  {"CaSt2": 1.0}),
    ("Calcium Carbonate Omya Ground",        "CaCO3_Omya",          {"CaCO3": 1.0}),
    ("CREDOX",                               "Credox",              {"CredoxM": 1.0}),
    ("Antioxidant 1076",                     "Antioxidant_1076",    {"inert": 1.0}),
    ("Calcium Acetyl Acetonate",             "Ca_AcetylAcetonate",  {"CaAcac": 1.0}),
    ("PE WAX CAPTIVE",                       "PE_Wax_Captive",      {"inert": 1.0}),
    ("THEIC",                                "THEIC",               {"inert": 1.0}),
    ("Lime",                                 "Lime",                {"CaOH2": LIME_PURITY, "inert": 1 - LIME_PURITY}),
    ("DBM 83",                               "DBM_83",              {"inert": 1.0}),
    ("Mono Pentaerythritol",                 "Mono_Pentaerythritol", {"inert": 1.0}),
    ("Alkamiser P 93 / Sorbacid 944",        "Alkamiser_P93",       HT),
    ("SBM",                                  "SBM",                 {"inert": 1.0}),
    ("Antioxidant 1010",                     "Antioxidant_1010",    {"inert": 1.0}),
    ("Bisphenol A",                          "Bisphenol_A",         {"inert": 1.0}),
    ("Calcium Stearate PREMIUM",             "CaStearate_Premium",  {"CaSt2": 1.0}),
    ("Magcellor 1 / Sorbacid 911",           "Magcellor_1",         HT),
    ("Sasol Wax H1",                         "Sasol_Wax_H1",        {"inert": 1.0}),
    ("PE WAX IMPORTED Powder",               "PE_Wax_Imp_Powder",   {"inert": 1.0}),
    ("Titanium Di Oxide",                    "TiO2",                {"TiO2": 1.0}),
    ("C8 Hydrotalcite",                      "C8_Hydrotalcite",     HT),
    ("Burgess",                              "Burgess",             {"Mineral": 1.0}),
    ("Hydrogenated Castor Oil",              "Castor_Oil",          {"inert": 1.0}),
    ("GTS Glycerol Tristearate",             "GTS",                 {"inert": 1.0}),
    ("Penta Erythritol tetra Stearate",      "PETS",                {"inert": 1.0}),
    ("Mineral Wax FT108A",                   "Mineral_Wax_FT108A",  {"inert": 1.0}),
    ("Z 1250",                               "Z_1250",              {"inert": 1.0}),
    ("BT100 MB",                             "BT100_MB",            {"BT100M": 1.0}),
    ("Stearic Acid 1843 ( ADANI) PRILLS",    "Stearic_Acid_Prills", {"StAcid": 1.0}),
    ("Zinc oxide white seal",                "ZnO_WhiteSeal",       {"ZnO": 1.0}),
    ("TNPP",                                 "TNPP",                {"inert": 1.0}),
    ("MP 100",                               "MP_100",              {"inert": 1.0}),
    ("OB1",                                  "OB1",                 {"inert": 1.0}),
    ("Calcium Carbonate",                    "CaCO3_Plain",         {"CaCO3": 1.0}),
    ("PE Wax AC 629",                        "PE_Wax_AC629",        {"inert": 1.0}),
    ("HIWAX 4202",                           "HIWAX_4202",          {"inert": 1.0}),
    ("BT93MB",                               "BT93_MB",             {"inert": 1.0}),
    ("Alkamizer 1 / Sorbacid 911",           "Alkamizer_1",         HT),
    ("Alkamizer WP",                         "Alkamizer_WP",        HT),
    ("Blue Tonar",                           "Blue_Toner",          {"inert": 1.0}),
    ("PE Wax AC 6A",                         "PE_Wax_AC6A",         {"inert": 1.0}),
    ("PE Wax AC 316A",                       "PE_Wax_AC316A",       {"inert": 1.0}),
]
assert len(CAZN_MATERIALS) == 42
CAZN_LABEL_TO_COL = {lab: col for lab, col, _ in CAZN_MATERIALS}
CAZN_COLS = [col for _, col, _ in CAZN_MATERIALS]
CAZN_MATERIAL_SPECIES = {col: sp for _, col, sp in CAZN_MATERIALS}


# Ash residue (kg ash per kg species)
CAZN_ASH_RESIDUE = {
    "ZnO": 1.0,
    "ZnSt2": M["ZnO"] / M["ZnSt2"],
    "CaSt2": M["CaO"] / M["CaSt2"],
    "CaOH2": M["CaO"] / M["CaOH2"],
    "CaCO3": M["CaO"] / M["CaCO3"],
    "CaAcac": M["CaO"] / M["CaAcac"],
    "TiO2": 1.0,
    "Mineral": 1.0,        # Burgess (calcined clay)
    "StAcid": 0.0, "inert": 0.0,
    # ── CALIBRATED against the sheet's own 'Ash % Theoretical' row (non-negative least
    #    squares over 27 recipes).  No composition data in the workbook - replace with
    #    supplier data when available.
    "CredoxM": 0.749,
    "HT": 0.591,           # hydrotalcite-type family share one factor
    "BT100M": 0.629,       # single recipe (CZW R4280 B) - weakly determined
}
CAZN_SPECIES = ["StAcid", "ZnO", "ZnSt2", "CaSt2", "CaOH2", "CaCO3", "CaAcac", "TiO2",
               "Mineral", "CredoxM", "HT", "BT100M", "inert"]
ZN_FRAC = {"ZnO": AW["Zn"] / M["ZnO"], "ZnSt2": AW["Zn"] / M["ZnSt2"]}
CA_FRAC = {"CaSt2": AW["Ca"] / M["CaSt2"], "CaOH2": AW["Ca"] / M["CaOH2"],
           "CaCO3": AW["Ca"] / M["CaCO3"], "CaAcac": AW["Ca"] / M["CaAcac"]}


# ═══════════════════════════════════════════════════════════════════
# MASS BALANCE  (vectorised: kg per 100 kg charge)
# ═══════════════════════════════════════════════════════════════════
def cazn_mass_balance(charge: pd.DataFrame) -> pd.DataFrame:
    charge = charge.copy()
    for c in CAZN_COLS:
        if c not in charge:
            charge[c] = 0.0
    charge = charge[CAZN_COLS].fillna(0.0)
    total_in = charge.sum(axis=1).values

    sp = {k: np.zeros(len(charge)) for k in CAZN_SPECIES}
    for mat, comp in CAZN_MATERIAL_SPECIES.items():
        for s, frac in comp.items():
            sp[s] += charge[mat].values * frac

    n_acid = sp["StAcid"] / M["StAcid"]
    n_zno = sp["ZnO"] / M["ZnO"]
    n_lime = sp["CaOH2"] / M["CaOH2"]
    acid = n_acid.copy()

    x1 = np.minimum(n_zno, acid / 2.0) * CAZN_EXTENT["R1_ZnO"]       # 2 St-H + ZnO
    acid -= 2 * x1
    x2 = np.minimum(n_lime, acid / 2.0) * CAZN_EXTENT["R2_Lime"]     # 2 St-H + Ca(OH)2
    acid -= 2 * x2

    out = {k: sp[k].copy() for k in CAZN_SPECIES}
    out["StAcid"] = acid * M["StAcid"]
    out["ZnO"] = (n_zno - x1) * M["ZnO"]
    out["ZnSt2"] = sp["ZnSt2"] + x1 * M["ZnSt2"]
    out["CaOH2"] = (n_lime - x2) * M["CaOH2"]
    out["CaSt2"] = sp["CaSt2"] + x2 * M["CaSt2"]
    water = (x1 + 2 * x2) * M["H2O"]

    products = sum(out.values())
    closure = total_in - (products + water)                      # must be ~0
    mass_out = products if WATER_LEAVES else products + water
    ash = sum(out[s] * CAZN_ASH_RESIDUE[s] for s in out)
    zn = sum(out[s] * ZN_FRAC[s] for s in ZN_FRAC)
    ca = sum(out[s] * CA_FRAC[s] for s in CA_FRAC)

    res = pd.DataFrame(index=charge.index)
    res["Total_charge_kg"] = total_in
    res["Water_loss_kg"] = water if WATER_LEAVES else 0.0
    res["Mass_closure_err_kg"] = closure
    res["Product_mass_kg"] = mass_out
    res["Ash_pct"] = ash / total_in * 100
    res["Ash_pct_product_basis"] = ash / mass_out * 100
    res["Zn_pct_charged"] = zn / total_in * 100      # from identified Zn species only
    res["Ca_pct_charged"] = ca / total_in * 100      # from identified Ca species only
    res["ZnStearate_kg"] = out["ZnSt2"]
    res["CaStearate_kg"] = out["CaSt2"]
    res["Free_StearicAcid_kg"] = out["StAcid"]
    res["Free_ZnO_kg"] = out["ZnO"]
    res["Free_Lime_kg"] = out["CaOH2"]
    res["StAcid_conversion"] = np.where(sp["StAcid"] > 1e-9,
                                        1 - out["StAcid"] / np.maximum(sp["StAcid"], 1e-12), np.nan)
    return res


# ═══════════════════════════════════════════════════════════════════
# READ REAL RECIPES
# ═══════════════════════════════════════════════════════════════════
def family_of(name, app):
    """Pipe / Cable / Window / Other - used to keep blends chemically coherent."""
    a = str(app).split(",")[0].strip() if app is not None and str(app) not in ("Not listed", "nan") else ""
    if a in ("Pipe", "Cable"):
        return a
    if a == "Window Profile":
        return "Window"
    n = str(name).upper().replace(" ", "")
    if n.startswith(("CZC", "RCZ")):
        return "Cable"
    if n.startswith(("CZP", "ECOSTABCZP")):
        return "Pipe"
    if n.startswith(("CZW", "ECOSTABCZW")):
        return "Window"
    return "Other"


def cazn_load_real_recipes(xlsx_path):
    ws = openpyxl.load_workbook(xlsx_path, data_only=True)["Ca-Zn Format"]
    r_tot, r_ash, r_crt, r_app = 44, 45, 46, 51
    rows = []
    for c in range(2, ws.max_column + 1):
        name = ws.cell(1, c).value
        if name is None:
            continue
        rec = {col: 0.0 for col in CAZN_COLS}
        rec["Product"] = name
        for r in range(2, 44):
            mat, qty = ws.cell(r, 1).value, ws.cell(r, c).value
            if mat is None or not qty:
                continue
            if mat not in CAZN_LABEL_TO_COL:
                raise KeyError(f"Unknown material in sheet row {r}: {mat!r} - add it to CAZN_MATERIALS")
            rec[CAZN_LABEL_TO_COL[mat]] += float(qty)
        rec["Sheet_Ash_pct"] = ws.cell(r_ash, c).value
        rec["CRT_text"] = ws.cell(r_crt, c).value
        rec["Application"] = ws.cell(r_app, c).value
        rec["Family"] = family_of(name, rec["Application"])
        rows.append(rec)
    return pd.DataFrame(rows).set_index("Product")


# ═══════════════════════════════════════════════════════════════════
# VALIDATION
# ═══════════════════════════════════════════════════════════════════
def cazn_validate(real, mb):
    v = pd.DataFrame({"Family": real["Family"], "Sheet_Ash": real["Sheet_Ash_pct"],
                      "MB_Ash": mb["Ash_pct"].round(2)})
    v["dAsh"] = (v["MB_Ash"] - v["Sheet_Ash"]).round(2)
    return v


# ═══════════════════════════════════════════════════════════════════
# SYNTHESIS
# ═══════════════════════════════════════════════════════════════════
def cazn_synthesise(seeds, families, n_target, rng, seed_crt, seed_app, method="stoich"):
    names = list(seeds.index)
    crt_vec = np.asarray(seed_crt, float)
    S = seeds[CAZN_COLS].fillna(0.0).values
    S = S / S.sum(axis=1, keepdims=True) * 100
    lo, hi = S.min(0), S.max(0)
    span = hi - lo
    lo_b = np.maximum(0, lo - 0.10 * span)
    hi_b = hi + 0.10 * span
    acid_win = acid_ratio_window(S, CAZN_COLS, CAZN_MATERIAL_SPECIES, ("ZnO", "CaOH2"))

    ind = ["Ash_pct", "Zn_pct_charged", "Ca_pct_charged"]
    real_mb = cazn_mass_balance(pd.DataFrame(S, columns=CAZN_COLS))
    r_lo, r_hi = real_mb[ind].min(), real_mb[ind].max()
    w = (r_hi - r_lo) * INDICATOR_MARGIN
    r_lo, r_hi = (r_lo - w).clip(lower=0), r_hi + w

    fam = np.asarray(families)
    pools = {f: np.where(fam == f)[0] for f in np.unique(fam)} if BLEND_WITHIN_FAMILY \
        else {"all": np.arange(len(S))}
    pool_names = [f for f in pools if len(pools[f]) >= 2]
    pool_w = np.array([len(pools[f]) for f in pool_names], float)
    pool_w /= pool_w.sum()

    kept, tried = [], 0
    while sum(len(k) for k in kept) < n_target and tried < 60:
        tried += 1
        m = 4000
        W = np.zeros((m, len(S)))
        fam_pick = rng.choice(len(pool_names), size=m, p=pool_w)
        for i in range(m):
            pool = pools[pool_names[fam_pick[i]]]
            k = min(int(rng.integers(2, 4)), len(pool))
            idx = rng.choice(pool, size=k, replace=False)
            W[i, idx] = rng.dirichlet(np.ones(k))
        X = W @ S
        X *= rng.lognormal(0, 0.06, size=X.shape)
        X = np.clip(X, lo_b, hi_b)
        if method == "stoich":      # stearic acid sized from the reaction stoichiometry
            X = stoich_acid_sizing(X, CAZN_COLS, CAZN_MATERIAL_SPECIES, ("ZnO", "CaOH2"), acid_win, rng)
            X = np.clip(X, lo_b, hi_b)
        X = X / X.sum(axis=1, keepdims=True) * 100

        mb = cazn_mass_balance(pd.DataFrame(X, columns=CAZN_COLS))
        ok = (
            (mb["Mass_closure_err_kg"].abs() < 1e-6)
            & (mb["Free_StearicAcid_kg"] >= -1e-9) & (mb["Free_ZnO_kg"] >= -1e-9)
            & mb[ind].ge(r_lo - 1e-9).all(axis=1) & mb[ind].le(r_hi + 1e-9).all(axis=1)
        )
        if method == "stoich" and acid_win is not None:   # keep only recipes inside the real acid window
            rr = acid_stoich_ratio(X, CAZN_COLS, CAZN_MATERIAL_SPECIES, ("ZnO", "CaOH2"))
            ok = ok & (np.isnan(rr) | ((rr >= acid_win[0] - 1e-9) & (rr <= acid_win[1] + 1e-9)))
        df = pd.concat([pd.DataFrame(X, columns=CAZN_COLS), mb], axis=1)
        has = ~np.isnan(crt_vec)
        wc = W * has
        with np.errstate(invalid="ignore", divide="ignore"):
            df["Est_CRT_mid"] = (wc @ np.nan_to_num(crt_vec)) / wc.sum(axis=1)
        df["Family"] = [pool_names[j] for j in fam_pick]
        df["Est_Application"] = [seed_app[i] for i in W.argmax(axis=1)]
        df["Parents"] = [" + ".join(f"{names[j]} {W[i, j]*100:.0f}%"
                                    for j in np.argsort(-W[i]) if W[i, j] > 0) for i in range(m)]
        kept.append(df[ok.values])

    out = pd.concat(kept).head(n_target).reset_index(drop=True)
    out.insert(0, "Source", "mass_balance_synthetic_CaZn")
    return out, (lo_b, hi_b), (r_lo, r_hi), {f: len(pools[f]) for f in pools}


# ═══════════════════════════════════════════════════════════════════
# EXCEL OUTPUT - same layout / row numbers as the 'Ca-Zn Format' sheet
#   Total + Ash % are LIVE FORMULAS using the 'Factors' sheet
# ═══════════════════════════════════════════════════════════════════
CAZN_EXCEL_ROWS = [(lab, col, _factor(CAZN_MATERIAL_SPECIES[col], CAZN_ASH_RESIDUE)) for lab, col, _ in CAZN_MATERIALS]


def _cazn_basis(col):
    sp = CAZN_MATERIAL_SPECIES[col]
    if "CredoxM" in sp or "BT100M" in sp or "HT" in sp:
        return "CALIBRATED from your sheet's Ash row - replace with supplier data"
    if "CaOH2" in sp:
        return f"Ca(OH)2 -> CaO; {LIME_PURITY:.1%} effective purity (calibrated)"
    if "ZnSt2" in sp:
        return "Zn(stearate)2: ash = ZnO"
    if "CaSt2" in sp:
        return "Ca(stearate)2: ash = CaO"
    if "CaAcac" in sp:
        return "Ca(acac)2: ash = CaO"
    if "CaCO3" in sp:
        return "CaCO3 -> CaO + CO2"
    if "ZnO" in sp or "TiO2" in sp or "Mineral" in sp:
        return "inorganic - not burned off"
    if col in ("Z_1250", "BT93_MB", "Blue_Toner"):
        return "ASSUMPTION: treated as organic (no ash) - composition unknown"
    return "organic - no ash"


def cazn_write_excel(syn, path, n_cols):
    d = syn.head(n_cols).reset_index(drop=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Synthetic Ca-Zn Format"
    arial = lambda size=10, **k: Font(name="Arial", size=size, **k)
    yellow = PatternFill("solid", fgColor="FFFF00")
    peach = PatternFill("solid", fgColor="FCE4D6")
    thin = Side(style="thin", color="000000")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)

    n_mat = len(CAZN_EXCEL_ROWS)                                  # 42
    r_first, r_last = 2, 1 + n_mat                           # 2..43
    r_tot, r_ash, r_crt = r_last + 1, r_last + 2, r_last + 3  # 44, 45, 46
    r_ohs, r_ft, r_tq, r_rheo, r_app, r_par = (r_crt + 1, r_crt + 2, r_crt + 3,
                                                r_crt + 4, r_crt + 5, r_crt + 6)

    fs = wb.create_sheet("Factors")
    fs.append(["Material", "Ash residue (kg / kg)", "Basis"])
    for label, col, ashf in CAZN_EXCEL_ROWS:
        fs.append([label, round(ashf, 5), _cazn_basis(col)])
    for row in fs.iter_rows():
        for c in row:
            c.font = arial(bold=(c.row == 1))
    fs.column_dimensions["A"].width = 38
    fs.column_dimensions["B"].width = 22
    fs.column_dimensions["C"].width = 70
    fs.cell(n_mat + 3, 1, "Ash % Theoretical = ash residue per 100 kg CHARGED. Ash is conserved through the "
                          "stearate reactions, so the formula holds for any reaction extent.").font = arial(italic=True)

    ws.cell(1, 1, "Ca-Zn Stabiliser\nkg per 100 kg (SYNTHETIC - mass balance)")
    for i, (label, _, _) in enumerate(CAZN_EXCEL_ROWS):
        ws.cell(r_first + i, 1, label)
    labels = {r_tot: "Total", r_ash: "Ash % Theoretical", r_crt: "CRT (estimated)", r_ohs: "OHS Min",
              r_ft: "Fusion Time", r_tq: "Fusion Torque", r_rheo: "Rheo Stability",
              r_app: "Application (estimated)", r_par: "Blended from (parent recipes)"}
    for r, t in labels.items():
        ws.cell(r, 1, t)

    for j, row in d.iterrows():
        c = j + 2
        L = get_column_letter(c)
        ws.cell(1, c, f"SYN-CZ-{j+1:04d}")
        for i, (_, col, _) in enumerate(CAZN_EXCEL_ROWS):
            v = float(row[col])
            ws.cell(r_first + i, c, round(v, 3) if v > 0.0005 else None)
        ws.cell(r_tot, c, f"=SUM({L}{r_first}:{L}{r_last})").number_format = "0.00"
        ws.cell(r_ash, c, f"=SUMPRODUCT({L}{r_first}:{L}{r_last},Factors!$B$2:$B${n_mat+1})/{L}{r_tot}*100"
                ).number_format = "0.00"
        mid = row["Est_CRT_mid"]
        if pd.notna(mid):
            ws.cell(r_crt, c, f"{int(round(mid))} min.")
        ws.cell(r_app, c, row["Est_Application"])
        ws.cell(r_par, c, row["Parents"])

    last_col = len(d) + 1
    for r in range(1, r_par + 1):
        for c in range(1, last_col + 1):
            cell = ws.cell(r, c)
            cell.font = arial(bold=(r in (1, r_tot)))
            cell.border = box
            if c > 1:
                cell.alignment = Alignment(horizontal="right" if r < r_crt else "center",
                                           vertical="center", wrap_text=(r == r_par))
            if r in (1, r_tot):
                cell.fill = yellow
            if r == r_ash:
                cell.fill = peach
    ws.cell(r_ash, 1).font = arial(bold=True)
    ws.cell(1, 1).alignment = Alignment(wrap_text=True, vertical="center")
    for c in range(2, last_col + 1):
        ws.cell(1, c).alignment = Alignment(horizontal="center", vertical="center")
        ws.cell(r_par, c).font = arial(size=8, italic=True)
    ws.cell(r_par, 1).font = arial(italic=True)
    ws.row_dimensions[1].height = 32
    ws.row_dimensions[r_par].height = 48
    ws.column_dimensions["A"].width = 44
    for c in range(2, last_col + 1):
        ws.column_dimensions[get_column_letter(c)].width = 14
    ws.freeze_panes = "B2"

    notes = ["NOTES",
             "Quantities are kg per 100 kg charge. Total and Ash % Theoretical are live formulas using the 'Factors' sheet.",
             "CRT (estimated) = weighted average of the parent recipes' CRT; Application = that of the largest parent. NOT measured.",
             "OHS Min, Fusion Time, Fusion Torque and Rheo Stability are blank - no data in the source workbook.",
             "Credox, hydrotalcite-type materials, Lime purity and BT100 MB ash factors are calibrated from the sheet (see Factors)."]
    for k, t in enumerate(notes):
        ws.cell(r_par + 2 + k, 1, t).font = arial(bold=(k == 0), italic=(k > 0))

    mbws = wb.create_sheet("Mass Balance")
    mb_rows = [("Water of reaction lost (kg)", "Water_loss_kg"),
               ("Zinc stearate after reaction (kg)", "ZnStearate_kg"),
               ("Calcium stearate after reaction (kg)", "CaStearate_kg"),
               ("Free stearic acid left (kg)", "Free_StearicAcid_kg"),
               ("Free ZnO left (kg)", "Free_ZnO_kg"),
               ("Free lime left (kg)", "Free_Lime_kg"),
               ("Zn % (identified species only)", "Zn_pct_charged"),
               ("Ca % (identified species only)", "Ca_pct_charged"),
               ("Ash % (product basis, after water loss)", "Ash_pct_product_basis"),
               ("Mass closure error (kg)", "Mass_closure_err_kg")]
    mbws.cell(1, 1, "Mass-balance results")
    for j in range(len(d)):
        mbws.cell(1, j + 2, f"SYN-CZ-{j+1:04d}")
    for i, (lab, col) in enumerate(mb_rows):
        mbws.cell(i + 2, 1, lab)
        for j in range(len(d)):
            mbws.cell(i + 2, j + 2, round(float(d.loc[j, col]), 4))
    for row in mbws.iter_rows():
        for c in row:
            c.font = arial(bold=(c.row == 1))
    mbws.column_dimensions["A"].width = 42
    mbws.freeze_panes = "B2"
    wb.save(path)




# ═══════════════════════════════════════════════════════════════════
# RUNNERS  (one per family - same steps as the original 01b / 01c main blocks, plus costs)
# ═══════════════════════════════════════════════════════════════════
COST_COLS = ["Cost_INR_per_kg_sheet_prices_only", "Cost_INR_per_kg", "Estimated_price_share_pct"]


def _costs(family, xlsx, charge, cols, labels, out_dir):
    """Price table + cost of the REAL recipes; check against the workbook's own 'Cost Summary'."""
    tbl = load_price_table(xlsx, labels)
    tbl.to_csv(out_dir / f"price_table_{family}.csv", index=False)
    real_cost = add_costs(charge, cols, tbl)
    n, maxd = validate_against_cost_summary(xlsx, real_cost["Cost_INR_per_kg_sheet_prices_only"])
    used = charge[cols].gt(0).any(axis=0).values
    est = tbl[(tbl["Estimated"] == 1) & used]
    print(f"\n  PRICES - sheet-prices-only cost of the real recipes vs your 'Cost Summary': "
          f"{n} recipes compared, max |diff| = {maxd:.2f} Rs/kg")
    print(f"           {len(est)} material(s) used here have NO sheet price -> ESTIMATED (edit ANALOGS):")
    for r in est.itertuples():
        print(f"             {r.Material:<40}{r.Price:>8.1f}  [{r.Confidence}]  {r.Basis}")
    return tbl, real_cost



def _acid_report(family, syn, charge, cols, species, reactive, method):
    """Print + store how close the acid charge is to the reaction stoichiometry (real vs synthetic)."""
    win = acid_ratio_window(charge[cols].values, cols, species, reactive)
    rs = acid_stoich_ratio(syn[cols].values, cols, species, reactive)
    syn["Acid_stoich_ratio"] = rs
    rr = acid_stoich_ratio(charge[cols].values, cols, species, reactive)
    have = ~np.isnan(rs)
    print(f"\n  STOICHIOMETRY ({method}) - stearic acid charged / acid needed (2 StH per PbO/Ca(OH)2/ZnO):")
    print(f"    real recipes: n={int((~np.isnan(rr)).sum())}, range {np.nanmin(rr):.2f} - {np.nanmax(rr):.2f}"
          if (~np.isnan(rr)).any() else "    no real recipe has both acid and a reactive oxide")
    if win and have.any():
        out = ((rs[have] < win[0] - 1e-9) | (rs[have] > win[1] + 1e-9)).mean() * 100
        print(f"    allowed window {win[0]:.2f} - {win[1]:.2f}; synthetic recipes with acid: {int(have.sum()):,} "
              f"({have.mean()*100:.0f}%), outside window: {out:.1f}%")


def run_lead(xlsx, out_dir, n_synthetic=N_SYNTHETIC, excel_cols=EXCEL_COLUMNS, seed=SEED, method="stoich"):
    rng = np.random.default_rng(seed)
    print("=" * 70)
    print("  MASS-BALANCE SYNTHESIS  (Lead format)")
    print("=" * 70)

    real = lead_load_real_recipes(xlsx)
    all_cols = list(LEAD_MATERIAL_SPECIES)
    for c in all_cols:
        if c not in real:
            real[c] = 0.0
    real[all_cols] = real[all_cols].fillna(0.0)

    # per-100-kg normalisation (some sheet columns are 102, 200, 1030 kg ...)
    charge = real[all_cols].div(real[all_cols].sum(axis=1), axis=0) * 100
    mb_real = lead_mass_balance(charge)

    # 1. validation
    val = lead_validate(real, mb_real)
    print("\n  STEP 1 - Validation vs sheet 'Theoretical' rows")
    print(val.dropna(subset=["Sheet_Pb"]).to_string())
    ok = val.dropna(subset=["Sheet_Pb"])
    print(f"\n  Mean |dPb| = {ok['dPb'].abs().mean():.2f}   "
          f"Mean |dAsh| = {ok['dAsh'].abs().mean():.2f}  (wt-% points)")
    val.to_csv(out_dir / "mass_balance_validation.csv")

    # 2. seeds = ALL real recipes, duplicates removed
    seeds = charge.copy()
    dup = seeds.round(3).duplicated(keep="first")
    if dup.any():
        print(f"\n  (dropping exact duplicate recipe(s) as seeds: {', '.join(seeds.index[dup])})")
    seeds = seeds[~dup]
    print(f"\n  STEP 2 - Seed recipes using all {len(LEAD_MATERIALS)} materials: {len(seeds)} of {len(real)}")

    # 3. synthesise
    seed_crt = [crt_mid(real.loc[i, "CRT_text"]) for i in seeds.index]
    seed_app = [real.loc[i, "Application"] for i in seeds.index]
    syn, (lo_b, hi_b), (r_lo, r_hi) = lead_synthesise(seeds, n_synthetic, rng, seed_crt, seed_app, method)
    print(f"\n  STEP 3 - Generated {len(syn):,} mass-balance-consistent recipes")
    print(f"\n  {'Component':<22}{'Lower':>8}{'Upper':>8}")
    for c, l, h in zip(LEAD_COLS, lo_b, hi_b):
        print(f"  {c:<22}{l:>8.2f}{h:>8.2f}")
    print("\n  Indicator window used to accept recipes:")
    print(pd.DataFrame({"min": r_lo, "max": r_hi}).round(3).to_string())

    _acid_report("lead", syn, charge, LEAD_COLS, LEAD_MATERIAL_SPECIES, ("PbO", "CaOH2"), method)

    # 4. costs
    tbl, real_cost = _costs("lead", xlsx, charge, LEAD_COLS, [lab for lab, _, _ in LEAD_MATERIALS], out_dir)
    syn = add_costs(syn, LEAD_COLS, tbl)
    for c in COST_COLS:
        mb_real[c] = real_cost[c].values

    syn.to_csv(out_dir / "synthetic_mass_balance.csv", index=False)
    mb_real.assign(Product=real.index).to_csv(out_dir / "real_recipes_mass_balance.csv", index=False)
    xlsx_out = out_dir / "Synthetic_Lead_Format.xlsx"
    lead_write_excel(syn, xlsx_out, excel_cols)
    print(f"\n  Saved -> {out_dir / 'synthetic_mass_balance.csv'}  ({len(syn):,} rows)")
    print(f"  Saved -> {xlsx_out}  (first {min(excel_cols, len(syn))} recipes, sheet layout like 'Lead Format')")
    print("\n  NOTE: CRT / OHS / FusionTime / Rheo / Torque are NOT stoichiometric.")
    print("        This file gives composition + Pb + Ash (+ reaction products) + cost.")
    print("=" * 70)
    return syn


def run_cazn(xlsx, out_dir, n_synthetic=N_SYNTHETIC, excel_cols=EXCEL_COLUMNS, seed=SEED, method="stoich"):
    rng = np.random.default_rng(seed)
    print("=" * 70)
    print(f"  MASS-BALANCE SYNTHESIS  (Ca-Zn format, {len(CAZN_MATERIALS)} materials)")
    print("=" * 70)

    real = cazn_load_real_recipes(xlsx)
    charge = real[CAZN_COLS].div(real[CAZN_COLS].sum(axis=1), axis=0) * 100
    mb_real = cazn_mass_balance(charge)

    val = cazn_validate(real, mb_real)
    print("\n  STEP 1 - Validation vs sheet 'Ash % Theoretical'")
    print(val.dropna(subset=["Sheet_Ash"]).to_string())
    ok = val.dropna(subset=["Sheet_Ash"])
    print(f"\n  Mean |dAsh| = {ok['dAsh'].abs().mean():.2f}  (wt-% points)  over {len(ok)} recipes")
    val.to_csv(out_dir / "mass_balance_validation_cazn.csv")

    seeds = charge.copy()
    dup = seeds.round(3).duplicated(keep="first")
    if dup.any():
        print(f"\n  (dropping duplicate seed recipe(s): {', '.join(seeds.index[dup])})")
    seeds = seeds[~dup]
    fams = real.loc[seeds.index, "Family"].values
    print(f"\n  STEP 2 - Seed recipes using all {len(CAZN_MATERIALS)} materials: {len(seeds)} of {len(real)}")

    seed_crt = [crt_mid(real.loc[i, "CRT_text"]) for i in seeds.index]
    seed_app = [real.loc[i, "Application"] for i in seeds.index]
    syn, (lo_b, hi_b), (r_lo, r_hi), pool_sizes = cazn_synthesise(
        seeds, fams, n_synthetic, rng, seed_crt, seed_app, method)
    print(f"\n  STEP 3 - Generated {len(syn):,} mass-balance-consistent recipes")
    print(f"  Seed families: {pool_sizes}")
    print("\n  Synthetic recipes per family:", syn["Family"].value_counts().to_dict())
    print("\n  Indicator window used to accept recipes:")
    print(pd.DataFrame({"min": r_lo, "max": r_hi}).round(3).to_string())

    _acid_report("cazn", syn, charge, CAZN_COLS, CAZN_MATERIAL_SPECIES, ("ZnO", "CaOH2"), method)
    tbl, real_cost = _costs("cazn", xlsx, charge, CAZN_COLS, [lab for lab, _, _ in CAZN_MATERIALS], out_dir)
    syn = add_costs(syn, CAZN_COLS, tbl)
    for c in COST_COLS:
        mb_real[c] = real_cost[c].values

    syn.to_csv(out_dir / "synthetic_mass_balance_cazn.csv", index=False)
    mb_real.assign(Product=real.index).to_csv(out_dir / "real_recipes_mass_balance_cazn.csv", index=False)
    xlsx_out = out_dir / "Synthetic_CaZn_Format.xlsx"
    cazn_write_excel(syn, xlsx_out, excel_cols)
    print(f"\n  Saved -> {out_dir / 'synthetic_mass_balance_cazn.csv'}  ({len(syn):,} rows)")
    print(f"  Saved -> {xlsx_out}  (first {min(excel_cols, len(syn))} recipes)")
    print("\n  NOTE: CRT / OHS / FusionTime / Rheo / Torque are NOT stoichiometric.")
    print("=" * 70)
    return syn


# ═══════════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════════
def main(argv=None):
    ap = argparse.ArgumentParser(description="Mass-balance synthesis + costing for Lead and Ca-Zn stabilisers")
    ap.add_argument("xlsx", nargs="?", type=Path, default=DEFAULT_XLSX, help="Simplified_ML_Project_v3.xlsx")
    ap.add_argument("--family", choices=["lead", "cazn", "both"], default="both")
    ap.add_argument("--n", type=int, default=N_SYNTHETIC, help="synthetic recipes per family")
    ap.add_argument("--excel-cols", type=int, default=EXCEL_COLUMNS, help="recipes written to Excel")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--method", choices=["stoich", "blend"], default="stoich",
                    help="stoich: stearic acid sized from reaction stoichiometry (default); "
                         "blend: acid comes from random blending only (old behaviour)")
    ap.add_argument("--out", type=Path, default=OUT_DIR, help="output folder")
    a = ap.parse_args(argv)
    if not a.xlsx.exists():
        sys.exit(f"Workbook not found: {a.xlsx}\nPass its path as the first argument.")
    a.out.mkdir(parents=True, exist_ok=True)
    if a.family in ("lead", "both"):
        run_lead(a.xlsx, a.out, a.n, a.excel_cols, a.seed, a.method)
    if a.family in ("cazn", "both"):
        run_cazn(a.xlsx, a.out, a.n, a.excel_cols, a.seed, a.method)


if __name__ == "__main__":
    main()