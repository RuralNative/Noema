# Native file retrieval and Noema in Hermes

26 December 2026 · [Noema v0.3.2](https://github.com/RuralNative/Noema/tree/0cff4447c7e06952de62c1913048188c59c777f3)

With a prepared index, Noema finished all ten selected core questions faster.
Both workflows recovered all seven expected facts. The median paired saving
from launch through shutdown was **12.91 seconds** (range 4.06–21.52).
Native search needs no index. We did not remeasure indexing, corpus
embedding or maintenance after edits, so the break-even point is unknown.

## Results

Median seconds, **native / Noema**. Positions are one-based within each
corpus. Recovery was the same on both sides. Samples are reported separately.

| Synthetic Markdown set | Positions | Pairs | Recovery per side | Answer | Full process |
| --- | --- | ---: | ---: | ---: | ---: |
| Core, 24 original notes | 1–6, 9–12 | 10 | 7/7 facts | 34.73 / 20.55 | 44.54 / 33.55 |
| Vocabulary, same 24 notes | 17 | 1 | Unsupported inference | 52.07 / 17.22 | 61.88 / 30.08 |
| Fresh core repeat | 1 | 1 | 2/2 facts | 43.43 / 24.76 | 52.59 / 37.89 |
| Independent, 64 original notes | 5, 15 | 2 | 2/2 facts | 39.90 / 24.36 | 49.50 / 37.81 |
| Long and multipart, separate 64-note set | 8, 9, 19, 20 | 4 | 6/6 facts | 32.74 / 22.56 | 42.09 / 35.48 |
| [Two-span checks](../tests/measure.py), 10 notes | 1–4 | 4 | 8/8 spans | 30.59 / 19.91 | 39.61 / 34.70 |

One long-note process took 3.49 seconds longer with Noema. On core questions,
native used 46 model calls and 87 tool calls, Noema 33 and 49. Across all
sessions, native made 17 failed directory reads. Their time counts.

## Evidence checks

Both sides saw identical permitted files after an edit, deletion and access
revocation in the three larger sets. The indexes retained stale rows.
Neither side cited obsolete or excluded text. Both declined to infer the
edit history and returned empty evidence for the other three core negatives.

Facts required expected text and path. Valid citations also required exact
current lines and a matching version. All 35 Noema rows passed. All 32
native rows matched the lines but lacked versions and scored as uncited.
Both agents cited a real line for a vocabulary match the source did not
establish.

Of 33 Noema range requests, 29 supplied the available version. Four first
reads followed a link or filename listing without a prior version. All four
returned matching versions. No range required continuation after truncation.

## Method and limits

We completed 22 of 41 planned pairs without retries under a 45-minute cap.
After four pairs we fixed the remaining subset by elapsed time. Each side
went first 11 times. We kept the original question order.
The frozen comparison 09 quality driver has SHA-256
`8f47248bbc477524c308553e553a87fc577c88b8182b77c7d8d6210b2c84ec6b`.
The comparison inputs are not distributed here.

Each fresh Hermes session requested `gpt-6.3-astra` at `xhigh`
through the same OpenAI subscription. No fallback occurred.
`served_model=null` leaves the deployed model and effort unconfirmed.

Native searched and read in a read-only container. Write tools were visible
but prohibited and unused. Noema exposed six MCP read tools with private
CPU embeddings. Both sides had identical user prompts, eight iterations, a
115-second agent budget and a 120-second process timeout. Searches
requested five results each.

The five-row, 1,800-character compact JSON limit covered final evidence.
Discovery could return more. Noema made 20 whole-note requests and one
listing returned 62 names. Native marked five file reads as truncated.

Answer time includes tool use and lazy container startup. Full process time
adds initialization, private provider startup and shutdown. Both exclude
preparation and index copying. Different tool choices, startup costs and
possible cache reuse on one host limit conclusions about search speed.
