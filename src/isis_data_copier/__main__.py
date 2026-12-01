"""Allow execution via ``python3 -m isis_data_copier``."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
