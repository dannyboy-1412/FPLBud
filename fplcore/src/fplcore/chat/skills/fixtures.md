---
name: fixtures
description: Fixture runs and swings, which teams to target or avoid, blank and double gameweeks, and match previews.
---
# Fixtures

## Method
1. Fixture difficulty ratings are a rough guide. Check them against the opponent's real numbers:
   goals and xG conceded for attackers, goals and xG scored for defenders.
2. Home and away splits matter. Some sides are much stronger at home.
3. Look at runs, not single matches. Three or four kind fixtures in a row are worth a transfer; one
   is usually not. A fixture swing is when a team's run turns from hard to easy, or back.
4. Blanks and doubles beat difficulty. A double with two average fixtures usually outscores one easy
   fixture. A blank scores zero.
5. Club form over the last six matches says more than the table early in the season.

## Tools
- get_fixtures(view, gameweeks) with view ticker for the league's easiest runs, blanks and doubles.
- get_fixtures(view, team_id) with view team for one club.
- get_team_stats(sort, venue, last_n) for attack, defence, xG and xGA rankings and form.
- analyse_matchup(team, opponent) for one fixture: who has the edge and which side to target.
- get_team_results(team, venue, last_n) for finished results.

## Answer
Name the teams to target and to avoid, the gameweeks, and the one number that backs each (xGA,
goals scored, form). For a preview, say who has the edge and which players or positions to back.
