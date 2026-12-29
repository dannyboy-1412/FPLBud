# Chat agent architecture (21 Dec 2026)

How the FPLBud assistant runs a turn, what changed from the first harness, and why. The first harness
is described in `CHATBOT_HARNESS_SPEC.md`. That spec still describes the database, SSE protocol, caps
and grounding check accurately. This note replaces its sections on the loop, the prompt and the budgets.

## 1. What the frontier assistants do

These are the patterns ChatGPT, Claude and their agent SDKs share, from the vendors' published guidance.

| Pattern | Where it comes from | What it means here |
|---|---|---|
| The model chooses every tool call; the loop ends when the model replies without one | Anthropic, *Building effective agents*; OpenAI Agents SDK runner | No code decides which tool runs first. Budgets exist only to stop a runaway turn |
| Reasoning before acting, kept across tool calls | OpenAI reasoning models (reasoning items persisted between calls); Claude interleaved thinking; OpenRouter `reasoning_details` | The model plans, reads results, and plans again with its earlier reasoning still in context |
| Parallel tool calls in one step | OpenAI `parallel_tool_calls`; Claude parallel tool use | Independent reads cost one wait, not three |
| Skills: a short index always present, the full method loaded on demand | Anthropic Agent Skills (progressive disclosure) | Expert method lives in markdown files, not in an ever-longer system prompt |
| A code tool for arithmetic | ChatGPT code interpreter; Claude code execution and programmatic tool calling | The model does not do sums in its head |
| Web search as a tool | ChatGPT and Claude search | Answers can use news newer than the stored data |
| Context engineering: clear old tool results before dropping turns | Anthropic, *Effective context engineering*; Claude context editing | Old payloads become stubs that say "call it again", so follow-ups keep their thread |
| Tools written for agents: clear names, rich descriptions, actionable errors | Anthropic, *Writing effective tools for agents* | Every error carries a hint the model can act on |
| Tool preambles and progress updates | OpenAI GPT-5 prompting guide | Status events show "Checking fixtures" while tools run |

## 2. What the first harness got wrong

Measured against those patterns, the first harness behaved more like a workflow than an agent.

1. **No reasoning.** The client never asked for reasoning and threw away any that came back. Each
   tool round started cold, so multi-step questions lost the plan between rounds.
2. **A regex chose the first tool.** `prefetch.py` ran a tool before the model saw the question
   whenever a keyword matched ("captain", "bench", "wildcard"). The model never got to plan the
   whole answer, and mixed questions got a wrong first read.
3. **Budgets sized for a cheap chat model, not an agent.** Six rounds with a forced answer on the
   fifth, 1,200 output tokens (too few once reasoning shares them), a 40k input cap across the turn,
   a 6k history budget, and tool results cut at 1,500 tokens by halving every list.
4. **The sanitiser clipped first-party text.** Every string in a tool result was cut to 40 or 200
   characters. The rule cards from `explain_topic` lost their second half.
5. **One long prompt held both routing and method.** Adding expertise meant a longer system prompt
   on every turn, whether the question needed it or not.
6. **No arithmetic tool, so no derived figures.** The grounding check rejects any number not in a
   tool result, and the prompt forbade arithmetic. "How much better is X over three weeks" could
   not be answered with a number.
7. **No news.** The FPL `news` field lags press conferences by days. "Is he fit for Saturday?" had
   no good answer.
8. **History lost tool results after two turns** regardless of space, and then dropped whole turns.

## 3. The new turn

```
user question
   │
   ▼
system prompt (role, ground rules, FPL rules, how to work, SKILLS index, tool map, answer format)
pinned CONTEXT (squad, bank, FT, chips, deadline, MENTIONED ids)
trimmed history
   │
   ▼
┌───────────────────────── round n ──────────────────────────┐
│ model call: all tools offered, reasoning on                │
│   ├─ text only ──────────────► draft answer, loop ends     │
│   └─ tool calls (parallel) ──► registry validates, caps,   │
│        memoises, times out, sanitises, records spans       │
│        results appended; assistant message keeps its       │
│        reasoning_details for round n+1                     │
└────────────────────────────────────────────────────────────┘
   │ budget hit (calls, time, input tokens, invalid streak, rounds)
   ▼
one answer pass with tools removed
   │
   ▼
grounding check → one repair pass → deterministic fallback
   │
   ▼
message.final
```

### 3.1 Reasoning (`fplcore/chat/model.py`, `types.py`)

- `CHAT_REASONING_EFFORT` (default `medium`) sends `reasoning: {effort}` to OpenRouter and leaves
  out `temperature`, which reasoning models fix themselves.
- Streamed `reasoning_details` chunks are folded into whole blocks by index (`merge_reasoning`) and
  returned on `ModelTurn.reasoning_details`.
- `Message.reasoning_details` goes back, unchanged, on the assistant message of the next round. It
  lives only in memory for the turn: it is not written to `chat_messages` and never reaches a client.
- A reply that spent its whole budget reasoning (`finish_reason: length`, no text) is no longer an
  error. The loop runs one answer pass without tools.
- Usage records `reasoning_tokens`.

Live check on `openai/gpt-6-luna` (21 Dec): a captain question took three rounds. Round 1 called
`get_captain_options` and `load_skill` together. Round 2 called `calculate` for the gap. Round 3
answered with round 2's encrypted and summary blocks sent back. Grounding passed.

### 3.2 The loop (`fplcore/chat/loop.py`)

- No prefetch. The model sees every tool from the first round.
- The loop ends when the model answers without a tool call. The tools are taken away only when the
  call budget, the time budget, the input-token budget or two rounds of invalid calls run out.
- When the round budget runs out, or the model returns no visible text, one final pass with the
  tools removed turns what was gathered into an answer.

### 3.3 Skills (`fplcore/chat/skills/`)

Eight playbooks, each a markdown file with a `name` and a one-line `description`:
`transfers`, `captaincy`, `chips`, `player_scouting`, `fixtures`, `squad_review`, `rank_strategy`,
`team_news`. The system prompt carries only the index. `load_skill(name)` returns the body: the order
an expert weighs evidence in, the tools to call, and the answer shape. Skills hold method and
judgement, never live figures.

To add expertise, add a file and its name to `SkillName`. A test checks that every
`tool(args)` a skill names is a registered tool with those fields.

### 3.4 New tools

| Tool | Where | What it does |
|---|---|---|
| `load_skill(name)` | `fplcore/chat/skills/__init__.py` | Returns one playbook. Trusted, so never clipped |
| `calculate(expression, label)` | `fplcore/chat/calc.py` | Safe arithmetic on an AST whitelist: numbers, `+ - * / ** %`, brackets, `abs round min max sum avg sqrt`. No names, attributes or large powers. Every figure in the sum must already be in CONTEXT or a tool result from this turn (a small count such as 3 weeks may multiply or divide one), so an invented number is refused. The result then passes the grounding check |
| `search_news(query, player_id, team)` | `api/chat/tools/news.py` | One OpenRouter completion with the server-side web-search tool, asked for a dated JSON digest (summary, facts with source and date, sources by site). The main model never sees raw pages. Links are stripped. At most 3 per question. It holds no database connection while it waits, and its cost counts towards the daily spend cap. A search cost about $0.02 and took 7 to 8 seconds on 22 Dec, far more than the rest of a turn. Off with `CHAT_WEB_SEARCH_ENABLED=false` |

`BoundTool` gained `trusted`, `long_text_keys`, `max_per_turn`, `needs_conn` and `label`. `explain_topic` is now
trusted, so rule cards arrive whole.

**Added 27 Dec 2026.** Four things ChatGPT or Claude can do that this agent could not.

| Tool | Where | What it does |
|---|---|---|
| `get_live_gameweek(player_ids)` | `api/chat/tools/live.py`, `fplcore/stats/live.py` | Scores and points so far, from FPL's live feed. One copy of the feed is kept for 60 seconds per process. Everyone who asks at once shares one read of at most 6 seconds, and a failed one is remembered for 20 (`SharedRead` in `api/chat/tools/fpl_feed.py`). FPL adds bonus only when a match ends, so before that it is worked out from the bonus points system. These are points already scored, never a forecast |
| `show_chart(kind, player_ids, teams, gameweeks)` | `api/chat/tools/chart.py`, `web/components/chat/AnswerChart.tsx` | A line per player, or a fixture grid, under the answer. The model picks what to show and the server reads the figures, so a chart cannot hold an invented number. Only finished gameweeks are drawn. Counts such as "gameweeks with 6 or more" come with the result, because the model miscounted them |
| `search_past_chats(query, days)` | `api/chat/tools/past_chats.py` | Full-text search over this user's other chats. The user id comes from the session, never from the model |
| `read_link(link, about)` | `api/chat/tools/link.py`, `fplcore/chat/links.py` | Opens a page the user pasted and returns a digest. Off with `CHAT_WEB_SEARCH_ENABLED=false` |

**Found by asking the chat about 110 questions, 27 Dec 2026.** Tests: `tests/test_chat_uat_fixes.py` and `web/components/chat/blocks.test.ts`.

| Change | Where | Why |
|---|---|---|
| `get_my_season()` | `api/chat/tools/season.py` | Rank, earlier gameweeks, bench points, chips and mini-leagues. The chat used to say it could not see them |
| Rule cards `scoring`, `substitutions` and `app` | `fplcore/chat/knowledge.py` | Rules came from web searches, and app help was made up. The `app` card must be kept in step with the web app |
| `NOW` line in CONTEXT, and `day` on every match | `mentions.py`, `fplcore/stats/live.py` | "Did he score today?" was answered yes for the day before. The line goes in per question and is not pinned |
| Shared surnames | `fplcore/chat/names.py` | The player in the squad, or the one who plays and is owned far more, is assumed. Otherwise the chat asks and names the options |
| Live transfer counts and season totals | `api/chat/tools/live_market.py` | Stored counts are from before the last deadline, when FPL resets them, and stored totals miss a gameweek that is still on. While either is true, a timer in the API reads FPL every 10 minutes. `rank_players` and `get_market_movers` use that copy and never ask FPL themselves. It serves for 30 minutes at most, and only for the gameweek FPL calls current, so counts from before a deadline are not used after it. Without one the stored figures are given, with a note |
| Coverage note | `api/chat/tools/reading.py` | Season figures say when the gameweek being played is not in them |
| Grounding check | `fplcore/chat/guard.py` | "GW18-22" was read as a football score and good answers were thrown away. A gameweek the user named, or a chip boundary, is allowed |
| Tables, headings and lists | `web/components/chat/blocks.ts`, `SafeMarkdown.tsx` | A table the user asked for was shown as raw bars and dashes |

**Links.** The model never sees a web address. A pasted link reads as `[link 1: bbc.co.uk]` and the model asks for
link 1, so it cannot be talked into sending data out in a URL. A separate call opens the page, limited to that
one site, and private or odd addresses are refused. It uses OpenRouter's `exa` engine: the default one sends raw
HTML, and on BBC Sport the styles used up the token limit before the article began.

**Charts are not stored twice.** `message.final` carries them, and a reopened chat reads them back from the saved
tool results (`chart_results`). Only the web app draws them. The terminal app sends its own client name, so the
tool tells the model to answer in words.

### 3.5 Prompt (`fplcore/chat/prompt.py`)

The prompt keeps the ground rules, the FPL rules block, the tool map and the answer rules. What changed:

- **How to work** now describes an agent: plan every read the answer needs, call the independent
  ones together, load the matching skill in the same round, follow up when a result changes the
  picture, stop when more data would not change the advice, never repeat a call.
- **Ground rule 2** now says: any figure no tool returned must come from `calculate`. It replaces
  "do not do arithmetic".
- **Answer length** scales with the question: a lookup is one to three sentences, a decision stays
  under about 180 words, an analysis or plan gets up to about 400 with labelled lines.
- The prompt is a stable prefix (no per-turn text), so provider prompt caching applies.

### 3.6 Budgets (`fplcore/settings.py`, `.env.example`)

| Setting | Before | Now | Why |
|---|---|---|---|
| `CHAT_MAX_TOOL_ROUNDS` | 6 | 10 | Room for plan → read → follow-up → answer on hard questions |
| `CHAT_MAX_TOOL_CALLS` | 12 | 24 | Parallel rounds of 3 to 5 reads |
| `CHAT_TURN_TIMEOUT_SECONDS` | 60 | 180 | Reasoning plus several rounds |
| `CHAT_MAX_OUTPUT_TOKENS` | 1200 | 9000 | Reasoning shares this budget. At 6000 a full wildcard squad was cut off |
| `CHAT_TURN_INPUT_TOKEN_CAP` | 40k | 400k | Cumulative across rounds; most of it is cached |
| `CHAT_HISTORY_TOKEN_BUDGET` | 6k | 16k | Follow-up questions keep their context |
| `CHAT_TOOL_RESULT_TOKEN_CAP` | 1500 | 3000 | `analyse_player` and leaderboards were being halved |
| Answer cap (`MAX_ANSWER_CHARS`) | 2600 | 5200 | Room for a 400-word analysis |

History is now trimmed cheapest loss first: payloads older than three turns become stubs. If that
is still over budget, every payload but the latest turn's does. Only then are the oldest turns dropped.

**Deploy note.** Render reads these from its own environment. If it still sets the old values
(for example `CHAT_MAX_OUTPUT_TOKENS=900`), reasoning will eat the answer budget. Update or remove them.
A turn now costs more: reasoning tokens, more rounds and the occasional search call.
`CHAT_GLOBAL_DAILY_COST_USD` still caps the day.

## 4. What stayed

The grounding check and its repair and fallback (an empty repair reply still falls back), injection sanitising of untrusted text, the
canary, per-call spans in `chat_tool_calls`, memoised identical calls, the circuit breaker, daily caps
and the SSE protocol are all unchanged (section 6 covers the later limits).
The web and TUI clients render the stream as before: deltas still reset per round, and the final message
replaces them.

The web stream route's `maxDuration` is 300 seconds. A question may wait 30 seconds in line and then run
for at most 240, so it always ends inside that window. A test checks the sum. A turn lost to a server
crash is closed when its slot lapses, about 90 seconds later.

## 5. No points forecast, and research on every decision

The first real chats answered with projected points. "Suggest transfers" returned five moves worth "28.64
points". On 22 December the agent was told to weigh evidence first and look at the projection last. That was
not enough: the numbers still put Barnes at Man City above Jackson at home to Leeds, and an answer built on
them read like a spreadsheet. Since 26 December the agent cannot see a points forecast at all.

| Layer | What keeps forecasts out |
|---|---|
| Tools | None returns one. `get_plan_suggestions`, `run_transfer_optimiser` and `find_replacements` are gone. `ToolRegistry` also drops every key in `FORECAST_KEYS` (`guard.py`) |
| Prompt, playbooks, rules cards | They teach the order of evidence. The `projections` topic is now `ratings` |
| Old threads | `history.py` removes projections from tool results saved before the change |
| Answers | The grounding check rejects a stated points forecast, even when the number is real. Asked for expected points, the agent says FPLBud does not forecast points and gives the evidence and a call |
| Tests | `tests/test_chat_no_forecasts.py` checks tools, descriptions, prompt, context, playbooks and replayed threads |

**What the agent gets.** `tools/judging.py` turns the shared scouting model into words: a tier per gameweek
(great, good, fair, weak, out) and graded lenses (minutes, goal threat, defence, opponent, scores so far, big-score
potential), each with the sentence behind the grade. The ratings underneath order players inside a tool and never leave it.

- `evaluate_transfers` checks up to five moves as one package. Each move gets a `read` from the eleven before
  and after: `clear_upgrade`, `slight`, `level`, `downgrade` or `bench_only`. A hit is judged in words.
- `get_best_lineup` returns the Team page's own advice, so the page and the chat agree.
- `get_captain_options` lists midfielders and forwards by ceiling, with the crowd's pick.

**The brief and the review.** `evidence.py` decides whether the manager wants a decision, from the tools used and from the
question's wording. "Should I buy Isak?", "Isak or Haaland?" and "Is he worth it?" count. "How many points does
Isak have?" does not, and is answered at once. For a decision the model gets a brief with its first lookups. It lists the
evidence not yet read: minutes, chances, opponents, news, and the calendar for chips. It also asks what the answer
has to survive: footballing reasons, the best counter-argument, both goalkeepers compared, no chasing one haul.
A question that grows, such as a squad review that ends in a transfer, gets the brief for the new kind too.
A draft is held back and reviewed only if evidence is still missing, nothing was looked up, or the model wrote it
without thinking. The held draft is sent if the review fails, returns nothing, or there are under 40 seconds left.
`ChatCfg.review_advice` turns all of it off.

**Replacements.** "Find me a replacement for Gabriel" used to be reviewed as "should I sell Gabriel?", and the answer
came back as "keep him". It is now its own kind of decision (`asks_for_a_replacement`). `scout_targets` takes
`replacing_id`: it works out the budget, frees his place under the three-per-club limit, and returns his own evidence
(price rank, matches in a row without a return), up to three team-mates, and regular starters from other clubs. The
answer opens with a player to buy. A case for keeping him goes at the end.

**Other fixes from the same traces.** Earlier lookups still in the thread count as sources (`earlier_evidence`).
Earlier answers do not. Figures inside an evidence sentence can be quoted, figures from a web page cannot
pass as FPL data.

**Adding a tool.** If it returns scouting evidence or gives advice, add it to the maps in `evidence.py`.

**Speed (29 Dec 2026).** A manager waited 108 seconds for transfer advice. About 88 of them were the model, over
eight rounds. The same questions through `main` and through this version, on a local copy of the data:

| Change | Where | Why |
|---|---|---|
| The brief comes before the draft | `evidence.py`, `loop.py` | Every piece of advice was written in full, hidden, challenged, and written again |
| `CHAT_SERVICE_TIER` (optional, off) | `model.py`, `news.py` | The setting is `default`, the standard queue and price. With `priority` the same model wrote about 28% faster, but tokens cost twice as much. `priority` falls back to the standard queue |
| Rounds are saved behind the next model call | `RoundSaver` in `runtime.py` | A save is one write per lookup, and each trip to the production database took about 110 ms. Closing a turn waits up to 3 seconds for them, then saves whatever is left in the same transaction as the answer. `save_round` locks the turn, so a round is stored once and never after the answer |
| One league-wide read per question | `TurnCache.board` | `scout_targets` goes from 11 database trips to 4 after the first scouting lookup |
| A log line per model call and per round of lookups | `loop.py` | `chat model call` and `chat lookups` give the seconds, tokens and tier, so a slow turn can be explained |

## 6. Next steps worth taking

1. **Run the live eval on the frozen world** (`python -m evals.chat.runner --mode live`) with
   reasoning `low`, `medium` and `high`, and pick the effort on pass rate, latency and cost.
2. **Read the live answers to the no-forecast cases** in `evals/chat/coverage.py` (`should-i-buy`, `chip-week`,
   `asked-for-expected-points`). They have only run against a scripted model.
3. **Show progress in the UI.** Reasoning summaries are available (`reasoning.summary` blocks).
   A `status` phase that shows a one-line summary, as ChatGPT and Claude do, would need a protocol
   change in `events.py` and both clients.
4. **Responses API.** OpenRouter's Responses endpoint keeps reasoning across turns as well as within
   one. Worth trying once the chat-completions path is settled.

## Sources

- Anthropic, Building effective agents: https://www.anthropic.com/engineering/building-effective-agents
- Anthropic, Effective context engineering for AI agents: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
- Anthropic, Equipping agents for the real world with Agent Skills: https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills
- Anthropic, Writing effective tools for agents: https://www.anthropic.com/engineering/writing-tools-for-agents
- Anthropic, Advanced tool use: https://www.anthropic.com/engineering/advanced-tool-use
- Claude docs, Context editing: https://platform.claude.com/docs/en/build-with-claude/context-editing
- OpenAI, GPT-5 prompting guide: https://developers.openai.com/cookbook/examples/gpt-5/gpt-5_prompting_guide
- OpenAI Agents SDK, Running agents: https://openai.github.io/openai-agents-python/running_agents/
- Claude help, Visual and interactive content: https://support.claude.com/en/articles/13641943-visual-and-interactive-content
- Claude help, Chat search and memory: https://support.claude.com/en/articles/11817273
- OpenRouter, Web fetch: https://openrouter.ai/docs/guides/features/server-tools/web-fetch
- OpenRouter, Reasoning tokens: https://openrouter.ai/docs/guides/best-practices/reasoning-tokens

### From the manager's own review (28 Dec 2026)

| Change | Where | Why |
|---|---|---|
| `draft_full_squad(chip, gameweek, budget_m, keep_ids, exclude_ids)` | `api/chat/tools/draft.py`, `fplcore/squad_draft.py` | Asked for a Wildcard team, the chat advised against the chip instead. This builds a legal 15 inside the budget from every player, with the eleven, bench and captain. A used chip is planned for the next set |
| `draft` as a kind of decision | `fplcore/chat/evidence.py` | "Build me a Wildcard team" is not "should I play it?". An answer without the team is sent back once |
| News reads respected sites only | `api/chat/tools/sources.py` | An unknown blog once decided a Free Hit answer. The list goes to the search as `allowed_domains`, and a digest is dropped unless the search cites at least one page and every page it cites is on the list. The sources shown are those citations, never a list the model writes. Update `CLUBS` every summer |
| `club_conceded_pg` beside `club_xga_pg` | `fplcore/stats/scouting.py` | The xG figure covers the last 8 gameweeks only, and was read as the season. A defender's own goal threat now counts for him too |

`tests/test_chat_answer_feedback.py` holds a test for each.

**An earlier gameweek's squad (29 Dec 2026).** Asked to "get my GW16 team instead and suggest changes", the chat said
it could only see GW 17. Tests: `tests/test_chat_past_squad.py`.

| Change | Where | Why |
|---|---|---|
| `get_my_past_squad(gameweek)` | `api/chat/tools/past_squad.py` | The eleven, bench, captain, vice, chip and points of an earlier gameweek, read from FPL with a time limit. It is a tool of its own because `get_my_team` never waits on the web. Changes can only be made to the current squad, so the result says who has left and joined since |
| Free Hit weeks | `past_squad.py`, `fplcore/team_import.py` | A Free Hit squad goes back afterwards, and the result says so. The comparison is with the saved squad, which after a Free Hit is the one FPL put back (`fetch_merged` in `fplcore/team_import.py`) |
| "my GW16 team" and "who did I captain" | `fplcore/chat/evidence.py` | Changes to an earlier team count as squad advice. Asking who was captain is a lookup |

## 6. Many users at once (22 Dec 2026)

Until now one busy user could use up what everyone shared. Limits now come in two layers: what one
account may use, and what the service as a whole can carry. Both are counted in Postgres, so they
hold when a second API server is added.

| Limit | Free | Paid | Super |
|---|---|---|---|
| Answers running at once | 1 | 2 | none |
| Questions a day | 10 | 100 | none |
| Spend a day | $0.30 | $3 | none |
| Questions a minute | 4 | 4 | none |

`CHAT_GLOBAL_DAILY_COST_USD` ($20) is an emergency brake over free and paid accounts. Super users are
left out of it. It is read without a lock, so turns already running can carry a day slightly past it.

**Slots and the line.** `chat_slots` holds a row for each question running or waiting.
`CHAT_MAX_CONCURRENT_TURNS` (12) counts running answers across all servers. When they are taken, a question
waits up to 30 seconds, first come first served, and at most 12 wait at once (`CHAT_QUEUE_LENGTH`). The client gets `status` events with
`phase: "queued"` and its `position`. An answer takes about a minute, so a longer line would mostly be
waiting to be refused. A wait that runs out ends with `BUSY` and gives the daily question
back. Rows carry an expiry that the owning server renews, so a dead server's slots free themselves.

**A reader who leaves.** Leaving a chat does not stop its answer. The web app sends `X-FPLBud-Background: 1`,
and the turn then runs in its own task (`api/chat/live.py`), which keeps its events until it ends. Readers
follow it and can come back: `GET /chat/threads/{id}` names the `running_turn`, or says why the last question
is `unanswered`, and `GET /chat/turns/{id}/stream` plays the turn from its start, or its saved answer.
Only `POST /chat/stop` ends it early. A server that does not hold the turn takes its slot away, and the one
that does notices at its next renewal, up to 20 seconds later. A deploy waits for unwatched answers too.
Clients that do not send the header, such as the terminal app, still stop an answer by disconnecting.

**Closing a turn.** The server cancels a dropped connection's task over and over until it ends, which kills
any ordinary `await` before its work starts. Every write that closes a turn therefore goes through
`ChatRuntime._settle`, which runs it as its own task. Do not close a turn with a plain `to_thread`.

**Hard stop.** At 180 seconds a turn stops looking things up. At 225 whatever is still running is cut. The
held draft is sent if there is one, after the grounding check, else a plain summary of the lookups that
finished, else a retryable `TIMEOUT`. Everything ends by 240.

**Shared news.** Searches are most of an answer's cost. A search about a player or club is written by the
server and kept in `chat_news_cache` for 30 minutes (10 in the last three hours before a deadline, 5 if
nothing was found). Someone asking while it is still running waits for it. The first asker pays.
Other searches are shared only when worded alike, and nobody's wording is stored.

**Load test.** `python -m perf.chat_load` drives the real runtime and tools on a throwaway Postgres with a
scripted model. With 680 players, 12 answers at once and an 8-connection pool, answers took the same time
as with 8, and other requests got a connection in 14 ms (95th percentile). It runs on a developer
machine: repeat it against a staging host before raising the slots further.

**Order of release.** Run `db/migrations/016_chat_shared_limits.sql` before deploying the API: claiming a
question needs `chat_slots`. Values set in Render's environment override the defaults above.
