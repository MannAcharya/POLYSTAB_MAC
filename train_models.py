"""Run data inspection, Leave-One-Grade-Group-Out validation, and write VALIDATION_REPORT.md."""
from __future__ import annotations

from pathlib import Path

from stabiliser_engine import StabiliserPredictor, inspect_datasets


def main() -> None:
    root = Path(__file__).resolve().parent
    data_csv = root / "stabiliser_training_data.csv"
    mat_csv = root / "materials.csv"

    info = inspect_datasets(data_csv, mat_csv)
    pred = StabiliserPredictor(data_csv, mat_csv)

    lines: list[str] = [
        "# StabiliserLab Validation Report",
        "",
        "## 1. Data Inspection",
        f"- Total rows: **{info['total_rows']}** ({info['real_rows']} Real, {info['synthetic_rows']} Synthetic)",
        f"- Materials in `materials.csv`: **{info['material_count']}** (columns match 1:1: `{info['rm_columns_match_materials']}`)",
        f"- Rows not summing to 100%: **{info['bad_sum_rows']}**",
        f"- Usable Real rows (`usable_for_training = Yes`): **{info['usable_lead']} Lead**, **{info['usable_cazn']} Ca-Zn**",
        f"- Real rows excluded (`Check first`): `{', '.join(info['check_first_ids'])}`",
        f"- Missing CRT in usable Real rows: **{info['missing_crt_in_usable']}** | Missing Ash: **{info['missing_ash_in_usable']}** | Missing Lead Pb: **{info['missing_pb_in_usable_lead']}**",
        f"- Usable Real rows with `allowed_materials_only = No` (excluded as parents): **{info['not_allowed_materials_in_usable']}**",
        f"- Materials with missing rate (not zero): **{info['missing_rates']}**",
        f"- `do_not_use = Yes` materials: `{', '.join(info['do_not_use_materials'])}`",
        "",
        "## 2. Leave-One-Grade-Group-Out Cross-Validation",
        "Trained strictly on `data_type = Real` and `usable_for_training = Yes` (`log(CRT_mid)` for CRT, `ash_pct_measured` for Ash).",
        "",
        "| System | Target | Model | Rows | Groups | MAE | Median Error | Selected |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for r in pred.validation_rows:
        sel = "**BEST**" if pred.best_model_names.get((r.system, r.target)) == r.model else ""
        lines.append(
            f"| {r.system} | {r.target} | {r.model} | {r.n_samples} | {r.n_groups} | {r.mae:.3f} | {r.median_ae:.3f} | {sel} |"
        )

    lines.extend(
        [
            "",
            "## 3. Per-Application Error Breakdown (Best Model, n >= 3)",
            "",
            "| System | Target | Model | Application | Rows | MAE | Median Error |",
            "|---|---|---|---|---:|---:|---:|",
        ]
    )
    for a in pred.app_validation_rows:
        lines.append(
            f"| {a['system']} | {a['target']} | {a['model']} | {a['application']} | {a['n']} | {a['mae']:.3f} | {a['median_ae']:.3f} |"
        )

    report_path = root / "VALIDATION_REPORT.md"
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {report_path}")


if __name__ == "__main__":
    main()
