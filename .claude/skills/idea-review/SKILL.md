---
name: idea-review
description: Weekly scorecard of Quantcore's trade ideas and agents. Use for "are the ideas any good", "did it find trades", or the weekly review.
---
1. Read `app_state`: `grid_ideas:index` (every idea sent, with its grade), `sentinel:<date>` (what was blocked and why), and the `trades` tables for Dusk, Vesper and Ricochet.
2. Report per agent: ideas sent, share that finished ahead, average R. Then the count that could not be graded.
3. Compare with the 41 day test: 3 slots a day averaged +0.021R (t 0.7), which is break even. Under 60 graded ideas, say it is too early to judge.
4. Look at regimes: which agents were quiet because their market was not there (right), and which were quiet because something broke (wrong).
5. Suggest at most one change, and test it on past data before proposing it. No change is a fine answer.
