-- Expected points per player and gameweek, assuming the player is available.
-- Apply before deploying the code that reads them, then run the metrics ingest:
-- a row without expected_points is treated as not computed yet.
set search_path = fpl, public;

alter table player_metrics
  add column if not exists expected_points  numeric(6,3),
  add column if not exists expected_minutes numeric(5,1);
