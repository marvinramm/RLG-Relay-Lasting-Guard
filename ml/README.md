# Relay lifetime prediction (TinyML feasibility study)

Can a microcontroller tell **when its relay is about to fail**? This folder trains a tiny neural
network on the RLG test logs. The network estimates the *remaining useful life* (RUL) of a relay
from the history of its weld events and raises a "replace soon" alarm. It is exported as a single
C header that runs on any MCU (ESP32, STM32, even AVR).

| | |
|---|---|
| Network | 7 inputs → 8 ReLU → 1 output, output = log10(RUL) |
| Parameters | 73 floats = **292 bytes flash** |
| State per relay | **176 bytes RAM** (counters + ring buffer of the last 40 events) |
| Compute | ~70 multiply-adds + 5 `log10f` per prediction |
| C vs. Python | max. difference 1e-6 (200 test vectors) |

> **Bottom line:** the idea works, but this dataset only supports a proof of concept. For relays with
> random switching under resistive load, the RUL estimate is within roughly ×1.5–2 and the alarm comes
> 10–30 % of the life ahead of the failure. For zero-crossing and capacitive loads there are too few
> failed specimens to learn anything reliable. See [Limitations](#limitations).

## Quick start

```bash
pip install -r ml/requirements.txt
python ml/src/parse_logs.py      # data/logs/**  -> ml/build/relays.csv, timeseries.csv
python ml/src/evaluate.py        # leave-one-relay-out comparison -> ml/results/loro_*.csv
python ml/src/train_export.py    # final model -> ml/firmware/relay_rul_model.h, figure

cd ml/firmware
gcc -O2 -Wall -o test_model test_model.c -lm && ./test_model ../build/timeseries.csv
```

Run the commands from the repository root.

## Use it on the MCU

```c
#include "relay_rul_model.h"

relay_state_t k1;
relay_init(&k1, /*zero_cross=*/1, /*capacitive=*/0);

void after_switching_cycle(bool weld_detected) {
    relay_on_cycle(&k1);
    if (weld_detected) relay_on_fail(&k1);      // contact closed without being driven
    float rul    = relay_predict_rul(&k1);       // cycles left
    float health = relay_health_pct(&k1);        // 100 % = new ... 0 % = end of life
    report_to_smart_home(health);                // e.g. as a sensor entity / Matter attribute
    if (relay_alarm(&k1, rul)) show_warning();   // RUL < 10 % of cycles so far (min. 200)
}
```

`relay_health_pct()` is the share of the total life that is predicted to be left:
`health = RUL / (cycles so far + RUL)`. The alarm corresponds to a health below ≈ 9 %.

![Remaining life in percent](results/health_percent.png)

The model needs the same weld detection as the test bench: a voltage sense *behind* the contact.
Without it, there is no input signal.

## Data

All 24 SD card logs in [`data/logs/`](../data/logs) cover relays #3 to #30:
19 failed APAN3105, 4 APAN3105 stopped without failure (censored) and 1 SRD-05VDC-SL-C.

- The logs of the earlier firmware versions (#3 to #21) are in [`data/logs/legacy/`](../data/logs/legacy).
  They are **not** used for the lifetime statistics of the thesis because their cycle timing differs.
- They are still useful here: the model learns how weld events build up before the end of life,
  which is a property of the contact rather than of the cycle timing.
- The "firmware ≥ 1.1.4 only" rows below show the result without them.

Each log row only contains **cycles, fail counter** and, in legacy logs, the load temperature.
Switch times and contact resistance were measured before and after each test only, so they are
not available as a time series.

Issues found and handled by the parser:

- Legacy firmware counts ON **and** OFF as a switch, so the count is halved. The result then matches `data/results.csv`.
- **#9:** the log says 17 035 / 2 = **8 518** cycles, while `results.csv` (and table 11 of the thesis) say **5 818**.
  The runtime of 12 222 s only fits 8 518 (≈ 0.70 cycles/s like the other legacy runs), so this is most likely a typo.
- `DONE_0x12…` and `DONE_0x13…` carry relay ID 0x14 / 0x15 in their header. The cycle counts prove they are #18 and #19 (the file names are right).
- `0xf` (#15) has a counter reset mid-test. `0x5`, `0x8` and `0xd` step back a few cycles where the test
  resumed from the state backup after a power loss. Both cases are repaired in `repair_counters()`.

## Features

All features are computable online with a few counters ([`features.py`](src/features.py) and the C header are identical):

| Feature | Meaning |
|---|---|
| `zero_cross`, `rc` | zero-crossing switching on/off, capacitive load |
| `log_n` | log10(cycles) |
| `log_k` | log10(weld events) |
| `log_since1` | log10(cycles since the first weld event) |
| `log_sinceL` | log10(cycles since the last weld event) |
| `log_rate` | log10(weld events within the last 1000 cycles) |

## Results

**Leave-one-relay-out:** every relay is predicted by a model that has never seen it.
With ~20 specimens, any other split would overstate the accuracy.

| Model (all logs, 19 relays) | Mean error factor of RUL | Alarm in time | Too early (> 50 % life left) | Missed |
|---|---:|---:|---:|---:|
| Group statistics (no ML) | 4.5× | 37 % | 11 % | 53 % |
| Linear model | 3.3× | 68 % | 5 % | 26 % |
| Decision tree, depth 3 | 3.0× | 42 % | 16 % | 42 % |
| **7-8-1 network (exported)** | 3.9× | **74 %** | **5 %** | **21 %** |

Full numbers, including the "firmware ≥ 1.1.4 only" run, are in
[`results/loro_summary.csv`](results/loro_summary.csv) and [`results/loro_per_relay.csv`](results/loro_per_relay.csv).

![Leave-one-relay-out predictions](results/loro_predictions.png)

- **Resistive, random switching** (most examples): the remaining life is estimated within about ×1.5–2.
  #24 gets its alarm at 16 540 cycles and fails at 19 890.
- **Zero-crossing and capacitive:** off by ×5–50. There are only 3 valid failures with zero-crossing switching
  (208 k, 468 k, 1.3 M cycles) and 2 capacitive logs.
- **Before the first weld event**, no model can know more than the group statistics: there is no signal yet.
  The network adds value once the first events appear.
- **Unseen relays** ([`results/unseen_relays.csv`](results/unseen_relays.csv)):
  - SRD-05VDC-SL-C (#30, a different model): error ×1.6, alarm 3 200 cycles ahead of the failure.
  - Stopped relays #5, #8 and #15: no false alarm.
  - #13 had 34 fails when it was stopped and does raise an alarm, which is correct.

## Limitations

1. **Sample size.** 19 failures, only 8 of them with firmware ≥ 1.1.4. Every number above has a wide uncertainty.
2. **The only time-series signal is the fail counter, which also defines the end of life** (40 fails).
   The network essentially learns "weld events accumulate, the end is near". That is physically sound,
   because welds really do precede the failure, but it is a thin basis.
3. Some relays go from < 10 to 40 fails within a few dozen cycles (#7, #18, #19, #23, #25, #28).
   This signal cannot predict such sudden failures.
4. #11 and #12 ended with "does not trigger" instead of welding and are kept as failures.

## Next steps

The model and the pipeline are built so that new log columns only need to be added in `features.py`.
The most promising additional signals, all of which the bench can measure per cycle:

- **Release time per cycle.** Its spread grows from 7 % to 25 % over the life of a relay. This is probably
  the strongest wear signal, but it is currently only logged before and after a test.
- **Contact voltage drop** while closed, e.g. every 1 000 cycles (in-situ contact resistance).
- **Bounce / arc duration** and **coil current**.
- **More failed specimens per group**, especially with zero-crossing switching.
