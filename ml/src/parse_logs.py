#!/usr/bin/env python3
# Copyright (c) 2024-2026 Marvin Ramm - CC BY-NC-SA 4.0, see LICENSING.md
"""Parses the RLG SD card logs into one tidy time series per relay.

Handles both log formats:
  * legacy  (firmware <= 1.1.2, data/logs/legacy/0x<id>_RelayTest.txt):
      "Time  Switches  Load  Fails" every 8 s. `Switches` counts ON *and* OFF,
      so it is halved to get switching cycles (matches data/results.csv).
  * current (firmware >= 1.1.3, data/logs/*_R<n>_Test.txt):
      "Timestamp Date Elapsed_s Switches Fails Event" every 60 s.

Model, load type and firmware validity come from data/results.csv.

Writes ml/build/relays.csv (one row per relay) and ml/build/timeseries.csv.
"""
import re
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[2]
LOG_DIRS = [REPO / "data" / "logs", REPO / "data" / "logs" / "legacy"]
RESULTS = REPO / "data" / "results.csv"
BUILD = REPO / "ml" / "build"


def repair_counters(ts: pd.DataFrame, name: str) -> pd.DataFrame:
    """Fixes two artefacts found in the logs:
    * full counter reset in the middle of a test (e.g. 0xf): later rows are offset
      by the last value before the reset;
    * small step back when a test resumed from the state backup after a power loss
      (e.g. 0xd): rows logged after the backup and then lost are dropped.
    """
    out, off_c, off_f, off_t = [], 0.0, 0, 0
    for r in ts.itertuples(index=False):
        c, f, t = r.cycles + off_c, r.fails + off_f, r.t_s + off_t
        if out and c < 0.5 * out[-1]["cycles"]:                  # hard reset
            off_c, off_f, off_t = out[-1]["cycles"], out[-1]["fails"], out[-1]["t_s"]
            c, f, t = r.cycles + off_c, r.fails + off_f, r.t_s + off_t
            print(f"  [{name}] counter reset at {off_c:.0f} cycles -> offset applied")
        while out and c <= out[-1]["cycles"]:                    # resumed from backup
            out.pop()
        out.append(dict(t_s=t, cycles=c, fails=f, load_temp_c=r.load_temp_c))
    return pd.DataFrame(out)


def parse_file(path: Path):
    lines = path.read_text(errors="replace").splitlines()
    relay_no = int(re.search(r"0x([0-9a-fA-F]+)_", path.name).group(1), 16)
    current = any(l.startswith("# RLG") for l in lines[:5])
    meta = dict(file=str(path.relative_to(REPO)), relay_no=relay_no)
    rows = []

    if current:
        for l in lines:
            if m := re.match(r"#\s*Protection\s*:\s*(\w+)", l):
                meta["zero_cross"] = int(m.group(1).upper() == "ENABLED")
            elif m := re.match(r"#\s*Version\s*:\s*([\d.]+)", l):
                meta["fw"] = m.group(1)
            elif m := re.match(r"#\s*Total Ops\s*:\s*(\d+)", l):
                meta["total_cycles"] = int(m.group(1))
            elif m := re.match(r"#\s*Error Code\s*:\s*(0x\w+)\s*->\s*(.*)", l):
                meta["error_code"], meta["error_text"] = m.group(1), m.group(2).strip()
            elif re.match(r"^\d\d:\d\d:\d\d\t", l):
                p = l.split("\t")
                rows.append(dict(t_s=int(p[2]), cycles=int(p[3]), fails=int(p[4]),
                                 load_temp_c=float("nan")))
    else:
        meta["fw"] = "<=1.1.2"
        for l in lines:
            if m := re.match(r"Relay protection:\s*(\w+)", l):
                meta["zero_cross"] = int(m.group(1).upper() == "ON")
            elif m := re.match(r"Total Switches:\s*(\d+)", l):
                meta["total_cycles"] = round(int(m.group(1)) / 2)
            elif m := re.match(r"Error Code:\s*(0x\w+)\s*->\s*(.*)", l):
                meta["error_code"], meta["error_text"] = m.group(1), m.group(2).strip()
            elif re.match(r"^\d+\t\d+\t[\d.]+\t\d+$", l):
                p = l.split("\t")
                rows.append(dict(t_s=int(p[0]), cycles=int(p[1]) / 2, fails=int(p[3]),
                                 load_temp_c=float(p[2])))

    ts = repair_counters(pd.DataFrame(rows), path.name)
    failed = "error_code" in meta
    if not failed:            # stopped without failure -> right-censored
        meta["total_cycles"] = float(ts.cycles.iloc[-1])
    elif ts.cycles.iloc[-1] < meta["total_cycles"]:
        # the final (40th) fail is only in the footer -> append it
        ts.loc[len(ts)] = dict(t_s=ts.t_s.iloc[-1], cycles=meta["total_cycles"], fails=40,
                               load_temp_c=float("nan"))
    meta.update(failed=int(failed), n_rows=len(ts))
    ts.insert(0, "relay_no", relay_no)
    return meta, ts


def main():
    info = pd.read_csv(RESULTS).set_index("relay_no")
    metas, series = [], []
    for d in LOG_DIRS:
        for f in sorted(d.glob("*.txt")):
            m, ts = parse_file(f)
            r = info.loc[m["relay_no"]]
            m.update(model=r.model, rc=int(r.load == "capacitive"),
                     firmware_valid=int(r.firmware_valid == "yes"),
                     cycles_in_results_csv=int(r.cycles))
            metas.append(m)
            series.append(ts)

    relays = pd.DataFrame(metas).sort_values("relay_no").reset_index(drop=True)
    ts = pd.concat(series, ignore_index=True)
    assert (ts.groupby("relay_no").fails.diff().fillna(0) >= 0).all(), "fail counter decreased"

    mism = relays[(relays.total_cycles - relays.cycles_in_results_csv).abs() > 1]
    for _, r in mism.iterrows():
        print(f"  NOTE relay #{r.relay_no}: log says {r.total_cycles:.0f} cycles, "
              f"results.csv says {r.cycles_in_results_csv}")

    BUILD.mkdir(parents=True, exist_ok=True)
    relays.to_csv(BUILD / "relays.csv", index=False)
    ts.to_csv(BUILD / "timeseries.csv", index=False)
    cols = ["relay_no", "model", "zero_cross", "rc", "fw", "failed", "total_cycles", "error_code"]
    print(relays[cols].to_string(index=False))


if __name__ == "__main__":
    main()
