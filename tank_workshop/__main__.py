"""Allow launching the app with `python -m tank_workshop` (== tank_workshop.app.main)."""
import sys

from .app import main

if __name__ == "__main__":
    sys.exit(main())
