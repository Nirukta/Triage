# Problems after a schema migration

Component: Postgres schema, deploys. Symptom family: latency, errors.

## Symptoms
- After a deploy with a migration, some queries slow down sharply or fail with missing column or relation errors.
- Retrieval or listing endpoints degrade while others are fine.

## Likely causes
- A migration dropped or changed an index or column that hot queries need.
- Code and schema are out of step (a contract step ran before all code stopped using the column).

## Checks
1. `list_migrations` with `compare_deploys` for the suspect deploy: which operations ran.
2. Slow trace spans: which statement got slower; does it filter on the affected table?
3. Error templates mentioning the table or column.

## Safe actions
- Roll back the deploy. The rollback first downgrades the schema to the target's head, which restores what the migration removed.

## Avoid
- Manual schema edits outside migrations.
