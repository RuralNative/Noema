# Memory limits and recovery

The default maximum is **2 GB (2,000,000,000 bytes)** per launch. This is a ceiling. Noema neither reserves that much memory nor requires a 2 GB minimum. Set a lower budget when sharing a machine. Only a verified OS limit gives hard containment.

| Startup environment variable | Default | Accepted values |
| --- | --- | --- |
| `CORTEX_MEMORY_BYTES` | 2000000000 | 256000000 through 2000000000 |
| `CORTEX_CACHE_BYTES` | Smaller of 32000000 and one sixteenth of the memory limit | 0 through one eighth of the memory limit |
| `CORTEX_REQUIRE_CONTAINMENT` | 0 | 1 requires a matching cgroup at startup, 0 allows preventive controls alone |

Use unsigned decimal integers without suffixes or whitespace. Explicit environment values override the defaults at import. Invalid values stop startup. Zero cache disables parsed-note and query-vector retention. All working limits still apply. Existing v0.3.1 databases need no migration. Restart the launch to change the settings. The profile command reports configured bytes and the containment check without opening a database.

## Run with hard containment on Linux

Use a cgroup v2 scope with the memory controller available and swap disabled for that scope. For example, in an activated environment with a user systemd manager, run these checks separately. The first rounds the default down to a 4 KiB page boundary.

```sh
systemd-run --user --scope --collect -p MemoryMax=1999998976 -p MemorySwapMax=0 \
  env CORTEX_REQUIRE_CONTAINMENT=1 CORTEX_MEMORY_BYTES=2000000000 cortex-index profile

systemd-run --user --scope --collect -p MemoryMax=256000000 -p MemorySwapMax=0 \
  env CORTEX_REQUIRE_CONTAINMENT=1 CORTEX_MEMORY_BYTES=256000000 CORTEX_CACHE_BYTES=8000000 cortex-index profile
```

Check for `"contained": true`. Use the same wrapper **on the actual command** in place of `cortex-index profile` for each build, server, watcher or other entry point. Keep the existing vault, capability and provider settings. A profile check does not constrain future launches. For stdio, keep launcher diagnostics off protocol stdout. A suitably configured existing container also works if its leaf controls are visible. Round down for other page sizes. Required mode checks the current leaf's numeric `memory.max`, zero `memory.swap.max` and readable `memory.current`. It can refuse a hidden or ancestor-only limit. Keep those controls in force throughout the launch.

The kernel continuously accounts for the group, including descendants, anonymous memory, allocator arenas, charged file pages, SQLite and WAL pages and kernel allocations. Shared pages may be charged elsewhere. Limits can briefly overshoot. The kernel may kill a process as a last resort. Persistent database and model bytes on disk are separate. Threads share one runtime budget. Independently started commands, worker processes and other instances have independent admission counters. Put all of them under one common OS limit to cap their sum. A program embedding Noema must include its other allocations. Noema starts no supervisor and makes no system settings changes.

Without that isolation, Python checks are preventive. They sample current group charges when the visible limit fits, otherwise Linux process RSS, macOS peak RSS or a fixed allowance on other platforms including Windows. Samples occur at entry and major allocations and batches. They can miss spikes. Windows and macOS hard containment is unverified and required mode fails there. Virtual address space is a poor proxy for resident memory. Third-party PDF and YAML parsing, regex engines, SDK message decoding, filesystem event queues, serialization, native SQLite and optional external commands can allocate outside the estimates. Give trusted clients bounded inputs. Keep unnecessary capabilities disabled.

## Sizing and pressure

The smallest supported setting exercised with a synthetic 24-note, 1,024-section index is 256,000,000 bytes. That check uses a lightweight provider stand-in. Real workloads depend on note shape, vector width, client libraries and concurrent activity. Leave room for the OS, other apps and any embedding runtime. A separately running Ollama and its workers use additional host RAM and possibly GPU memory. In one isolated CPU test with 768-dimensional nomic-embed-text, observed runner and server high-water RSS reached about 325 MiB and 37 MiB separately. These observations are neither reservations nor bounds. Noema never budgets a shared provider by changing its settings.

* The shared LRU charges estimated bytes before retention, including Unicode text, container and line overhead, titles, offsets and vector elements. It holds at most 16 parsed sources up to 256,000 characters each, 64 vectors per opt-in query scope and 256 total entries. An oversized entry bypasses retention. A hit still needs current source checks or the live model identity. Cache eviction drops references. Active requests and the allocator can keep pages resident. Python hosts can call `cortex.memory.clear_caches()`. Small separate metadata caches hold at most eight compiled exclusion sets and eight bounded identities. Neither stores path decisions.
* Admission keeps 20% headroom, limits any single expansion estimate to 40% and the sum of active calls' largest estimates to 60%. It also checks current usage. Up to four outer operations run per process, one per 256 MB with a floor of one. Above 60% usage new work drains toward one slot. At most eight calls wait FIFO for up to half a second. Nested calls share the slot. HTTP also caps workers before starting threads and applies a socket timeout. Watcher overflow requests reconciliation, with at most two retries per failed update.
* Source reads and writes are bounded by one sixty-fourth of the effective limit, up to 32,000,000 bytes. The default permits about 31.25 MB. Existing external index and strict-reader restrictions still apply. Structure, expanded headings, graph edges, result collections and old and new snapshots have separate estimates. Even a short file with many lines or repeated headings can exceed them. SQLite targets 6 MiB of page cache per connection, disables database mmap and keeps its normal WAL and sync policy. The page target does not cover all native allocations. Document vectors are packed before the transaction in batches of at most 64, reduced with available room. The provider endpoint and configured batch opt-in stay unchanged.
* A refused call returns `resource_limit` with `scope`, `limit_bytes`, `complete=false`, `retryable` and an action. The CLI exits nonzero and reports JSON on stderr. MCP tools return JSON text. HTTP uses 413 for size and 503 for temporary pressure. Strict recall reports unavailable. The watcher reports failure and can require a manual rebuild. If retryable, let other work finish before retrying. Otherwise narrow the folder, request fewer results, reduce the cache or split an oversized note. A line range still needs the source to fit for version checking.
* Index changes commit per file. A failed file keeps its last committed snapshot. Earlier complete files can remain committed. Check `cortex-index status`, then run `cortex-index build` again after relieving pressure. Recheck status after an interruption. Never assume a refused build finished. For rollback, stop the affected process, restore the prior source and launch settings, and retain a compatible database or rebuild a separate one.
