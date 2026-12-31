# Working on FPLBud

- Where code lives: `.cursor/rules/codebase-map.mdc`. Read the rule for a package before editing it.
- Local `.env` points at the **production** database. Do not start the API or an ingest job with it to try something out. Use the replica: `uv run python scripts/replica.py up`.
- When an issue is reported, look before guessing: run `uv run python scripts/investigate.py`, follow the trace or turn it names, then reproduce it in the replica. The steps are in `docs/DEBUGGING.md`.
- Logs never hold what a user asked or was answered, emails or tokens. Ids are fine.
