---
name: transfers
description: Transfers, hits, rolling a free transfer, "X for Y", who to sell or bring in, and budget questions.
---
# Transfers, hits and rolls

## Asked to replace one player
"Find me a replacement for X" or "who should replace X". The manager has decided to look, so do not reopen that.
- scout_targets(position, replacing_id) with X's id, and search_news on the player you pick. No squad review is needed.
- Open with your pick, then give two to four more. Read same_club first: a team-mate shares the defence or attack the
  manager is paying for, usually for less. If plays_regularly is false for all of them, say so and move on.
- A defender or goalkeeper never wears the armband, so a high price has to pay for itself. When X is the dearest in his
  position and blanks_running is 3 or more, say so, and say what frees_m could do elsewhere.
- If you would keep X, that is one or two sentences at the end.

## Method
For everything else, work in this order.

1. **Diagnose the squad.** Go through the starters and sort them:
   - Sell now: out injured, suspended, or has lost his place (losing_minutes).
   - Problem: chances falling and a hard run ahead, or a poor defence behind him with a hard run.
   - Hold: getting chances without the points (scoring_below_xg, steady xgi90_recent), or a short bad run
     before kind opponents. This is where most managers throw points away.
   - Keep: nailed, producing, fixtures fine.
   Most weeks one or two players are real problems. If you found five, look again.
2. **Take the free fixes first.** Compare each starter with the bench player who could replace him, on points per
   game, minutes, chances and opponent. Starting the better one costs no transfer, so say it before any move.
   Check the two goalkeepers every time: the weaker opposing attack and the sounder defence win, not the saves.
   **Then leave the bench alone** unless a bench player will be needed: a starter is a doubt, or a blank is coming.
   A cheap defender who never plays is doing his job. A second goalkeeper is not worth a transfer.
3. **Set the window.** Which gameweek are you building for? Read planning: transfers in hand, when new chips
   arrive, how long this player will be held. A move before a Wildcard only needs to pay off until then.
4. **Pick the replacement on evidence**, one position at a time, from scout_targets:
   - Minutes first. Someone who plays 60 minutes needs far better numbers than someone who plays 90.
   - Then chances: xgi90_recent against xgi90, penalties and set pieces. For defenders and keepers, the
     next opponents' attack comes first, then the club's own defence, then xgi90 and set pieces, then def_con_hit_pct.
     club_xga_pg is only the last few gameweeks, so read it beside club_conceded_pg for the season.
   - Then the next three opponents, by their real xG.
   - Then ownership. A popular player in form whom you lack is a threat to your rank. A low-owned one is
     a way to gain, if he is a good pick anyway.
   - Compare two candidates and say why one wins. Be wary of last month's points without the chances behind them.
5. **Test the package.** Send every move in one evaluate_transfers call. It says whether each new player would
   start, and sets the two players' evidence side by side. clear_upgrade can stand on that evidence. slight or level
   needs one more reason, such as a long run of kind fixtures or a doubt over the other player. bench_only and
   downgrade go, unless you can name why.
6. **Price the transfers you spend.** Each one kept fixes a future injury, blank or double.
   - 1 FT: rolling to 2 is often right unless a starter will not play or the upgrade is clear.
   - 2 to 4 FT: make the moves that solve problems. At 4, one sound move costs little.
   - 5 FT: a roll wastes one, so find one sound move. Two or three if there are that many real problems.
     Using all five is a mini-wildcard, and needs five separate reasons.
   - A hit costs 4 points. Take one to replace a starter who will not play, or for a clear upgrade you will keep for
     weeks. Never for a slight upgrade or a player for the bench.
7. **Check the news** on the player you most want to buy or sell, with search_news.

Price changes break ties and nothing more. Selling prices can be below current prices, so use sell_m.

## Tools
- scout_my_squad() first, in the same round as this skill.
- scout_targets(position, max_price_m) for each real problem. Set max_price_m to sell_m plus the bank.
- search_news(query, player_id) for the main buy or sell.
- evaluate_transfers(moves, horizon) once, with every move. Horizon 3 for most moves.
- analyse_player(player_id) when one buy is a big or long commitment.

## Answer
For a replacement, the list described above. Otherwise the moves and how many transfers you keep. Any free lineup fix. For each move: why he goes, why this replacement. Then the
tempting sale you would not make. Then what the kept transfers are for. Then the risk and what would change it.
