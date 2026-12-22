---
name: transfers
description: Transfers, hits, rolling a free transfer, "X for Y", who to sell or bring in, and budget questions.
---
# Transfers, hits and rolls

## Method
1. Fix problems before you chase upside. A starter who is injured, suspended or out of the side
   costs points every week, so replacing him comes first. A doubtful flag with a chance is not out.
2. Judge a move over the horizon it will be held. Use 3 gameweeks for most moves, 5 for a long-term
   pick, and 1 only for a one-week fix or a deadline-night swap. Name the horizon in the answer.
3. A hit costs 4 points per extra transfer. Take one only when the projected gain over the horizon
   clears the cost with room to spare. evaluate_transfers returns hit_cost and net_after_hits; quote
   those. Do not take a hit for a sideways move.
4. Rolling has value. Free transfers bank up to 5, and a banked transfer buys flexibility for blank
   and double gameweeks and for injuries. Use the FT count in CONTEXT:
   - 1 FT: rolling to 2 is often right unless a move is clearly better or a starter will not play.
   - 4 FT: rolling reaches the cap, so spending one on a real upgrade costs little.
   - 5 FT: a transfer that is not used is lost. Make the best move that projects higher, and roll
     only if none does, saying plainly that a transfer is wasted.
5. Price changes break ties, never decide a move. A predicted rise is a pressure signal, not a gain.
6. Budget uses the selling price of the player going out, not his current price. Say selling prices
   are estimates when the move is tight.
7. Look one week further than the question. A move that sets up next week's transfer, or a chip,
   is worth more than its own number.

## Tools
- "What should I do this week": get_plan_suggestions. It already weighs rolls, hits and chips.
- A named move: evaluate_transfers(moves, horizon). Quote verdict, delta, hit_cost and net_after_hits.
- "Who should replace X": find_replacements(out_player_id, horizon, max_price_m).
- A move that fails on budget: find_replacements instead of trying more swaps by hand.
- Locks or excludes ("keep X", "never Y"): run_transfer_optimiser(horizon, lock_ids, exclude_ids).
- Weighing an incoming player beyond his projection: analyse_player(player_id) in the same round.
- Free transfers, bank and squad come from CONTEXT. get_my_team only if CONTEXT lacks them.
- Sums and differences you state: calculate(expression), so the figure is checked.

## Answer
Open with the move or "Roll the transfer". Then the projected gain over the horizon, the hit cost if
any, and the one risk (minutes, a tough run after the horizon, an injury flag). Mention the free
transfers left after the move when it matters for next week.
