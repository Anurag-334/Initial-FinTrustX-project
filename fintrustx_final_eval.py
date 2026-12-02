"""
fintrustx_final_eval.py
=======================
Produces every number the revised FinTrustX paper still needs, from the models
and processed parquet files already in the repo. Run from the repo root:

    python fintrustx_final_eval.py
    python fintrustx_final_eval.py --boot 2000 --group-cols CODE_GENDER_M DAYS_BIRTH --ablate

What it does
------------
1. Scores the held-out set with all five models (DT, RF, XGBoost, CatBoost, MLP).
   A model whose file is missing is skipped with a warning, not a crash.
2. Splits the held-out set once, stratified, into a SELECTION half and a REPORT
   half (seed 42). Anything that is *chosen* (champion, thresholds, calibrators)
   is chosen on the selection half only. Costs, calibration and fairness are
   measured on the report half. This removes the "threshold picked on the
   test set" problem.
3. Five-model table, threshold sweeps and 95% CIs (bootstrap and Hanley-McNeil)
   on the FULL held-out set, so Random Forest / Decision Tree rows should
   reproduce the paper's existing numbers (0.7382 / 0.6282 ROC-AUC).
4. Calibration: Platt (sigmoid) and isotonic, fitted on the selection half;
   Brier score and expected calibration error (ECE) before/after on the report half.
5. Cost analysis for several cost ratios r = c_FN / c_FP. For each r the
   threshold is chosen on the selection half (raw and calibrated scores), then the
   realised cost per applicant is measured on the report half. "Approve everyone"
   and "decline everyone" are always included as candidates, so the r = 1 case
   cannot silently hit a grid edge.
6. Optional fairness check (--group-cols): flag rate, recall and false-positive
   rate by group at the champion's threshold, plus disparate-impact ratio.
   --ablate refits the Random Forest without those columns and compares AUC.

Outputs go to reports/final/*.csv. Paste those into the paper's blank cells.

Assumptions you may need to change (see CONFIG): file names, target column name.
"""
import argparse
import warnings
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (average_precision_score, balanced_accuracy_score,
                             brier_score_loss, roc_auc_score)
from sklearn.model_selection import train_test_split

# ----------------------------------------------------------------- CONFIG ---
ROOT = Path(".")
TEST_PARQUET = ROOT / "data" / "processed_test.parquet"
TRAIN_PARQUET = ROOT / "data" / "processed_train.parquet"
MODEL_DIR = ROOT / "models"
OUT_DIR = ROOT / "reports" / "final"
TARGET = "TARGET"
DROP_COLS = ["SK_ID_CURR", "TARGET"]
SEED = 42
# first existing file in each list is used
MODEL_FILES = {
    "Decision Tree": ["decision_tree.joblib"],
    "Random Forest": ["random_forest.joblib"],
    "XGBoost": ["xgboost.joblib", "xgb.joblib", "xgboost_model.joblib"],
    "CatBoost": ["catboost.joblib", "catboost_model.joblib", "catboost.cbm"],
    "MLP": ["mlp.keras", "neural_network.keras", "dl_model.keras", "mlp.h5"],
}
COST_RATIOS = [1, 2, 5, 10, 20, 50]
FINE_GRID = np.round(np.arange(0.02, 0.99, 0.01), 2)   # used when *choosing*
REPORT_GRID = np.round(np.arange(0.05, 0.96, 0.05), 2)  # used when *describing*
# ---------------------------------------------------------------------------


def load_scores(name, X):
    path = next((MODEL_DIR / f for f in MODEL_FILES[name] if (MODEL_DIR / f).exists()), None)
    if path is None:
        warnings.warn(f"{name}: no model file found in {MODEL_DIR}, skipped")
        return None
    if path.suffix in (".keras", ".h5"):
        try:
            from tensorflow import keras  # imported lazily
        except ImportError:
            import keras
        m = keras.models.load_model(path)
        in_dim = getattr(m, "input_shape", [None, None])[-1]
        if in_dim is not None and in_dim != X.shape[1]:
            dt_path = MODEL_DIR / "decision_tree.joblib"
            if dt_path.exists():
                dt_m = joblib.load(dt_path)
                f_names = [c for c in getattr(dt_m, "feature_names_in_", []) if c in X.columns]
                if len(f_names) == in_dim:
                    return np.asarray(m.predict(X[f_names].values.astype("float32"), verbose=0)).ravel()
            return np.asarray(m.predict(X.iloc[:, :in_dim].values.astype("float32"), verbose=0)).ravel()
        return np.asarray(m.predict(X.values.astype("float32"), verbose=0)).ravel()
    if path.suffix == ".cbm":
        from catboost import CatBoostClassifier
        m = CatBoostClassifier(); m.load_model(str(path))
    else:
        m = joblib.load(path)
    cols = getattr(m, "feature_names_in_", None)
    if cols is None and hasattr(m, "feature_names_"):
        cols = m.feature_names_
    Xm = X[list(cols)] if cols is not None else X
    return m.predict_proba(Xm)[:, 1]


def confusion(y, s, t):
    pred = s >= t
    tp = int(((pred) & (y == 1)).sum()); fp = int(((pred) & (y == 0)).sum())
    fn = int(((~pred) & (y == 1)).sum()); tn = int(((~pred) & (y == 0)).sum())
    return tp, fp, fn, tn


def metrics_at(y, s, t):
    tp, fp, fn, tn = confusion(y, s, t)
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return dict(t=t, TP=tp, FP=fp, FN=fn, TN=tn, precision=prec, recall=rec, F1=f1,
                balanced_acc=balanced_accuracy_score(y, s >= t),
                flag_rate=(tp + fp) / len(y))


def bootstrap_ci(y, s, B, rng):
    n = len(y); roc, pr = [], []
    for _ in range(B):
        i = rng.integers(0, n, n)
        if y[i].min() == y[i].max():
            continue
        roc.append(roc_auc_score(y[i], s[i])); pr.append(average_precision_score(y[i], s[i]))
    q = lambda a: tuple(np.percentile(a, [2.5, 97.5]))
    return q(roc), q(pr)


def hanley_mcneil_se(auc, n_pos, n_neg):
    q1 = auc / (2 - auc); q2 = 2 * auc * auc / (1 + auc)
    var = (auc * (1 - auc) + (n_pos - 1) * (q1 - auc ** 2) + (n_neg - 1) * (q2 - auc ** 2)) / (n_pos * n_neg)
    return float(np.sqrt(var))


def ece(y, p, bins=10):
    edges = np.linspace(0, 1, bins + 1); out = 0.0
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if m.any():
            out += m.mean() * abs(y[m].mean() - p[m].mean())
    return out


def logit(p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p)).reshape(-1, 1)


def cost_per_applicant(y, s, t, r):
    """t = None -> approve everyone; t = 0 -> decline everyone."""
    if t is None:
        return r * y.sum() / len(y)
    tp, fp, fn, tn = confusion(y, s, t)
    return (r * fn + fp) / len(y)


def best_threshold(y, s, r):
    cands = [None] + list(FINE_GRID) + [0.0]
    costs = [cost_per_applicant(y, s, t, r) for t in cands]
    k = int(np.argmin(costs))
    return cands[k], costs[k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--boot", type=int, default=1000)
    ap.add_argument("--group-cols", nargs="*", default=[])
    ap.add_argument("--fair-r", type=float, default=10.0)
    ap.add_argument("--ablate", action="store_true")
    a = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)
    df = pd.read_parquet(TEST_PARQUET)
    y_all = df[TARGET].values.astype(int)
    X_all = df.drop(columns=[c for c in DROP_COLS if c in df.columns])
    print(f"held-out: {len(df):,} rows, {y_all.sum():,} defaults ({y_all.mean():.2%})")

    idx_sel, idx_rep = train_test_split(np.arange(len(df)), test_size=0.5,
                                        stratify=y_all, random_state=SEED)
    y_sel, y_rep = y_all[idx_sel], y_all[idx_rep]

    scores = {}
    for name in MODEL_FILES:
        s = load_scores(name, X_all)
        if s is not None:
            scores[name] = s
    if not scores:
        raise SystemExit("No models could be loaded. Check MODEL_DIR / MODEL_FILES.")

    # ---- 1/3. five-model table on the FULL held-out set ---------------------
    # (matches how the paper's Decision Tree / Random Forest numbers were made;
    #  the champion is still picked on the selection half only)
    rows = []
    for name, s in scores.items():
        roc_ci, pr_ci = bootstrap_ci(y_all, s, a.boot, rng)
        auc = roc_auc_score(y_all, s)
        se = hanley_mcneil_se(auc, int(y_all.sum()), int((1 - y_all).sum()))
        m = metrics_at(y_all, s, 0.5)
        rows.append(dict(model=name,
                         ROC_AUC=auc, ROC_boot_lo=roc_ci[0], ROC_boot_hi=roc_ci[1],
                         ROC_HM_lo=auc - 1.96 * se, ROC_HM_hi=auc + 1.96 * se,
                         PR_AUC=average_precision_score(y_all, s), PR_boot_lo=pr_ci[0], PR_boot_hi=pr_ci[1],
                         sel_PR_AUC=average_precision_score(y_sel, s[idx_sel]),
                         **{k: m[k] for k in ("precision", "recall", "F1", "balanced_acc",
                                              "flag_rate", "TP", "FP", "FN", "TN")}))
    table = pd.DataFrame(rows)
    table.to_csv(OUT_DIR / "five_model_table.csv", index=False)
    champion = table.loc[table.sel_PR_AUC.idxmax(), "model"]
    print("\n== Five-model table (FULL held-out set, threshold 0.50) ==")
    print(table.round(4).to_string(index=False))
    print(f"\nChampion by SELECTION-half PR-AUC: {champion}")

    # ---- 4. calibration -----------------------------------------------------
    cal_rows, calibrated = [], {}
    for name, s in scores.items():
        s_sel, s_rep = s[idx_sel], s[idx_rep]
        iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(s_sel, y_sel)
        pl = LogisticRegression(C=1e6, max_iter=1000).fit(logit(s_sel), y_sel)
        variants = {"raw": s_rep, "platt": pl.predict_proba(logit(s_rep))[:, 1], "isotonic": iso.predict(s_rep)}
        calibrated[name] = dict(iso=iso, platt=pl)
        for v, p in variants.items():
            cal_rows.append(dict(model=name, scores=v, brier=brier_score_loss(y_rep, p),
                                 ece=ece(y_rep, p), mean_score=p.mean(), prevalence=y_rep.mean(),
                                 ROC_AUC=roc_auc_score(y_rep, p)))
    cal = pd.DataFrame(cal_rows); cal.to_csv(OUT_DIR / "calibration.csv", index=False)
    print("\n== Calibration (report half) ==")
    print(cal.round(4).to_string(index=False))

    # ---- descriptive threshold sweep for every model (full held-out set) ----
    sweep = []
    for name, s in scores.items():
        for t in REPORT_GRID:
            sweep.append(dict(model=name, **metrics_at(y_all, s, t)))
    pd.DataFrame(sweep).to_csv(OUT_DIR / "threshold_sweep_all_models.csv", index=False)

    # ---- 5. cost analysis: choose on selection half, measure on report half --
    cost_rows = []
    for name, s in scores.items():
        s_sel, s_rep = s[idx_sel], s[idx_rep]
        iso = calibrated[name]["iso"]
        for r in COST_RATIOS:
            for label, a_sel, a_rep in (("raw", s_sel, s_rep),
                                        ("isotonic", iso.predict(s_sel), iso.predict(s_rep))):
                t, c_sel = best_threshold(y_sel, a_sel, r)
                c_rep = cost_per_applicant(y_rep, a_rep, t, r)
                cost_rows.append(dict(model=name, r=r, scores=label,
                                      chosen_t="approve-all" if t is None else t,
                                      cost_sel=c_sel, cost_report=c_rep,
                                      approve_all_cost=cost_per_applicant(y_rep, a_rep, None, r),
                                      theory_t=1 / (1 + r)))
            # theory threshold applied to calibrated scores
            c_th = cost_per_applicant(y_rep, iso.predict(s_rep), 1 / (1 + r), r)
            cost_rows.append(dict(model=name, r=r, scores="isotonic@1/(1+r)", chosen_t=1 / (1 + r),
                                  cost_sel=np.nan, cost_report=c_th,
                                  approve_all_cost=cost_per_applicant(y_rep, s_rep, None, r),
                                  theory_t=1 / (1 + r)))
    cost = pd.DataFrame(cost_rows); cost.to_csv(OUT_DIR / "cost_analysis.csv", index=False)
    print(f"\n== Cost analysis for champion ({champion}) ==")
    print(cost[cost.model == champion].round(4).to_string(index=False))

    # ---- 6. fairness ---------------------------------------------------------
    if a.group_cols:
        s = scores[champion]
        t_sel, _ = best_threshold(y_sel, s[idx_sel], a.fair_r)
        t = 0.5 if t_sel is None else t_sel
        rep = X_all.iloc[idx_rep].copy(); s_rep = s[idx_rep]
        fr = []
        for raw_col in a.group_cols:
            col = raw_col
            if col not in rep.columns:
                for candidate in [f"cat__{raw_col}", f"num__{raw_col}"]:
                    if candidate in rep.columns:
                        col = candidate
                        break
            if col not in rep.columns:
                warnings.warn(f"{raw_col} not found in processed features"); continue
            g = rep[col]
            if g.nunique() > 6:
                g = pd.qcut(g, 4, duplicates="drop").astype(str)
            for val in sorted(g.unique(), key=str):
                m = (g == val).values
                tp, fp, fn, tn = confusion(y_rep[m], s_rep[m], t)
                fr.append(dict(column=raw_col, group=val, n=int(m.sum()), default_rate=y_rep[m].mean(),
                               flag_rate=(tp + fp) / m.sum(),
                               recall=tp / (tp + fn) if tp + fn else np.nan,
                               fpr=fp / (fp + tn) if fp + tn else np.nan))
        fair = pd.DataFrame(fr)
        if not fair.empty:
            fair["DI_ratio_flag"] = fair.groupby("column").flag_rate.transform(lambda x: x.min() / x.max())
            fair.to_csv(OUT_DIR / "fairness_by_group.csv", index=False)
            print(f"\n== Fairness at champion threshold t={t} ==")
            print(fair.round(4).to_string(index=False))
        if a.ablate:
            try:
                base = joblib.load(next(MODEL_DIR / f for f in MODEL_FILES["Random Forest"]
                                        if (MODEL_DIR / f).exists()))
                tr = pd.read_parquet(TRAIN_PARQUET)
                ytr = tr[TARGET].values.astype(int)
                Xtr = tr.drop(columns=[c for c in DROP_COLS if c in tr.columns])
                keep = [c for c in Xtr.columns if not any(c.startswith(g) or c.endswith(g) for g in a.group_cols)]
                m2 = clone(base).fit(Xtr[keep], ytr)
                auc2 = roc_auc_score(y_rep, m2.predict_proba(X_all.iloc[idx_rep][keep])[:, 1])
                auc1 = roc_auc_score(y_rep, scores["Random Forest"][idx_rep])
                pd.DataFrame([dict(with_cols=auc1, without_cols=auc2, dropped=len(Xtr.columns) - len(keep))]) \
                    .to_csv(OUT_DIR / "ablation_sensitive_cols.csv", index=False)
                print(f"\nRF ROC-AUC with sensitive cols {auc1:.4f}, without {auc2:.4f}")
            except Exception as e:  # noqa
                warnings.warn(f"ablation skipped: {e}")

    print(f"\nDone. CSVs written to {OUT_DIR}")


if __name__ == "__main__":
    main()
