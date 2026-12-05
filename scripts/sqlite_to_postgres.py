"""Copy a SQLite database into PostgreSQL (lower-cased names, types, keys, data).

uv run python scripts/sqlite_to_postgres.py datasets/chinook/chinook.db postgresql://admin:pw@localhost/qm
"""

import sys

from querymind.pgtools import migrate_sqlite_to_postgres

if len(sys.argv) != 3:
    raise SystemExit(__doc__)
for table, n in migrate_sqlite_to_postgres(sys.argv[1], sys.argv[2]).items():
    print(f"{table:<16} {n:>6} rows")
