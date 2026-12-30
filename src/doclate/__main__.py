"""Allow invoking doclate via `python -m doclate`."""

from doclate.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
