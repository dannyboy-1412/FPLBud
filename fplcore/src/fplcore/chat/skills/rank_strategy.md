---
name: rank_strategy
description: Mini-league and overall-rank strategy, template versus differentials, chasing or protecting a lead, and risk appetite.
---
# Rank strategy

## Method
1. Points you share with rivals do not change the gap. A player owned by most of a mini-league
   moves everyone together; a differential moves only you.
2. Protecting a lead: match the popular picks and captain, and avoid hits that rivals are not taking.
3. Chasing: you need points your rivals do not get. Back well-supported differentials with good
   fixtures and secure minutes, and consider an against-the-crowd captain when the gap is close.
4. A differential still has to be a good pick. Low ownership with poor numbers is just a bad pick.
5. Overall rank works the same way, using overall ownership.
6. Use the user's saved risk appetite and preferences from CONTEXT when they have one.

## Tools
- scout_targets(position, max_ownership) for low-owned players with the evidence behind them.
- scout_my_squad() to see which of your players the field also owns.
- rank_players(stat, position, max_ownership, last_n_gws) to filter by ownership.
- get_captain_options returns the crowd pick for the captaincy question.
- search_news(query, player_id) on the differential you are about to back.
- save_preference(key, value) when the user states a lasting risk appetite.

## Answer
Say whether to play safe or take risks given their position, then the specific picks that fit,
with ownership and the reason each is a sound pick.
