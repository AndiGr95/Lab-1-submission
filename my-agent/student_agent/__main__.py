"""Allow `python3 -m student_agent` to run the CLI."""

import sys

from .cli import main

sys.exit(main())
