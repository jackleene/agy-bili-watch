"""Allow `python -m bili_watch ...` invocation."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
