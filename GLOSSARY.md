# FPLBud

Fantasy Premier League planning domain: turning public FPL player and fixture data into projections, squad options, and transfer plans.

## Language

**Player Projection**:
A player's expected FPL points per upcoming gameweek under the scoring rules, adjusted for live playing status.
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
