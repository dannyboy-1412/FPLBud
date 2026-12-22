# FPLBud

Fantasy Premier League planning domain: turning public FPL player and fixture data into projections, squad options, and transfer plans.

## Language

**Player Projection**:
A player's expected FPL points per upcoming gameweek under the scoring rules, adjusted for live playing status.
_Avoid_: Ranked player, metric row, projected points dict

**Squad Option**:
A **Player Projection** overlaid with a specific manager's ownership, selling price, locks, and excludes for transfer planning.
_Avoid_: Opt player, player opt, solver player
