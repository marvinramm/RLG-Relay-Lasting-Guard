#!/usr/bin/env python3
# Copyright (c) 2024-2026 Marvin Ramm - CC BY-NC-SA 4.0, see LICENSING.md
"""Features for remaining-useful-life (RUL) estimation.

Every feature can be computed ONLINE on a microcontroller with a few counters and
a ring buffer of past fail events (see ml/firmware/relay_rul_model.h):

  zero_cross  zero-crossing switching enabled (0/1)
  rc          capacitive load (0/1)
  log_n       log10(cycles + 1)
  log_k       log10(fail events + 1)     fail event = contact closed without being driven
  log_since1  log10(cycles since first fail + 1), 0 before the first fail
  log_sinceL  log10(cycles since last fail + 1),  0 before the first fail
  log_rate    log10(fails within the last 1000 cycles + 1)

Target: y = log10(RUL), RUL = cycles left until end of life (40th fail).
"""
from pathlib import Path

import numpy as np
import pandas as pd

BUILD = Path(__file__).resolve().parents[1] / "build"
FEATURES = ["zero_cross", "rc", "log_n", "log_k", "log_since1", "log_sinceL", "log_rate"]
RATE_WINDOW = 1000
MAX_FAILS = 40


def relay_features(s: pd.DataFrame, zero_cross: int, rc: int, n_points: int | None = 150):
    """Features along one relay's time series (past only, no look-ahead)."""
    cyc = s.cycles.to_numpy(float)
    k = s.fails.to_numpy(int)
    # reconstruct fail event positions (resolution = log interval)
    ev, prev = [], 0
    for c, kk in zip(cyc, k):
        ev += [c] * (kk - prev)
        prev = kk
    ev = np.array(ev)

    rows = []
    for c, kk in zip(cyc, k):
        if kk >= MAX_FAILS:
            break
        e = ev[:kk]
        rows.append(dict(
            cycles=c, fails=kk, zero_cross=zero_cross, rc=rc,
            log_n=np.log10(c + 1),
            log_k=np.log10(kk + 1),
            log_since1=np.log10(c - e[0] + 1) if kk else 0.0,
            log_sinceL=np.log10(c - e[-1] + 1) if kk else 0.0,
            log_rate=np.log10(np.sum(e > c - RATE_WINDOW) + 1),
        ))
    f = pd.DataFrame(rows)
    if n_points and len(f) > n_points:
        # log-spaced sample points + EVERY row with a new fail event
        idx = np.unique(np.geomspace(1, len(f), n_points).astype(int) - 1)
        ev_rows = np.flatnonzero(np.diff(f.fails.to_numpy(), prepend=0) > 0)
        f = f.iloc[np.union1d(idx, ev_rows)]
    return f.reset_index(drop=True)


def build_dataset(n_points=150):
    relays = pd.read_csv(BUILD / "relays.csv")
    ts = pd.read_csv(BUILD / "timeseries.csv")
    out = []
    for _, r in relays.iterrows():
        f = relay_features(ts[ts.relay_no == r.relay_no], int(r.zero_cross), int(r.rc), n_points)
        for c in ["relay_no", "model", "failed", "firmware_valid"]:
            f[c] = r[c]
        f["N"] = r.total_cycles
        f["rul"] = (r.total_cycles - f.cycles).clip(lower=1)
        f["y"] = np.log10(f.rul)
        out.append(f)
    return relays, pd.concat(out, ignore_index=True)
