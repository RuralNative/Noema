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
