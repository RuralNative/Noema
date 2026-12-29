"""Owner-only CLI for the Noema engine bundled with this Hermes plugin."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path


GROUPS = {
    "read": "search_text search_property get_note get_note_range get_outline get_section get_metadata list_notes list_folders vault_stats deadlines index_status check_links reindex",
    "graph": "backlinks outgoing_links graph_overview graph_path graph_hubs graph_communities graph_bridges graph_export",
    "semantic": "semantic_search related_notes search_filtered hybrid_search suggest_links",
    "write": "write_note append_note patch_note set_property create_from_template daily_note",
    "destructive": "delete_note move_note",
    "network": "lookup_paper",
}
OPTIONS = ("graph", "recall", "semantic", "semantic-graph", "semantic-watch", "write",
           "destructive", "network", "http", "http-write", "generation")
REQUIRES = {"destructive": {"write"}, "http-write": {"http", "write"},
            "semantic-watch": {"semantic"}, "semantic-graph": {"semantic", "graph"},
            "generation": {"network", "http", "semantic"}}
ENGINE_DEPS = ("sqlite-vec>=0.1.6,<0.2", "mcp>=1.2,<2", "watchdog>=4,<8",
               "pyyaml>=6,<7", "ruamel.yaml>=0.18,<0.20", "pypdf>=4,<8")


def provision_engine(launcher):
    # Hermes uses MCP 2; the standalone Noema engine uses FastMCP 1.x.
    # Have the native package manager build an isolated side environment.
    argv = [launcher, "pm", "environment", "noema-engine-v2"]
    for requirement in ENGINE_DEPS:
        argv.extend(("--requirement", requirement))
    result = subprocess.run(argv, check=True, stdout=subprocess.PIPE, text=True, timeout=180)
    interpreter = Path(result.stdout.strip())
    if not interpreter.is_absolute() or not interpreter.is_file():
        raise ValueError("Native package manager did not return an engine interpreter")
    return str(interpreter)


def launch_engine(binding, module, *arguments, timeout=None, replace=False):
    root = Path(__file__).resolve().parent
    env = {k: v for k, v in os.environ.items() if not k.startswith("CORTEX_") and k != "OLLAMA_HOST"}
    env.update(engine_env(binding))
    argv = [binding["interpreter"], "-E", "-s", "-m", module, *arguments]
    if replace and os.name == "posix":
        os.chdir(root)
        os.execve(argv[0], argv, env)
    return subprocess.run(argv, cwd=root, env=env, timeout=timeout).returncode


def configure_parser(parser):
    sub = parser.add_subparsers(dest="operation", required=True)
    p = sub.add_parser("setup", help="Review, initialize and connect a vault")
    p.add_argument("--vault", required=True, type=Path)
    p.add_argument("--state-dir", type=Path, help="Private index directory outside the vault")
    p.add_argument("--lock-dir", type=Path, help="Existing private note-write lock directory for a coordinated cutover")
    p.add_argument("--connect-timeout", type=float, help="Preserve an existing MCP startup timeout in seconds")
    p.add_argument("--alias", choices=("noema", "cortex"), default="noema",
                   help="Use the historical cortex alias only if it is not already owned by another engine")
    p.add_argument("--shared-index", action="store_true", help="Attach to the owner's initialized --state-dir read-only")
    p.add_argument("--tool", action="append", help="Exact tool allowlist (repeat for each existing grant)")
    p.add_argument("--capability", action="append", choices=OPTIONS)
    p.add_argument("--extra-root", action="append", type=Path, default=[])
    p.add_argument("--pull-local-model", action="store_true",
                   help="Allow Ollama to download nomic-embed-text into its current local model store")
    p.add_argument("--yes", action="store_true", help="Accept the displayed vault/index and data-access effects")
    p = sub.add_parser("recall-on", help="Allow one authenticated sender and surface to receive automatic context")
    p.add_argument("platform", choices=("slack", "telegram", "discord"))
    p.add_argument("sender_id")
    p.add_argument("session_id", help="Exact Hermes session ID approved to receive evidence")
    p.add_argument("--yes", action="store_true", required=True,
                   help="Confirm relevant source excerpts may be sent with this sender's turns")
    for command, help_text in {
        "status": "Report saved bindings and engine identity",
        "refresh": "Reconcile the private index using the saved configuration",
        "repair": "Refresh the index and restore the owned MCP binding",
        "disconnect": "Disable the owned MCP connection without deleting state",
        "recall-off": "Stop automatic context for all senders in this profile",
        "serve": "Run the managed stdio endpoint (normally invoked by Hermes)",
        "watch": "Run one foreground filesystem watcher (stop with Ctrl-C)",
        "web": "Serve the bundled web UI and JSON API on loopback",
        "http-mcp": "Serve the optional streamable HTTP MCP endpoint on loopback",
    }.items():
        sub.add_parser(command, help=help_text)


def engine_env(binding):
    env = {
        "CORTEX_VAULT": binding["vault"],
        "CORTEX_DB": str(Path(binding["state_dir"]) / "index.db"),
        "CORTEX_CAPABILITIES": ",".join(binding["capabilities"]),
        "CORTEX_EXTRA_ROOTS": os.pathsep.join(binding["extra_roots"]),
        "CORTEX_ALLOW_EXEC": "0",
        "CORTEX_INDEX_READ_ONLY": "1" if binding.get("shared_index") else "0",
        "OLLAMA_HOST": "http://127.0.0.1:11434",
        "CORTEX_EMBED_MODEL": "nomic-embed-text",
        "CORTEX_EMBED_DIM": "768",
    }
    if binding.get("lock_dir"):
        env["CORTEX_LOCK_DIR"] = binding["lock_dir"]
    return env


def _engine(binding):
    # Never inherit an unrelated Noema installation's source or model target.
    for key in list(os.environ):
        if key.startswith("CORTEX_") or key == "OLLAMA_HOST":
            os.environ.pop(key, None)
    os.environ.update(engine_env(binding))
    os.umask(0o077)


def _allowlist(binding):
    caps = set(binding["capabilities"])
    names = GROUPS["read"].split()
    for cap, tools in GROUPS.items():
        if cap in caps:
            names.extend(tools.split())
    allowed = set(names)
    if binding.get("shared_index"):
        allowed.discard("reindex")
    explicit = binding.get("tools")
    if explicit is not None:
        if not set(explicit) <= allowed:
            raise ValueError("Exact tool list contains a tool outside the selected capabilities")
        allowed = set(explicit)
    return sorted(allowed)


def _entry(binding, launcher, home):
    entry = {"command": launcher, "args": ["noema", "serve"],
            "env": {"HERMES_HOME": str(home)}, "enabled": True,
            "sampling": {"enabled": False}, "tools": {"include": _allowlist(binding)}}
    if binding.get("connect_timeout") is not None:
        entry["connect_timeout"] = binding["connect_timeout"]
    return entry


def _enforce_owned(current, desired):
    if current is None:
        return
    if not isinstance(current, dict) or any(current.get(k) != desired[k] for k in ("command", "args", "env")):
        raise ValueError("The requested MCP alias belongs to another installation; it was not changed")


def _private_state(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if (hasattr(os, "getuid") and info.st_uid != os.getuid()) or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("Index directory must be owner-only (0700)")
    for name in ("index.db", "index.db-wal", "index.db-shm", "locks"):
        target = path / name
        if target.is_symlink() or (target.exists() and stat.S_IMODE(target.stat().st_mode) & 0o077):
            raise ValueError("Existing index files and locks must be private and not symlinks")


def _binding(args, home, previous):
    vault = args.vault.expanduser().resolve(strict=True)
    state = (args.state_dir or home / "noema-data").expanduser().resolve()
    roots = sorted({str(p.expanduser().resolve(strict=True)) for p in args.extra_root})
    prior = previous or {}
    lock_dir = args.lock_dir if args.lock_dir is not None else prior.get("lock_dir")
    locks = Path(lock_dir).expanduser().resolve(strict=True) if lock_dir is not None else None
    if not vault.is_dir() or any(not Path(p).is_dir() for p in roots):
        raise ValueError("Vault and extra roots must be directories")
    for source in [vault, *map(Path, roots)]:
        if source == state or source in state.parents or state in source.parents:
            raise ValueError("The private index directory and all source roots must be separate")
        if locks is not None and (locks == source or source in locks.parents or locks in source.parents):
            raise ValueError("The private lock directory and all source roots must be separate")
    if locks is not None:
        info = locks.stat()
        if not locks.is_dir() or stat.S_IMODE(info.st_mode) & 0o077 or (hasattr(os, "getuid") and info.st_uid != os.getuid()):
            raise ValueError("Use an existing owner-only note-write lock directory")
        if args.shared_index:
            raise ValueError("A reader does not use note-write locks")
    if any(re.search(r"[," + re.escape(os.pathsep) + r"]", item) for item in roots):
        raise ValueError("Extra root names must not use engine path-list separators")
    caps = set(args.capability or ("graph", "recall"))
    for cap, required in REQUIRES.items():
        if cap in caps and not required <= caps:
            raise ValueError(f"{cap} also requires {', '.join(sorted(required))}")
    if args.shared_index and (not args.state_dir or caps & {"write", "destructive", "http", "http-write", "generation", "semantic-watch"}):
        raise ValueError("A shared-index reader needs an explicit state directory and read-only capabilities")
    binding = dict(vault=str(vault), state_dir=str(state), extra_roots=roots,
                   capabilities=sorted(caps), alias=args.alias, shared_index=args.shared_index,
                   tools=sorted(set(args.tool)) if args.tool is not None else (previous or {}).get("tools"))
    if locks is not None:
        binding["lock_dir"] = str(locks)
    if previous and previous.get("lock_dir") != binding.get("lock_dir"):
        raise ValueError("Changing the lock directory requires coordinated retirement of all old writers")
    timeout = args.connect_timeout if args.connect_timeout is not None else prior.get("connect_timeout")
    if timeout is not None:
        if not 1 <= timeout <= 600:
            raise ValueError("Connection timeout must be between 1 and 600 seconds")
        binding["connect_timeout"] = timeout
    if previous and (previous.get("alias", "noema") != args.alias or
                     previous.get("shared_index", False) != args.shared_index or
                     any(previous[k] != binding[k] for k in ("vault", "state_dir", "extra_roots"))):
        raise ValueError("Changing indexed sources or alias in place is refused; use a separate profile and new index")
    if not previous and not args.shared_index and (state / "index.db").exists():
        raise ValueError("Unowned existing index; use an empty state directory instead of adopting it in place")
    if args.shared_index and not (state / "index.db").is_file():
        raise ValueError("Shared index is missing; only the owner can initialize it")
    _allowlist(binding)
    return binding


def run(ctx, args):
    from hermes_cli.config import load_config_readonly, set_config_value
    from hermes_constants import get_hermes_home

    op = args.operation
    try:
        home = get_hermes_home()
        binding = ctx.get_config("binding")
        pending = ctx.get_config("pending_binding")
        alias = args.alias if op == "setup" else (binding or {}).get("alias", "noema")
        if alias not in {"noema", "cortex"}:
            raise ValueError("Saved MCP alias is not supported")
        config_key = f"mcp_servers.{alias}"
        current = (load_config_readonly().get("mcp_servers") or {}).get(alias)
        if op == "recall-off":
            ctx.set_config("recall_routes", {})
            if ctx.get_config("recall_routes") != {}:
                raise ValueError("Recall settings could not be read back")
            print("Automatic Noema recall is disabled.")
            return 0
        if op == "recall-on":
            if not isinstance(binding, dict) or "recall" not in binding["capabilities"]:
                raise ValueError("Complete vault setup with the recall capability before opting in")
            if not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value)
                       for value in (args.sender_id, args.session_id)):
                raise ValueError("Supply verified platform sender and Hermes session IDs")
            # Replace rather than accumulate identities implicitly.
            routes = {"platform": args.platform, "sender_id": args.sender_id, "session_id": args.session_id}
            ctx.set_config("recall_routes", routes)
            if ctx.get_config("recall_routes") != routes:
                raise ValueError("Recall settings could not be read back")
            print("Saved one automatic recall route. Verify the intended sender and chat before relying on it.")
            return 0
        if op == "setup":
            binding = _binding(args, home, binding or pending)
            print("Noema may download engine dependencies into a dedicated native Hermes environment. It will index the selected sources; source text stays in the private index and retrieved excerpts can reach your agent's model.")
            print(json.dumps(binding, ensure_ascii=False))
            if "http" in binding["capabilities"]:
                print("Loopback HTTP is not authenticated; only start it on a trusted local machine.")
            if "generation" in binding["capabilities"]:
                print("Generation uses Claude Code, may share source excerpts with its provider and may incur charges.")
            if not args.yes and (not sys.stdin.isatty() or input("Proceed [y/N]? ").strip().lower() != "y"):
                raise ValueError("Indexing not approved; nothing changed")
        elif not isinstance(binding, dict):
            raise ValueError("Run 'hermes noema setup --vault PATH' first")

        if op in {"setup", "repair", "disconnect"}:
            launcher = shutil.which("hermes")
            if not launcher:
                raise ValueError("Native Hermes launcher not found on PATH")
            desired = _entry(binding, str(Path(launcher).absolute()), home)
            _enforce_owned(current, desired)
            if op == "disconnect":
                if current is not None:
                    set_config_value(f"{config_key}.enabled", "false", force=True)
                    live = load_config_readonly()["mcp_servers"][alias]
                    if live.get("enabled") is not False:
                        raise ValueError("Native disconnect could not be read back")
                ctx.set_config("recall_routes", {})
                if ctx.get_config("recall_routes") != {}:
                    raise ValueError("Recall settings could not be read back")
                print("Disconnected in saved config; vault/index retained. Refresh active Hermes sessions before relying on changed exposure.")
                return 0

        if op == "status":
            from .cortex import __version__

            print(json.dumps({"engine": __version__, "configured": current is not None,
                              "enabled": bool(current and current.get("enabled", True)),
                              "capabilities": binding["capabilities"],
                              "engine_interpreter_exists": Path(binding.get("interpreter", "")).is_file(),
                              "index_exists": (Path(binding["state_dir"]) / "index.db").is_file()}))
            return 0
        if op == "serve" and (not current or current.get("enabled") is False):
            raise ValueError("Noema MCP binding is disabled or missing")

        if op == "setup" and "semantic" not in binding["capabilities"] and args.pull_local_model:
            raise ValueError("Model download requires explicit --capability semantic")
        if binding.get("shared_index") and (op in {"refresh", "watch", "web", "http-mcp"}
                                           or (op == "setup" and args.pull_local_model)):
            raise ValueError("Only the index owner may refresh, watch, serve HTTP or download its model")
        _engine(binding)
        _private_state(Path(binding["state_dir"]))
        if op in {"setup", "refresh", "repair"}:
            if op in {"setup", "repair"}:
                binding["interpreter"] = provision_engine(desired["command"])
            if op == "setup":
                ctx.set_config("pending_binding", binding)
                if ctx.get_config("pending_binding") != binding:
                    raise ValueError("Could not save the retry checkpoint")
            if op == "setup" and "semantic" in binding["capabilities"]:
                if args.pull_local_model:
                    ollama = shutil.which("ollama")
                    if not ollama:
                        raise ValueError("Local Ollama executable is missing; install and start Ollama before retrying")
                    subprocess.run([ollama, "pull", "nomic-embed-text"], check=True, timeout=900)
                if launch_engine(binding, "cortex.embed_probe", timeout=25):
                    raise ValueError("Local embedding probe failed; no new route activated")
            action = "verify-shared" if binding.get("shared_index") else "build"
            if launch_engine(binding, "cortex.index", action) != 0:
                raise ValueError("Index verification or reconciliation failed; no new MCP route activated")
            if op in {"setup", "repair"}:
                ctx.set_config("binding", binding)
                if ctx.get_config("binding") != binding:
                    raise ValueError("Native binding write could not be read back")
            if op != "refresh":
                if current != (load_config_readonly().get("mcp_servers") or {}).get(alias):
                    raise ValueError("MCP configuration changed during indexing; recheck ownership before retrying")
                set_config_value(config_key, json.dumps(desired), force=True)
                if load_config_readonly()["mcp_servers"][alias] != desired:
                    raise ValueError("Native MCP entry could not be read back")
                if op == "setup":
                    ctx.set_config("pending_binding", None)
                print(f"Saved Noema connection. Verify with 'hermes mcp test {alias}' and use a fresh session.")
            return 0
        if op == "watch":
            return launch_engine(binding, "cortex.watch", replace=True)
        if op == "web":
            return launch_engine(binding, "cortex.http_api", replace=True)
        return launch_engine(binding, "cortex.server", *(["--http"] if op == "http-mcp" else []), replace=True)
    except Exception as exc:
        # Engine/network exceptions can contain local paths or content. Keep
        # registration and service stderr bounded; setup already displays paths
        # only to its operator.
        if isinstance(exc, ValueError) and exc.__class__ is ValueError:
            print(f"Noema: {exc}", file=sys.stderr)
        else:
            print(f"Noema operation failed ({type(exc).__name__}). Verify local model, dependencies, paths and free disk space.", file=sys.stderr)
        return 1
