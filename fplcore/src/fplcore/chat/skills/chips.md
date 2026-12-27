---
name: chips
description: Wildcard, Free Hit, Bench Boost and Triple Captain timing, Wildcard and Free Hit teams, and blank or double gameweek planning.
---
# Chips

## Asked for a team
"Build me a wildcard team", "give me a free hit squad": they have decided to look at the chip. Build it.
- draft_full_squad(chip) returns a legal 15 inside the budget, picked from every player and not only the ones they own.
- Give the whole team first. If you would wait a week, or use transfers instead, say so in one sentence at the end.
- Read what it returned as a manager would. Drop anyone with a doubt over his minutes by calling it again with
  exclude_ids, and use keep_ids for a player they said they want.
- The rest of this playbook is for whether and when to play a chip.

## Method
Each half of the season has its own Wildcard, Free Hit, Bench Boost and Triple Captain. A chip that
is not used in its half is lost, so late in a half the question becomes "which week", not "whether".

- Wildcard: use it when four or more transfers are needed to fix the squad, before a run of fixture
  swings, or to set up a Bench Boost the week after. Not for one or two moves.
- Free Hit: use it in a blank gameweek where many starters have no match, or for a large double
  gameweek when the squad has few doubles. The squad reverts afterwards, so build it for one week only.
- Bench Boost: use it when all 15 have a fixture, ideally a double gameweek with a strong bench.
  A weak bench makes it worth little.
- Triple Captain: use it for a nailed premium with a double gameweek or the season's best fixture.
- Do not stack two chips in one week. Plan the order: a Wildcard before a Bench Boost works; a Free
  Hit in a blank keeps the main squad for the double that follows.
- Timing is a judgement. Say so when the call is close, and name the week you are comparing it with.

- What is the chip for? Name the week it is aimed at and what the squad must look like by then. Use spare
  transfers to get there first; a chip should do what transfers cannot.
- Judge a chip week on real evidence: who is nailed, which opponents allow chances, how strong the bench is.

## Tools
- scout_my_squad() for the state of the squad and when the next chip set opens.
- get_fixtures(view, gameweeks) with view ticker for the blanks and doubles ahead. Read it every time.
- scout_targets(position, max_price_m) for who a Wildcard or Free Hit would bring in.
- search_news(query) for a postponement, or for news on the player a Triple Captain rests on.
- chips available and used come from CONTEXT.
- explain_topic(topic) with topic chips for the rules.
- review_my_squad shows blank and double exposure for the current squad.

## Answer
For a team: all 15, the eleven, bench, captain, vice and cost, then the reasons. For timing: name the chip and the week, or "Hold it" and the week you would use it instead. Give the one
reason (blank count, double count, bench strength) and what would change the call.
