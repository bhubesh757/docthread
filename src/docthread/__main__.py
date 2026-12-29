"""`python -m docthread ...` is the same as the `docthread` command."""

import sys

from docthread.cli import main

if __name__ == "__main__":
    sys.exit(main())
