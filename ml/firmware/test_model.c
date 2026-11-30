// Copyright (c) 2024-2026 Marvin Ramm - CC BY-NC-SA 4.0, see LICENSING.md
/* Host test: checks that the C inference matches the Python output (float rounding only)
 * and replays the full life of relay #24 as an online simulation.
 *   gcc -O2 -Wall -o test_model test_model.c -lm && ./test_model ../build/timeseries.csv */
#include <stdio.h>
#include <stdlib.h>
#include "relay_rul_model.h"
#include "test_vectors.h"

int main(int argc, char **argv)
{
    float maxerr = 0;
    for (int i = 0; i < N_TV; i++) {
        float e = fabsf(rul_mlp_forward(TV[i]) - TV[i][RUL_N_IN]);
        if (e > maxerr) maxerr = e;
    }
    printf("test vectors: %d, max |C - Python| = %.2e (log10)\n", N_TV, maxerr);
    printf("parameter flash: %u bytes, state RAM: %u bytes per relay\n",
           (unsigned)(sizeof(RUL_W1) + sizeof(RUL_B1) + sizeof(RUL_W2) + sizeof(RUL_B2)),
           (unsigned)sizeof(relay_state_t));

    if (argc < 2) return maxerr > 1e-4f;
    /* online simulation: replay relay #24 cycle by cycle (note: #24 is in the training set) */
    FILE *f = fopen(argv[1], "r");
    if (!f) { perror(argv[1]); return 1; }
    char line[256];
    relay_state_t s; relay_init(&s, 0, 0);
    unsigned prev_n = 0, prev_k = 0, alarm_at = 0, last_print = 0;
    if (!fgets(line, sizeof line, f)) return 1; /* header */
    while (fgets(line, sizeof line, f)) {
        int nr; double t, cyc; int k;
        if (sscanf(line, "%d,%lf,%lf,%d", &nr, &t, &cyc, &k) != 4 || nr != 24) continue;
        while (prev_n < (unsigned)cyc) { relay_on_cycle(&s); prev_n++; }
        while (prev_k < (unsigned)k && k < (int)RUL_MAX_FAILS) { relay_on_fail(&s); prev_k++; }
        if (k >= (int)RUL_MAX_FAILS) break;
        float rul = relay_predict_rul(&s);
        if (!alarm_at && relay_alarm(&s, rul)) alarm_at = s.n;
        if (s.n - last_print >= 2000 || (alarm_at == s.n && alarm_at)) {
            printf("  n=%6u  fails=%2u  predicted RUL=%8.0f  true=%6u  health=%5.1f %%%s\n", s.n, s.k,
                   rul, 19890u - s.n, relay_health_pct(&s), alarm_at == s.n ? "  <-- ALARM" : "");
            last_print = s.n;
        }
    }
    fclose(f);
    printf("relay #24: failed at 19890, first alarm at %u -> %u cycles of warning\n",
           alarm_at, alarm_at ? 19890u - alarm_at : 0u);
    return maxerr > 1e-4f;
}
