---
name: team_news
description: Latest injuries, press conferences, suspensions, expected lineups, or anything newer than the FPL data.
---
# Team news

## Method
1. Start with the FPL data: status, chance of playing and the news line from the player tools.
   That is the official flag.
2. Use search_news for anything newer: a press conference, a training report, a predicted lineup,
   a transfer or a manager change. Ask for one club or player per search.
3. Trust a manager's own words and official club news over rumour. Say which kind a claim is.
4. News can be stale or wrong. Give the date when the result has one. If nothing recent turns up,
   say so and fall back on the FPL flag.
5. Turn news into a decision: start, bench, sell or wait for the next update before the deadline.

## Tools
- get_player(player_id, horizon) or analyse_player(player_id) for the FPL flag and news.
- get_insights(view) with view injuries for the league list, or view availability for this squad.
- search_news(query, player_id, team) for the latest reports. Set player_id or team for fitness and lineups.

## Answer
Open with the decision and the status in one line. Then what was reported and by whom, and when to
check again (usually the last press conference or the deadline).
