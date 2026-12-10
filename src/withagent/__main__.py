"""Allow invoking via `python3 -m withagent`."""

from withagent.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
