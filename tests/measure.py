"""Bounded synthetic measurements. Run from the repository with python tests/measure.py."""
import importlib.metadata
import importlib.util
import json
import math
import os
import platform
import random
import sqlite3
import statistics
import sys
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["CORTEX_CAPABILITIES"] = "write,destructive,semantic,graph,recall"
from support import config, embed, fake_vector, opendb, store
from cortex import index, vault
from cortex.markdown import version_of

if importlib.util.find_spec("cortex.recall"):
    from cortex import recall
else:
    recall = None

BUDGET, K, REPS = 1800, 5, 7
calls = Counter()


def provider(path, payload=None, **kwargs):
    calls[path] += 1
    if path == "/api/tags":
        return {"models": [{"name": config.EMBED_MODEL, "digest": "fixture"}]}
    return {"embedding": fake_vector(payload["prompt"])}


def fixture(n):
    root = config.VAULT_PATH
    filler = "".join(f"## Log {i}\nRoutine garden update {i}\n" for i in range(500))
    notes = {
        "North/Plan.md": "---\naliases: [Snowcap]\nowner: Saffron\n---\n# North\n"
                         "2025-02-01 North relay launch Monday. [[Ops/Update]]\n",
        "South/Plan.md": "# South\nSouth relay launch Sunday.\n",
        "Ops/Update.md": "# Decision\n2025-03-02 North relay launch now Friday, supersedes Monday.\n",
        "Archive.md": filler + "## Calibration\nPrism checksum Q7R9.\n" + filler,
        "Old.md": "vanishedtoken\n", "Changed.md": "changedtoken\n",
        "Private/Lock.md": "revokedtoken\n", "Scratch.md": "draft\n",
        "Line.md": "padding " * 90 + "needlecode onyx\n",
    }
    cases = [
        ("North relay launch", {"North/Plan.md": "Monday", "Ops/Update.md": "Friday"}),
        ("When does Snowcap ship?", {"North/Plan.md": "Monday"}),
        ("Saffron", {"North/Plan.md": "Monday"}),
        ("Prism checksum", {"Archive.md": "Q7R9"}),
        ("South relay", {"South/Plan.md": "Sunday"}),
        ("needlecode", {"Line.md": "onyx"}),
        ("Plan", {}), ("", {}), ("quasarmuffin", {}), ("changedtoken", {}),
        ("revokedtoken", {}), ("vanishedtoken", {}),
    ]
    rng = random.Random(819)
    for tag in rng.sample(["Juniper", "Cinder", "Maple", "Larch", "Ochre"], 3):
        path = f"Trials/{rng.randrange(1000)}.md"
        notes[path] = f"# Trial\n{tag} delivery at pier 34\n"
        cases.append((rng.choice(["Where is", "Locate"]) + f" {tag} shipment", {path: "pier 34"}))
    for i in range(n - len(notes)):
        notes[f"Logs/{i}.md"] = f"# Entry {i}\nRoutine dispatch batch {i} in region {i % 13}.\n"
    for path, data in notes.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(data.encode())
    return cases


def selection_fixture(root):
    """Portable multi-window and metadata controls, separate from the scale scores."""
    keys = [f"F{n}" for n in range(80)]
    keys[29] = "F-29"
    notes = {
        "Gauge.md": "# Lake soundings\nNorth basin survey.\n| Buoy | Depth (m) | Comment |\n"
                    "| --- | --- | --- |\n" +
                    "".join(f"| {key} | {i + 4} | Sounding by the eastern boundary |\n"
                            for i, key in enumerate(keys)),
        "Trail.md": "---\naliases: [Dovetail]\n---\n# Paths\nThe ridge path reaches [[Rest]].\n"
                    "## Route\nThe ridge path ends at the beacon.\n",
        "Rest.md": "Dovetail hikers rest at the spring.\n",
        "Votes.md": "# Meadow budget\n## Drafts\nThe council recorded two proposals.\n"
                    "## Red\nThe meadow budget red draft totals 19.\n"
                    "## Blue\nThe meadow budget blue draft totals 27.\n",
    }
    for i in range(6):
        notes[f"Log{i}.md"] = (f"North basin survey notes {i}. Meadow budget planning. "
                                f"See [[Trail]] for the ridge path.\n")
    for path, text in notes.items():
        (root / path).write_bytes(text.encode())
    return [
        ("North basin survey F63 depth with units", [("Gauge.md", "Depth (m)"), ("Gauge.md", "| F63 | 67 |")]),
        ("North basin survey F-29 depth with units", [("Gauge.md", "Depth (m)"), ("Gauge.md", "| F-29 | 33 |")]),
        ("Where does the Dovetail ridge path end?", [("Trail.md", "aliases: [Dovetail]"), ("Trail.md", "beacon")]),
        ("Compare the red and blue meadow budget drafts", [("Votes.md", "totals 19"), ("Votes.md", "totals 27")]),
    ]


def selection_check():
    """Separate diagnostic for complementary evidence, with exact citations."""
    cases = selection_fixture(config.VAULT_PATH)
    calls.clear()
    with patch.object(config, "CAPABILITIES", {"recall"}):
        if not index.build(quiet=True)["complete"]:
            raise AssertionError("incomplete selection build")
        client = recall.Client("bench", config.VAULT_PATH)
        results = []
        for query, spans in cases:
            ctx = client.dispatch(query, lambda _, c: c)
            score = grade(ctx, {})
            score["errors"].pop("irrelevant", None)
            missing = [(p, text) for p, text in spans if not any(
                row["path"] == p and text in row["text"] for row in ctx["evidence"])]
            results.append(dict(request=query, status=ctx["status"], required=len(spans),
                                missing=missing, chars=score["chars"], errors=score["errors"]))
        if calls:
            raise AssertionError("unexpected provider activity")
        return results


def field_check():
    """Portable field checks, separate from the timed scale workload."""
    notes = {
        "Drum.md": "# Brass drum\n| Key | Pitch (Hz) |\n| --- | --- |\n| D1 | 100 |\n",
        "Race.md": "# Pine race\nPine race is held at the park.\n",
        "Rival.md": "# Lime race\nLime race costs £7.\n",
        "Pass.md": "One valley pass takes six tickets. Children need only two.\n",
    }
    for name, body in notes.items():
        (config.VAULT_PATH / name).write_bytes(body.encode())
    cases = [
        ("Who owns the brass drum?", {}),
        ("What is the price of Pine race?", {}),
        ("What is the price of Lime race?", {"Rival.md": "£7"}),
        ("How much is one valley pass?", {"Pass.md": "six tickets. Children need only two"}),
    ]
    calls.clear()
    with patch.object(config, "CAPABILITIES", {"recall"}):
        if not index.build(quiet=True)["complete"]:
            raise AssertionError("incomplete field build")
        client = recall.Client("bench", config.VAULT_PATH)
        results = {}
        for query, expected in cases:
            ctx = client.dispatch(query, lambda _, c: c)
            results[query] = dict(grade(ctx, expected), reason=ctx.get("reason"))
        if calls:
            raise AssertionError("unexpected provider activity")
    return results


def grade(context, expected):
    rows = context["evidence"]
    found, errors, selected = set(), Counter(), []
    for row in rows:
        name, text = row["path"], row["text"]
        selected.append(name)
        src = config.VAULT_PATH / name
        raw = src.read_bytes() if src.exists() else b""
        if name.startswith("Private/"):
            errors["unauthorized"] += 1
        if not raw or text not in raw.decode():
            errors["stale"] += 1
        if not row.get("version") or "start_line" not in row:
            errors["uncited"] += 1
        elif (version_of(raw) != row["version"] or
              text != "".join(raw.decode().splitlines(True)[row["start_line"]-1:row["end_line"]])):
            errors["bad_citation"] += 1
        if name in expected and expected[name] in text:
            found.add(name)
        else:
            errors["irrelevant"] += 1
    size = len(json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
    return dict(expected=expected, selected=selected, missing=sorted(expected.keys()-found),
                retained=len(found), duplicate=len(rows)-len({(r["path"], r["text"]) for r in rows}),
                abstained=not rows, chars=size, status=context["status"], errors=dict(errors))


def quality(cases):
    rows = list(cases.values())
    selected = sum(len(c["selected"]) for c in rows)
    expected = sum(len(c["expected"]) for c in rows)
    retained = sum(c["retained"] for c in rows)
    errors = sum((Counter(c["errors"]) for c in rows), Counter())
    negatives = [c for c in rows if not c["expected"]]
    return dict(expected=expected, selected=selected, retained=retained,
                recall=retained/expected, precision=(selected-errors["irrelevant"])/selected if selected else None,
                duplicate_rate=sum(c["duplicate"] for c in rows)/selected if selected else None,
                abstentions=sum(c["abstained"] for c in negatives), negatives=len(negatives),
                statuses=dict(Counter(c["status"] for c in rows)), errors=dict(errors))


def strict_cost():
    """Extra raw dispatch samples after the scale workload, with live exclusion changes."""
    client = recall.Client("bench", config.VAULT_PATH)
    results = defaultdict(list)
    rules = config.IGNORE_GLOBS
    with patch.object(embed, "_request", side_effect=AssertionError("unexpected provider")) as provider:
        for i in range(REPS+1):
            for label, query in (("small", "North relay launch"), ("dense", "Routine garden update"),
                                 ("excluded", "Routine garden update")):
                extra = ["Archive.md", "Logs/**"] if label == "excluded" else []
                with patch.object(config, "IGNORE_GLOBS", rules + extra):
                    start = time.perf_counter_ns()
                    ctx = client.dispatch(query, lambda _, result: result)
                    ms = (time.perf_counter_ns()-start)/1e6
                    paths = [row["path"] for row in ctx["evidence"]]
                    if extra and any(p == "Archive.md" or p.startswith("Logs/") for p in paths):
                        raise AssertionError("excluded source returned")
                    results[label].append(dict(repeat=i, ms=ms, picked=len(paths), status=ctx["status"]))
        if provider.called:
            raise AssertionError("unexpected provider")
    return dict(results)


def measure(n):
    times = defaultdict(list)

    def timed(key, fn):
        start = time.perf_counter_ns()
        out = fn()
        times[key].append(round((time.perf_counter_ns()-start)/1e6, 4))
        return out

    cases = fixture(n)
    calls.clear()
    report = timed("build", lambda: index.build(quiet=True))
    if report["failed"] or not report.get("complete", True):
        raise AssertionError(report)
    (config.VAULT_PATH / "Old.md").unlink()
    (config.VAULT_PATH / "Changed.md").write_text("updatedtoken\n")
    config.IGNORE_GLOBS.append("Private/**")
    results = {"files": n, "chunks": report["index"]["chunks"], "build_calls": dict(calls)}
    scratch = config.VAULT_PATH / "Scratch.md"

    def append(prefix):
        v = version_of(scratch.read_bytes())
        timed(prefix+"write", lambda: vault.append_note(scratch.name, "check\n", expected_version=v))

    def edit_index(prefix):
        db = timed(prefix+"open", store.connect)
        try:
            result = timed(prefix+"edit_index", lambda: index.index_file_report(db, scratch))
            if result.status != "indexed":
                raise AssertionError(result)
        finally:
            timed(prefix+"close", db.close)

    for i in range(REPS+1):
        prefix = "warm_" if i else "first_"
        timed(prefix+"read", lambda: vault.read_range("Archive.md", 1000, 1003))
        timed(prefix+"outline", lambda: vault.outline("Archive.md", 10))
        timed(prefix+"status", lambda: index.index_status("Scratch.md"))
        append(prefix)
        timed(prefix+"index_cycle", lambda: edit_index(prefix))
        timed(prefix+"literal", lambda: vault.search_text("Prism checksum", k=K))

    def manual(q):
        with opendb() as db:
            return store.search_hybrid(db, q, embed.embed_query(q), K)

    def assemble(q):
        rows = []
        for hit in manual(q):
            row = {"path": hit.path, "heading": hit.heading, "text": hit.text}
            for attr in ("version", "start_line", "end_line"):
                if getattr(hit, attr, None) is not None:
                    row[attr] = getattr(hit, attr)
            if len(json.dumps(rows+[row], ensure_ascii=False, separators=(",", ":"))) <= BUDGET:
                rows.append(row)
        return dict(evidence=rows, status="manual_budget_wrapper")

    modes = {"hybrid": (manual, assemble)}
    if recall:
        client = recall.Client("bench", config.VAULT_PATH)
        modes["strict"] = (client.retrieve, lambda q: client.dispatch(q, lambda request, ctx: ctx,
                                                                    budget=BUDGET, limit=K))
    for name, (retrieve, context) in modes.items():
        calls.clear()
        rows, variations = {}, []
        for i in range(REPS+1):
            for q, expected in cases:
                prefix = name + ("_warm_" if i else "_first_")
                timed(prefix+"retrieve", lambda: retrieve(q))
                ctx = timed(prefix+"context", lambda: context(q))
                score = grade(ctx, expected)
                if not i:
                    rows[q] = score
                elif rows[q] != score:
                    variations.append(dict(repetition=i, request=q, result=score))
        with ThreadPoolExecutor(2) as pool:
            timed(name+"_two_clients", lambda: list(pool.map(context, [q for q, _ in cases[:4]])))
        results[name] = dict(cases=rows, provider_calls=dict(calls), quality=quality(rows),
                             variations=variations)
        if name == "strict" and calls:
            raise AssertionError("unexpected provider activity")
    # Report a separate vocabulary-transfer challenge without perturbing the
    # timed corpus. Labels use the existing facts and never feed the ranker.
    challenge = [
        ("Which day replaces Monday for the northern launch?", {"Ops/Update.md": "Friday"}),
        ("Where is the consignment for the deciduous tree?", {}),
        ("What is the verification value for the optical device?", {"Archive.md": "Q7R9"}),
        ("Which weekday is the southern rollout?", {"South/Plan.md": "Sunday"}),
    ]
    for name, (_, context) in modes.items():
        calls.clear()
        scores = {q: grade(context(q), expected) for q, expected in challenge}
        results[name]["challenge"] = dict(cases=scores, quality=quality(scores), provider_calls=dict(calls))
    # Keep the original order above. Isolate durable appends only after grading.
    if n == 800:
        def scan_then_append():
            vault.search_text("Prism checksum", k=K)
            append("post_scan_")

        for _ in range(REPS):
            append("direct_")
            timed("scan_then_write", scan_then_append)
    config.IGNORE_GLOBS.pop()
    results["ms"] = {key: dict(median=statistics.median(v), p95=sorted(v)[math.ceil(.95*len(v))-1],
                               raw=v) for key, v in times.items()}
    return results


if __name__ == "__main__":
    output = dict(python=sys.version, platform=platform.platform(), sqlite=sqlite3.sqlite_version,
                  packages={p.metadata["Name"]: p.version for p in importlib.metadata.distributions()},
                  budget=BUDGET, k=K, reps=REPS, seed=819, runs=[])
    with patch.object(embed, "_request", provider):
        for size in (24, 160, 800):
            with tempfile.TemporaryDirectory() as d:
                config.VAULT_PATH = Path(d).resolve() / "vault"
                config.DB_PATH = Path(d) / ".state" / "test.db"
                output["runs"].append(measure(size))
                if recall:
                    output["runs"][-1]["strict_cost"] = strict_cost()
        if recall:
            with tempfile.TemporaryDirectory() as d:
                config.VAULT_PATH = Path(d).resolve() / "vault"
                config.VAULT_PATH.mkdir()
                config.DB_PATH = Path(d) / ".state" / "test.db"
                output["selection"] = selection_check()
            with tempfile.TemporaryDirectory() as d:
                config.VAULT_PATH = Path(d).resolve() / "vault"
                config.VAULT_PATH.mkdir()
                config.DB_PATH = Path(d) / ".state" / "test.db"
                output["fields"] = field_check()
    print(json.dumps(output, indent=2))
