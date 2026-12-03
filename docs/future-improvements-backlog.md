# Deferred Discover maintenance

- **Stale pinned legacy argv fixture** — `tests/test_d3f_define_modes.py` and
  its expected-argv fixture still expect the pre-`-Wno-fatal` command. The
  exact assertion fails on Phase 8 base `dcec7fe` and on the reviewed 8C
  child; the flag was added earlier as the approved standard Verilator lint
  input. Refresh the historical pin with reviewed current-command evidence
  while preserving its strict/legacy behavior check. Priority: low. Suggested
  checkpoint: next Discover test-maintenance or integration checkpoint.
