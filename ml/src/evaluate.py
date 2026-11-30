#!/usr/bin/env python3
# Copyright (c) 2024-2026 Marvin Ramm - CC BY-NC-SA 4.0, see LICENSING.md
"""Leave-one-relay-out (LORO) cross-validation.

Each failed APAN3105 is held out once: the model is trained on all other relays and
evaluated on the full time series of the held-out one. With ~20 specimens this is
the only honest way to estimate how well the model generalises to a NEW relay.

Compared models:
  prior   group median lifetime (zero-crossing on/off, load R/RC) minus current cycles
          -> plain statistics, no ML (baseline)
  ridge   linear model (8 parameters)
  tree3   decision tree, depth 3 (<= 8 leaves)
  mlp8    tiny neural network 7-8-1 (73 parameters)

Writes ml/results/loro_per_relay.csv and ml/results/loro_summary.csv.
"""
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.neural_network import MLPRegressor
from sklearn.tree import DecisionTreeRegressor

from features import FEATURES, build_dataset

warnings.filterwarnings("ignore")
RESULTS = Path(__file__).resolve().parents[1] / "results"
LOG2 = np.log10(2)
ALARM_FRAC, ALARM_MIN = 0.10, 200


class PriorModel:
    """Group median lifetime -> RUL = max(median - n, 0.1 * n)."""

    def fit(self, life):
        self.med = life.groupby(["zero_cross", "rc"]).N.median().to_dict()
        self.glob = life.N.median()
        return self

    def predict(self, X):
        out = []
        for zc, rc, ln in zip(X.zero_cross, X.rc, X.log_n):
            n = 10 ** ln - 1
            m = self.med.get((zc, rc), self.med.get((zc, 0), self.glob))
            out.append(np.log10(max(m - n, 0.1 * n, 1)))
        return np.array(out)


def make_models():
    return {
        "prior": PriorModel(),
        "ridge": Ridge(alpha=1.0),
        "tree3": DecisionTreeRegressor(max_depth=3, min_samples_leaf=40, random_state=0),
        "mlp8": MLPRegressor(hidden_layer_sizes=(8,), activation="relu", alpha=1e-2,
                             max_iter=3000, random_state=0, learning_rate_init=3e-3),
    }


def weights(d):
    """Every relay gets the same total weight, regardless of its log length."""
    return 1.0 / d.groupby("relay_no").relay_no.transform("size").to_numpy()


def fit(name, model, tr):
    if name == "prior":
        return model.fit(tr.groupby("relay_no")[["zero_cross", "rc", "N"]].first())
    if name == "mlp8":  # MLPRegressor has no sample_weight -> weighted resampling
        rng = np.random.default_rng(0)
        w = weights(tr)
        idx = rng.choice(len(tr), size=6000, p=w / w.sum())
        return model.fit(tr.iloc[idx][FEATURES], tr.iloc[idx].y)
    return model.fit(tr[FEATURES], tr.y, sample_weight=weights(tr))


def alarm_stats(te, pred):
    """Alarm as soon as predicted RUL < 10 % of the cycles so far (at least 200)."""
    thr = np.maximum(ALARM_FRAC * te.cycles.to_numpy(), ALARM_MIN)
    a = (10 ** pred) < thr
    N = te.N.iloc[0]
    if not a.any():
        return dict(alarm=False, lead_cycles=0, lead_pct=0.0, alarm_class="missed")
    n0 = te.cycles.to_numpy()[np.argmax(a)]
    lead, pct = int(N - n0), 100 * (N - n0) / N
    cls = "missed" if lead < 100 else ("too early" if pct > 50 else "in time")
    return dict(alarm=True, lead_cycles=lead, lead_pct=round(pct, 1), alarm_class=cls)


def loro(d, train_filter, label):
    pool = d[train_filter(d) & (d.failed == 1) & (d.model == "APAN3105")]
    res = []
    for nr in sorted(pool.relay_no.unique()):
        tr, te = pool[pool.relay_no != nr], d[d.relay_no == nr]
        for name, m in make_models().items():
            p = fit(name, m, tr).predict(te[FEATURES])
            err = np.abs(p - te.y.to_numpy())
            pre = te.fails.to_numpy() == 0
            res.append(dict(setup=label, model=name, relay_no=nr,
                            zero_cross=te.zero_cross.iloc[0], rc=te.rc.iloc[0], N=te.N.iloc[0],
                            mae_log=err.mean(),
                            mae_log_before_1st_fail=err[pre].mean() if pre.any() else np.nan,
                            mae_log_after_1st_fail=err[~pre].mean() if (~pre).any() else np.nan,
                            within_x2=(err < LOG2).mean(), **alarm_stats(te, p)))
    return pd.DataFrame(res)


def main():
    _, d = build_dataset()
    res = pd.concat([loro(d, lambda x: x.relay_no > 0, "all logs"),
                     loro(d, lambda x: x.firmware_valid == 1, "firmware >= 1.1.4 only")])
    RESULTS.mkdir(exist_ok=True)
    res.round(4).to_csv(RESULTS / "loro_per_relay.csv", index=False)

    summ = (res.groupby(["setup", "model"])
               .agg(relays=("relay_no", "nunique"), mae_log=("mae_log", "mean"),
                    mae_before_1st_fail=("mae_log_before_1st_fail", "mean"),
                    mae_after_1st_fail=("mae_log_after_1st_fail", "mean"),
                    within_x2=("within_x2", "mean"),
                    alarm_in_time=("alarm_class", lambda c: (c == "in time").mean()),
                    alarm_too_early=("alarm_class", lambda c: (c == "too early").mean()),
                    alarm_missed=("alarm_class", lambda c: (c == "missed").mean()),
                    median_lead_pct=("lead_pct", "median")))
    summ.insert(2, "mean_error_factor", 10 ** summ.mae_log)
    summ = summ.round(3)
    summ.to_csv(RESULTS / "loro_summary.csv")
    print(summ.to_string())


if __name__ == "__main__":
    main()
