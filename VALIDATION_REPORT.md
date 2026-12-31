# StabiliserLab Validation Report

## 1. Data Inspection
- Total rows: **1192** (72 Real, 1120 Synthetic)
- Materials in `materials.csv`: **58** (columns match 1:1: `True`)
- Rows not summing to 100%: **0**
- Usable Real rows (`usable_for_training = Yes`): **30 Lead**, **39 Ca-Zn**
- Real rows excluded (`Check first`): `R013, R025, R057`
- Missing CRT in usable Real rows: **6** | Missing Ash: **1** | Missing Lead Pb: **0**
- Usable Real rows with `allowed_materials_only = No` (excluded as parents): **12**
- Materials with missing rate (not zero): **16**
- `do_not_use = Yes` materials: `C8 Hydrotalcite, Calcium Stearate PREMIUM, Ceto Stearyl Alcohol, Z 1250`

## 2. Leave-One-Grade-Group-Out Cross-Validation
Trained strictly on `data_type = Real` and `usable_for_training = Yes` (`log(CRT_mid)` for CRT, `ash_pct_measured` for Ash).

| System | Target | Model | Rows | Groups | MAE | Median Error | Selected |
|---|---|---|---:|---:|---:|---:|---|
| Lead | crt | MeanBaseline | 30 | 26 | 4.328 | 3.496 |  |
| Lead | crt | Ridge | 30 | 26 | 4.036 | 2.749 |  |
| Lead | crt | NearestNeighbour | 30 | 26 | 3.383 | 2.683 |  |
| Lead | crt | RandomForest | 30 | 26 | 3.196 | 3.274 | **BEST** |
| Lead | crt | GaussianProcess | 30 | 26 | 3.651 | 2.838 |  |
| Lead | ash | MeanBaseline | 30 | 26 | 7.827 | 4.896 |  |
| Lead | ash | Ridge | 30 | 26 | 3.097 | 2.147 | **BEST** |
| Lead | ash | NearestNeighbour | 30 | 26 | 4.375 | 2.631 |  |
| Lead | ash | RandomForest | 30 | 26 | 4.528 | 3.572 |  |
| Lead | ash | GaussianProcess | 30 | 26 | 3.634 | 1.431 |  |
| Ca-Zn | crt | MeanBaseline | 33 | 23 | 21.210 | 10.178 |  |
| Ca-Zn | crt | Ridge | 33 | 23 | 43.958 | 3.980 |  |
| Ca-Zn | crt | NearestNeighbour | 33 | 23 | 10.038 | 2.000 | **BEST** |
| Ca-Zn | crt | RandomForest | 33 | 23 | 18.039 | 5.256 |  |
| Ca-Zn | crt | GaussianProcess | 33 | 23 | 14.192 | 5.180 |  |
| Ca-Zn | ash | MeanBaseline | 38 | 28 | 14.499 | 13.936 |  |
| Ca-Zn | ash | Ridge | 38 | 28 | 4.940 | 4.741 |  |
| Ca-Zn | ash | NearestNeighbour | 38 | 28 | 5.607 | 4.697 |  |
| Ca-Zn | ash | RandomForest | 38 | 28 | 4.634 | 4.118 | **BEST** |
| Ca-Zn | ash | GaussianProcess | 38 | 28 | 4.917 | 2.842 |  |

## 3. Per-Application Error Breakdown (Best Model, n >= 3)

| System | Target | Model | Application | Rows | MAE | Median Error |
|---|---|---|---|---:|---:|---:|
| Lead | crt | RandomForest | Fittings | 5 | 4.055 | 3.852 |
| Lead | crt | RandomForest | Pipe | 19 | 3.308 | 3.326 |
| Lead | crt | RandomForest | Profile | 3 | 2.964 | 3.065 |
| Lead | crt | RandomForest | WPC | 4 | 1.496 | 0.930 |
| Lead | crt | RandomForest | Wall Panel | 6 | 2.033 | 1.654 |
| Lead | ash | Ridge | Fittings | 5 | 4.306 | 3.290 |
| Lead | ash | Ridge | Pipe | 19 | 3.054 | 1.664 |
| Lead | ash | Ridge | Profile | 3 | 3.497 | 4.252 |
| Lead | ash | Ridge | WPC | 4 | 1.045 | 1.170 |
| Lead | ash | Ridge | Wall Panel | 6 | 1.826 | 1.686 |
| Ca-Zn | crt | NearestNeighbour | Cable | 8 | 33.628 | 24.433 |
| Ca-Zn | crt | NearestNeighbour | Door Frame | 4 | 1.405 | 1.308 |
| Ca-Zn | crt | NearestNeighbour | Pipe | 14 | 1.951 | 1.532 |
| Ca-Zn | crt | NearestNeighbour | Window Profile | 7 | 3.836 | 3.875 |
| Ca-Zn | ash | RandomForest | Cable | 13 | 5.876 | 4.147 |
| Ca-Zn | ash | RandomForest | Door Frame | 4 | 3.325 | 4.219 |
| Ca-Zn | ash | RandomForest | Pipe | 14 | 2.044 | 0.948 |
| Ca-Zn | ash | RandomForest | Window Profile | 7 | 8.056 | 7.810 |
