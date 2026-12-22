---
name: captaincy
description: Captain and vice-captain picks, triple captain timing, and safe versus differential armbands.
---
# Captaincy

## Method
1. The captain is the highest expected points for this gameweek, not the best player in general.
   Start from the projections, then check the inputs that move them:
   - Minutes security. A player who might be rested or benched loses the most here.
   - Fixture. Home against a weak defence beats away at a strong one. A double gameweek usually wins.
   - Attacking threat: xGI per 90, shots, penalties and set pieces.
2. A gap under 0.5 projected points is a close call. Then the tie-breakers are minutes security
   first, then fixture, then how many managers own him (see the ownership point below).
3. The vice-captain should be a starter whose match kicks off after the captain's when possible,
   and who is very likely to play.
4. Ownership matters for rank. A highly owned captain protects rank; a less owned one gains rank
   only if he outscores the popular pick. Default to expected points. Mention the crowd pick in one
   clause when it differs, and go against it only when the gap is close or the user is chasing.
5. Triple Captain is strongest on a double gameweek for a nailed premium, or on a single fixture
   that is clearly the best of the season. Otherwise save it.

## Tools
- get_captain_options first. It returns the top picks, the saved plan's captain, the crowd pick
  and triple-captain advice.
- For the top two, analyse_matchup(team, opponent) if the fixture decides it, in the same round.
- compare_players(player_ids, horizon) when the user names two or three candidates.
- Team news on a doubt: search_news.

## Answer
"Captain X, vice Y." Then the reason in one line, the one risk, and the crowd pick if different.
