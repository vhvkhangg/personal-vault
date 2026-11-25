"""PreCompact: tell the compaction summary what must survive.

Stdout of a PreCompact hook is added to the compaction instructions. The real fix for
lost state is updating docs/PROGRESS.md at every step boundary; this is the safety net.
"""

from __future__ import annotations

import sys

INSTRUCTIONS = """\
When summarising, keep: the current phase, slice and step; files changed but not yet
committed; pending questions to the owner and the owner's latest decisions; failing
checks. If docs/PROGRESS.md is behind the real state, say so explicitly in the summary
so the next turn updates it first.
"""


def main() -> int:
    sys.stdin.read()  # payload not needed; drain it so the pipe closes cleanly
    sys.stdout.write(INSTRUCTIONS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
