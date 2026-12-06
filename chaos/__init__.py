"""Chaos CLI: injects the 16 failure scenarios of spec section 11 into a running app and writes
ground-truth manifests for the evaluation harness. Runs on a laptop or in eval-live.yml, never on
Render, and refuses to run unless `CHAOS_ALLOWED=true`."""
