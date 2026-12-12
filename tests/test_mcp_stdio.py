"""End-to-end: a real MCP client talks to `python -m cortex.server` over stdio
against a synthetic vault, with embeddings served by the fake Ollama."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import unittest
from pathlib import Path

import support  # noqa: F401
from support import VaultTestCase

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from cortex.markdown import version_of

REPO = Path(__file__).resolve().parent.parent

NEW_TOOLS = {"get_note_range", "get_outline", "index_status", "check_links"}
UPSTREAM_TOOLS = {
    "semantic_search", "related_notes", "search_text", "search_property", "backlinks",
    "outgoing_links", "get_note", "get_section", "get_metadata", "list_notes", "list_folders",
    "vault_stats", "write_note", "append_note", "patch_note", "set_property", "delete_note",
    "move_note", "create_from_template", "daily_note", "search_filtered", "hybrid_search",
    "lookup_paper", "deadlines", "suggest_links", "graph_overview", "graph_path", "graph_hubs",
    "graph_communities", "graph_bridges", "graph_export", "reindex", "run_command",
}


class McpStdioTests(VaultTestCase):
    def test_enumerate_and_call_tools(self):
        self.note("garden.md", "# Garden\n\n## Tomatoes\n\nwater tomatoes daily\n\n"
                               "## Links\n\n[[Missing Note]] [[garden#Tomatoes]]\n")
        env = dict(os.environ)
        env.update({
            "CORTEX_VAULT": str(self.vault),
            "CORTEX_DB": str(self.tmp / "state" / "index.db"),
            "CORTEX_LOCK_DIR": str(self.tmp / "locks"),
            "CORTEX_EMBED_DIM": "16",
            "OLLAMA_HOST": self.ollama.url,
        })
        params = StdioServerParameters(command=sys.executable, args=["-m", "cortex.server"],
                                       env=env, cwd=str(REPO))
        out = {}

        async def run():
            async with stdio_client(params) as (r, w):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    out["tools"] = {t.name for t in (await s.list_tools()).tools}

                    async def call(name, **args):
                        res = await s.call_tool(name, args)
                        return res.content[0].text

                    out["reindex"] = json.loads(await call("reindex"))
                    out["semantic"] = await call("semantic_search", query="tomatoes water", k=2)
                    out["outline"] = json.loads(await call("get_outline", path="garden.md"))
                    out["range"] = json.loads(await call("get_note_range", path="garden.md",
                                                         start_line=3, end_line=5))
                    out["grep"] = json.loads(await call("search_text", query="daily"))
                    out["stale"] = json.loads(await call("append_note", path="garden.md",
                                                         content="x",
                                                         expected_version=version_of(b"old")))
                    out["links"] = json.loads(await call("check_links"))
                    out["status"] = json.loads(await call("index_status"))
                    out["note"] = await call("get_note", path="garden.md")

        asyncio.run(asyncio.wait_for(run(), 60))
        self.assertTrue(UPSTREAM_TOOLS <= out["tools"], UPSTREAM_TOOLS - out["tools"])
        self.assertTrue(NEW_TOOLS <= out["tools"])
        self.assertEqual(out["reindex"]["run"]["indexed"], 1)
        self.assertIn("garden.md", out["semantic"])
        self.assertEqual([h["title"] for h in out["outline"]["headings"]],
                         ["Garden", "Tomatoes", "Links"])
        self.assertEqual(out["range"]["content"], "## Tomatoes\n\nwater tomatoes daily\n")
        self.assertEqual(out["grep"][0]["heading"], "Garden > Tomatoes")
        self.assertEqual(out["stale"]["error"], "version_conflict")
        self.assertNotIn("x", out["note"].splitlines()[-1])
        self.assertEqual([(i["kind"], i["target"]) for i in out["links"]["issues"]],
                         [("missing_target", "Missing Note")])
        self.assertEqual(out["status"]["states"], {"fresh": 1})


if __name__ == "__main__":
    unittest.main()
