# FPLBud

Fantasy Premier League planning domain: turning public FPL player and fixture data into pick ratings, squad options, and transfer plans.

## Language

**Pick Rating**:
How good a pick a player is in one gameweek, from their minutes, chances, club defence, opponent, season record and defensive work. It only orders players. It is not a points forecast and nobody is shown it.
_Avoid_: Expected points, xP, projected points

**Tier**:
What people see in place of a **Pick Rating**: great, good, fair or weak, or out when the player cannot play.
_Avoid_: Score, projection

**Lens**:
One thing a player is judged on, such as minutes or fixture, with a grade from 1 to 5 and the real figures behind it.
_Avoid_: Metric, percentile

**Player Projection**:
A player's **Pick Rating** for each upcoming gameweek, adjusted for live playing status.
_Avoid_: Ranked player, metric row, projected points dict

**Squad Option**:
A **Player Projection** overlaid with a specific manager's ownership, selling price, locks, and excludes for transfer planning.
_Avoid_: Opt player, player opt, solver player

**Current Lineup**:
The squad, XI and armbands a manager has for the next deadline. FPL hides it until then, so the manager sends it or edits it here.
_Avoid_: Override, pending picks

**Published Picks**:
The squad FPL shows to everyone, as it stood at the last deadline.
_Avoid_: Live squad, current squad
