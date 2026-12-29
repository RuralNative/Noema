"""Fixed, read-only subprocess boundary for an explicitly authorized Hermes turn."""
import json
import sys

from . import config
from .recall import Client


def main():
    data = json.loads(sys.stdin.read(16000))
    client = Client(data["caller"], config.VAULT_PATH)
    answer = client.dispatch(data["request"], lambda _request, context: context,
                             budget=1600, limit=4, timeout_ms=250)
    print(json.dumps(answer, ensure_ascii=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
