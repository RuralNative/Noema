"""Verify the configured embedding provider before indexing any vault text."""
from . import embed

if __name__ == "__main__":
    embed.embed_query("Noema local setup verification")
