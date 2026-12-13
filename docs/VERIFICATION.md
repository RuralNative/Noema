# Verification

## Push and pull request checks

Every push and pull request runs byte-compilation and full unittest discovery
on Python 3.10, 3.12 and 3.13, including the request, privacy, integrity and
zero-model checks. After its tests pass, `test (3.12)` also runs the full
synthetic benchmark once. Open **Bounded synthetic measurements** in that
job's log for the JSON report and elapsed time. Use the push run for the
exact commit and the pull request run for the proposed merge.

Runner errors and a five-minute step timeout fail the job. The timeout
bounds resource use. Latencies, selection scores and misses are observations.
A single hosted run cannot establish a speedup or regression. Before release,
check the candidate commit's log and run the paired comparison below.

## Local checks

From the repository root with the checkout's Python environment active, run
`sh verify.sh`. This byte-compiles source and tests, runs `python -m unittest
discover -s tests -v`, then runs `python tests/measure.py`. The last command
alone prints raw JSON. Keep local reports out of commits. The full suite needs a non-root
POSIX environment with local ephemeral sockets, symlinks and child processes.
All vaults and providers are synthetic. No account, real vault or model is needed.

During development run the affected unittest module first, then discovery.
Run the bounded comparison locally before committing changes to
retrieval, parsing, indexing or storage and before release. Allow two minutes
for tests and another two for measurement on a development machine. These are
planning budgets. Record an overrun and investigate instead of silently
reducing the dataset or treating hosted wall time as a release gate.

## Deterministic selection checks

The existing unittest discovery step on each Python version includes the
strict benchmark and historical selection cases. To run just those checks
without a listener or model, use the following command from the checkout.

```sh
python -m unittest discover -s tests -p test_memory.py -k historical_companion -k strict_benchmark -k selective -k recovery -k speed -v
```

The small benchmark reuses the 24-file fixture, including all 15 core
requests, with lexical indexing. It checks every expected source and answer,
six empty responses, at most five extra passages in the pass, versioned
citations, exclusions and zero provider calls. History cases exercise
competing records, budget limits, repeatability and the omitted-range handle.
They also check that ordinary requests retain source diversity. These are
selection gates. Timing and vocabulary challenges remain visible separately
in the bounded measurement report.

The separate `selection` section in `python tests/measure.py` covers
complementary passages, simple and hyphenated table keys with units, and an alias whose
opening overlaps another hit. The same synthetic cases gate unittest
discovery. Other cases check that the default preserves indirect field
evidence, independent sources and linked qualifications under pressure.
Tests also cover fenced examples, duplicate titles, opt-in field filtering,
SQLite contention, host selection controls and opt-in query vector reuse.
The local synthetic provider checks call counts and error handling only.

The `fields` section distinguishes a withheld measurement sheet, topical
evidence without a requested price, an explicit price and a price expressed
in words. A warning with evidence does not count as withholding. Regression
tests also cover related names, transfers, metadata, table columns, links
and prose after a code fence. The dense control checks source rotation
and changing exclusion rules within the same client. It counts repeated
exclusion checks on consecutive chunks of allowed and excluded files.
Only the last path and rule list share a decision on one request's
connection. Every returned source still goes through live validation. Time thresholds
are deliberately separate from these functional assertions.

Each scale also reports `strict_cost` after the original timed workload.
It includes eight raw dispatch times, statuses and selection counts for
a small lookup, a broad query, and the same broad query with the main
matching files excluded. Check for timeouts and returns from excluded paths. Other files can
still match the same query.
The first sample includes first use on a new client. The remaining seven
are warm. Their nearest-rank p95 is the maximum. Compare pooled raw
measurements on identical fixtures and alternate revision order to reduce
host and cache bias. Do not average percentiles or infer a general speedup
from one family. The tests check ranking order, the exact pool boundary,
version changes with preserved timestamps, link revocation, directory
replacement and writer access after dispatch.

Real embedding comparisons require separate opt-in and a pinned local model.
Keep them outside default CI. Use isolated synthetic inputs, a fixed query
list, explicit time and repetition limits, and separate manual and strict
results. Freeze the candidate before viewing held-out results. Record failed
calls and compare individual omissions and irrelevant selections alongside
aggregate counts. When evaluating query reuse, compare the same ordered
prompts with and without `embed.query_cache()`. Start a fresh scope for
each mode and corpus. Report the number of distinct queries, actual query
and identity calls, first-use latency and repeat latency separately. Check
that hits still reject changed or excluded notes and that a model change
cannot reuse an old vector. A repeat-heavy speedup says little about a
workload of unique requests.

## Comparison protocol

Use the same measurement file and environment at both source revisions.
Record SHA, local modifications, Python, SQLite, dependency versions and OS.
Build fresh temporary vaults of 24, 160 and 800 files. Each includes a
1,001-heading note with a middle fact. There are 12 fixed requests and three
separately generated lexical variants using seed 819. Keep their source and
answer labels independent of ranking. Rotate additional blind scenarios when
changing selection. Never use a nondeterministic judge or train on the test
strings. A separately scored four-case challenge uses the same notes after
timing, including paraphrases without matching words. It was added after
the first baseline, then compared on both revisions. A small lexical fixture can saturate without measuring semantic recall.

One first pass and seven warm passes cover reads, outline, single-path status,
versioned append, incremental indexing, literal search, retrieval and context.
The first pass includes first use of each request in the same process. It
does not flush filesystem caches or measure machine startup. A final two-thread
burst makes four requests. Report raw milliseconds, median and nearest-rank
p95 separately. At seven samples the tail is the maximum. Retrieval/context
timing pools 15 requests per pass. The context measurement repeats retrieval
and includes packing plus the strict host callback. No answer is generated.

The mixed loop ends with a literal scan. Its next append follows another
read, outline and status check. Filesystem sync waits can move between those
operations. At 800 files, after grading, compare seven direct durable appends
with seven immediately following a scan. Report the scan plus append as well.
For each mixed edit, compare `index_cycle` (open through close) alongside
`open`, `edit_index` and `close`. The first SQLite write can move between
these phases when initialization changes. Compare per-trial totals directly
instead of summing medians.

The baseline uses the existing manual hybrid query with a measurement-only
wrapper packing complete hits. There was no automatic endpoint on that
revision. The same manual comparison remains alongside automatic dispatch.
The in-process fake returns deterministic 16-dimensional vectors and counts
requests to the provider boundary. It measures protocol activity, never
real embedding quality, network latency, provider fees or throughput.

The common limit is five passages and 1,800 compact JSON characters for the
evidence array. Count retained labeled source and answer pairs, passage
precision, irrelevant rows, identical path/text duplicates, abstentions on
negative requests, source version and line mismatches, missing citations,
stale text, revoked selections, partial disclosures and provider requests.
The report includes all selected paths and every missing label. A linked
note outside the labels counts as noise even if plausibly useful. Repeated
passes differing from the first are listed. Strict counters and source
regressions in unittest gate changes independently of timings.

Compare in adjacent runs on the same machine. Flag a median above twice the
paired reference in two repeats when the observed ranges separate. This
conservative investigation threshold allows substantial filesystem jitter,
especially for durable writes. Check the raw distribution and p95, repeat in
reverse order and label overlapping or inconsistent results inconclusive.
Never trade citation integrity, permission checks or a material coverage loss
for lower latency. Do not infer a universal latency target or semantic quality
from this benchmark.

## 0.3.0 synthetic results

A separate development comparison measured the complete strict dispatch
through its callback before and after the final reader optimizations.
Both implementations used the same selection rules. This comparison
used an earlier development reader as the baseline. The v0.2.0 release
had no automatic adapter.

On a single shared host, the two readers ran against the same synthetic
files and SQLite database for each group. Each ran first in 990 pairs.
The mixed run included fresh and reused clients, lexical requests,
linked notes, exclusions and corpora up to 800 files. The default limit
was five passages, 1,800 compact JSON characters and a cooperative 250 ms
deadline. Of the 1,980 pairs, 96 used tighter evidence limits. Times below
are pooled milliseconds with nearest-rank p95. Subsets overlap.

| Workload | Pairs | Median before → after | Median reduction | p95 before → after | p95 reduction |
| --- | ---: | ---: | ---: | ---: | ---: |
| Mixed | 1,980 | 5.052 → 4.290 | 15.08% | 18.752 → 13.913 | 25.81% |
| Default limits | 1,884 | 5.050 → 4.277 | 15.31% | 18.759 → 14.307 | 23.73% |
| Long note | 48 | 22.840 → 9.267 | 59.43% | 86.442 → 22.451 | 74.03% |
| Dense matches | 24 | 51.872 → 22.874 | 55.90% | 102.888 → 65.546 | 36.29% |
| One linked request | 24 | 5.077 → 4.354 | 14.23% | 10.350 → 15.979 | −54.39% |
| Exclusion-heavy | 24 | 10.036 → 8.431 | 15.99% | 19.001 → 27.140 | −42.84% |

All 1,980 returned contexts matched across the pair, with zero strict
provider requests. Overall latency did not halve. The last two p95 values
worsened. Small samples, scheduling and shared filesystem caches limit
tail comparisons. The measurements exclude client construction, answer
generation and optional manual query-vector reuse.

On a separate 113-case synthetic evaluation, 65 of 78 answerable requests
returned every required passage and qualification. Of 308 selected
passages, 215 contained no required span. The reader withheld evidence
in 5 of 16 ordinary no-answer cases, 12 of 12 freshness cases and 3 of 7
ambiguity cases. On a further 28 cases it covered 18 of 20 positives and
withheld on just 1 of 8 negatives. A warning with evidence earns no credit
for withholding. A current source can still quote an obsolete decision.

These aggregate development results use additional fixtures beyond
`tests/measure.py`. Running that command exercises the portable checks
above. It does not reproduce the expanded evaluation or establish general
answer accuracy, semantic quality or a guaranteed speedup.
