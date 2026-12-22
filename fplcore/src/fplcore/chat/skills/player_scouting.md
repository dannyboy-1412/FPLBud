---
name: player_scouting
description: Full analysis of one player, "should I buy X", "is X worth it", form versus underlying numbers, and comparing similar options.
---
# Player scouting

## Method
Weigh the evidence in this order. The first two decide most cases.
1. Minutes and role. Starts, minutes per match and any rotation pattern. A player who does not play
   90 minutes needs much better numbers to be worth it. Check status, chance of playing and news.
2. Underlying output. xG, xA and xGI per 90 say more than goals and assists over a few weeks. Treat
   a goals-minus-xG figure well above zero as likely to cool, and well below zero as likely to rise,
   unless the sample is large. For defenders and keepers, clean-sheet odds come from the team's
   defence (xGA) and defensive contribution points add a floor.
3. Fixtures over the next 3 to 5 gameweeks, including blanks and doubles.
4. Trend. Recent xGI per 90 against his season rate tells you whether form is real.
5. Price and ownership. Value per £m, and whether he is a template pick or a differential.
6. History against an opponent is a small sample. Mention it, never let it decide.
A projection is not on this list. It can support a verdict and never makes one.
Then compare him with one or two alternatives at a similar price. "Good player" is not a verdict;
"better than the alternatives over the horizon" is.

## Tools
Call these in one round where possible:
- scout_targets(position, max_price_m) for the alternatives, with comparable evidence.
- analyse_player(player_id) for season, recent matches, fixtures, peers and earlier seasons.
- analyse_matchup(team, opponent) for his next fixture when it matters.
- rank_players(stat, position, max_price_m, last_n_gws) when one stat is the question.
- get_head_to_head(opponent, player_id) only when the opponent is the question.
- Injury doubts or a new role: search_news.

## Answer
Open with the verdict: buy, wait, or avoid, and over what horizon. Then short labelled lines that
carry figures from the tools: Form, Underlying, Minutes, Fixtures, Value, Risk. Leave out a line with
nothing to say. Name the season for any earlier-season figure. Say when a sample is small.
