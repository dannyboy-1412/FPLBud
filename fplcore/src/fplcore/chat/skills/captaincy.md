---
name: captaincy
description: Captain and vice-captain picks, triple captain timing, and safe versus differential armbands.
---
# Captaincy

## Method
1. The armband doubles a score, so you want ceiling: the player most likely to score 10 or more.
   Look for, in this order:
   - Chances. The highest xgi90, and whether xgi90_recent holds it up.
   - Penalties. The taker has a route to points that nobody else has.
   - The opponent. A side that allows a lot of xG, more so when he plays at home. A double gameweek usually wins.
   - Minutes. A player who comes off at 60 loses the late goals.
   - Hauls so far this season. Some players score often, others only steadily.
   Forwards and attacking midfielders have the ceiling. A defender almost never deserves the armband, and one
   haul last week is not a reason: ask whether his chances and minutes make the case without it.
2. An elite forward is the default, even away and even after a blank. You need a real reason to go past him:
   an injury doubt, a top defence, or someone else with better chances and a much weaker opponent.
3. Know the crowd. When most managers captain one player, going elsewhere is a bet against him. If you
   are protecting a rank, match them. If you are chasing, go against them when your pick is nearly as good.
4. The vice-captain must be very likely to start. He only matters if the captain does not play.
5. Triple Captain: a nailed premium with a double gameweek, or the best single fixture you expect all season.

## Tools
- get_captain_options() first. ceiling grades the chance of a big score from 1 to 5. Use it to see who to compare,
  then decide on the evidence. team_page is what the Team page suggests; if you differ, say why.
- analyse_matchup(team, opponent) when the opponent decides it between two players.
- search_news(query, player_id) for the player you are about to name.

## Answer
"Captain X, vice Y." Then why his ceiling is the highest, with the figures. Then the opponent, the one risk,
the best argument for the next man, and the crowd's pick if it is someone else.
