# Proposal: local dashboard preview of a synthetic run

Status: **approved by the owner on 2026-12-08 as a separate follow-up after Phase 4**
(approach A, an offline HTML replay of a finished run). Nothing is built. A live view can come
later.

## Intent
Let the owner watch the Phase 4 scheduler run a synthetic plan with fake workers, and see:
- the task graph;
- which worker each task went to, and why;
- why a task is waiting.

It is a preview of the "Background tasks and delegation" part of the Phase 9 dashboard
roadmap, not the dashboard itself.

## Constraints
- Synthetic plans, fake workers and a temporary state root only. It never opens the real
  state root, the vault or any configuration.
- Nothing listens on a network port. No new dependency.
- Diagnostics only: ids, roles, states, destinations, reasons, times and counts. Task text
  and drafts are never shown, even though they are synthetic, so the habit carries over to
  real data.
- Not part of the application. It lives under `tests/tools/`, is never imported by
  `src/talos`, and cannot wire a real provider.

## Approaches
| Approach | Trade-off | Recommendation |
|---|---|---|
| A. A script runs a synthetic plan, then writes one self-contained HTML file with a step-through timeline | No server and no network port; opens in a browser from disk. Not live, but every step can be replayed | **Recommended** |
| B. A local web server with live updates | Feels live, but adds a listening port, likely a dependency, and a surface the threat model must cover | Not now; the Phase 9 dashboard is where this belongs |
| C. A live terminal view | No browser needed, but a graph is hard to show and it is not like the target dashboard | Fallback if a browser is unwanted |

## What it shows (approach A)
A slider steps through the scheduler's recorded decisions. At each step:

```
 Goal: synthetic revision plan                       step 7 of 19   [<]  [>]

 [collect]──▶[schedule draft]──▶[review notes]
     ✓ draft_ready    ● running             ◌ pending: dependencies
                      fake-local (chosen:
                      local-only label)
 [teammate message]
     ◌ pending: awaiting_approval (fake-cloud, no grant)

 Workers    fake-local  1/1 busy      fake-cloud  0/1   cooling until 10:05
 Last event: capacity released by fake-local → wake
```

- **Graph:** tasks as nodes coloured by state, with dependency arrows. Inputs that carry
  drafts are marked.
- **Routing:** for each task, the destination chosen or the reason none was, from
  `route_decisions`.
- **Waiting:** each pending task's waiting reason and the destination it waits for, in plain
  words.
- **Cancellation:** Cancelling, Cancelled, and Cancelled · cleanup unconfirmed, kept apart.
- **Workers:** slots in use, held destinations, pauses and cooldowns.
- **Timeline:** wake-ups and their causes, launches, `busy`, denials, cancellation requested
  versus stopped, and the end of each attempt.

## Built-in scenarios
| Scenario | What it demonstrates |
|---|---|
| Parallel branches | Two independent branches run together; a dependent task starts when both drafts exist |
| Grant arrives | A task waits for approval, a grant is added, and it runs |
| Capacity | Tasks wait on `capacity` and start as slots free up |
| Unavailable worker | A destination cools down, then resumes on the timer |
| Cancellation | Cancelling shows "cancelling", then "cancelled", and dependents are cancelled |

## Cost and order
About a day of work after Phase 4:
- one script;
- one HTML template with inline script and styles;
- a test that the output contains no synthetic marker text from task content or drafts.

The script reads the scheduler's recorded state, so Phase 4 must land first.
