"""Stop the stale-prs action unless start-date is a real UTC date and time.

actions/stale treats an empty start-date as "no cutoff", which would put
every old pull request in scope, and accepts loose forms such as `2027`. Reads START_DATE.
"""

import datetime
import os
import re
import sys

SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def main() -> int:
    value = os.environ.get("START_DATE", "")
    try:
        if not SHAPE.fullmatch(value):
            raise ValueError
        datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        print(
            f"start-date must be a real UTC date and time like "
            f"2027-01-05T00:00:00Z, got {value!r}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
