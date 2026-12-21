-- Previous seasons match by match, for head-to-head and multi-season chat answers.
-- Filled by `python -m ingest.run past_seasons`.
set search_path = fpl, public;
create table if not exists past_teams (
  season_id     text not null,                 -- '2025/26'
  team_id       smallint not null,             -- that season's id
  code          integer not null,              -- same as teams.code
  name          text not null,
  short_name    text not null,
  primary key (season_id, team_id)
);
create index if not exists past_teams_code_idx on past_teams (code);

create table if not exists past_fixtures (
  season_id     text not null,
  id            integer not null,
  event         smallint,
  kickoff_time  timestamptz,
  home_code     integer not null,
  away_code     integer not null,
  home_score    smallint,
  away_score    smallint,
  home_difficulty smallint,
  away_difficulty smallint,
  primary key (season_id, id)
);
create index if not exists past_fixtures_home_idx on past_fixtures (home_code);
create index if not exists past_fixtures_away_idx on past_fixtures (away_code);

create table if not exists player_past_matches (
  season_id     text not null,
  player_code   integer not null,              -- same as players.code
  fixture_id    integer not null,
  round         smallint not null,
  position_id   smallint not null,
  team_code     integer not null,
  opponent_code integer not null,
  was_home      boolean not null,
  minutes       smallint not null,
  starts        smallint not null,
  total_points  smallint not null,
  goals_scored  smallint not null,
  assists       smallint not null,
  clean_sheets  smallint not null,
  goals_conceded smallint not null,
  bonus         smallint not null,
  saves         smallint not null,
  defensive_contribution smallint,             -- null before 2025/26
  expected_goals   numeric(5,2),               -- null before 2022/23
  expected_assists numeric(5,2),
  value         smallint not null,
  primary key (season_id, player_code, fixture_id)
);
create index if not exists player_past_matches_player_idx on player_past_matches (player_code, opponent_code);

alter table past_teams enable row level security;
alter table past_fixtures enable row level security;
alter table player_past_matches enable row level security;
