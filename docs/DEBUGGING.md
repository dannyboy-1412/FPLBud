# Finding and reproducing an issue

Needs Docker, uv and pnpm.

## 1. Look

```bash
uv run python scripts/investigate.py                     # everything that failed in the last 24 hours
uv run python scripts/investigate.py --since 3d
uv run python scripts/investigate.py logs "text"         # search the logs; --errors, --user <account id>
uv run python scripts/investigate.py trace <trace id>    # one request, from page to database
uv run python scripts/investigate.py turn <turn id>      # one chat answer: question, lookups, answer, logs
```

These read production and write nothing. `--local` reads the replica instead. A source that cannot be read says `NOT CONNECTED`, and the rest still runs.

| Reported | Start with |
|---|---|
| A page shows an error | No arguments, then `trace` on the failing line |
| A chat answer is wrong, slow or missing | `turn`. The id is in the `chat_turns` rows and in log lines as `turn=` |
| Numbers look old | No arguments: `API status` has the last ingest, and failed jobs are listed |
| It only happens to one person | `logs --user <account id>` |

Every API response carries `X-Trace-Id`, visible in the browser's network tab.

## 2. Reproduce

```bash
uv run python scripts/replica.py up            # first run downloads images and copies production's data
uv run python scripts/replica.py sync          # fresh copy; replaces the local rows
uv run python scripts/replica.py web           # production build on localhost:3000; --dev for next dev
uv run python scripts/replica.py users         # the copied accounts
uv run python scripts/replica.py login <id>    # prints a link that signs the site in as that account
uv run python scripts/replica.py run -- uv run python scripts/run_sql.py db/migrations/018_example.sql
uv run python scripts/replica.py down
```

`up` rebuilds the API from the working tree, so run it again after a change to `api/` or `fplcore/`. `run` gives any command the replica's settings, which makes it the way to rehearse a migration or an ingest job.

What matches production: the Dockerfile, `APP_ENV=production`, a 512 MB memory limit, Postgres 17, Supabase Auth, and the schema and rows themselves. Account ids are the same, so an id in a production log finds the same account locally.

What does not:

- Accounts have made-up emails and names, and sign in with a password instead of Google.
- Chat text is copied, with email addresses removed. A saved FPL team id is copied too, and FPL's public site shows that team's manager name.
- Live prices, scores and FPL lookups come from the real FPL API. Chat calls the real model and costs money.
- Chat limits set only in Render's dashboard are not known here. The defaults in `settings.py` apply.

All ports listen on this machine only. Never set `TEST_DATABASE_URL` to the replica: the test loader drops its schemas.

## How logs and traces are made

The API, ingest and the web app use OpenTelemetry. `fplcore/telemetry.py` and `web/instrumentation.ts` set it up. With no `OTEL_EXPORTER_OTLP_ENDPOINT`, logs go to stdout only.

| Service | Set the two `OTEL_EXPORTER_OTLP_*` values in |
|---|---|
| `fplbud-api` | Render, environment |
| `fplbud-web` | Vercel, environment variables (Production) |
| `fplbud-ingest` | GitHub, Actions secrets |

Both values come from Grafana Cloud: open the stack in the portal, then OpenTelemetry > Configure. Paste them without the surrounding quotes. `Basic ` and `Basic%20` in the headers value both work.

`investigate.py` reads them back through `GRAFANA_URL` (the stack's own address, `https://<stack>.grafana.net`) and `GRAFANA_TOKEN` in `.env`. The token is a service account token, made in Grafana under Administration > Users and access > Service accounts. It only needs the Viewer role. The free plan keeps logs and traces for 14 days, so `--since` finds nothing older there.

Not covered: an API that dies before it starts, or is killed for memory, logs nothing itself. Render's own log and events page has those. Browser errors are recorded for signed-in users only.
