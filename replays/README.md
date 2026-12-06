# Replay seeds

Recorded investigations shown on the live demo's Replays page. Each `*.json` file holds one
incident with its alerts, hypotheses, evidence, agent steps, proposal, approval, action and
postmortem, redacted on export, with approvers anonymised.

```sh
uv run python -m app.replays export INC-0042   # writes replays/INC-0042.json
make seed-replays                              # loads every file (idempotent)
make seed-replays ARGS="--replace"             # reloads them
```

`make seed` loads them too. On load, human IDs get an `R-` prefix and alert fingerprints a
`replay:` prefix, so seeds never collide with live incidents.
