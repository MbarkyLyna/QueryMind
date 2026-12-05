"""Create least-privilege PostgreSQL roles from an access.yaml (re-run after editing it).

    uv run python scripts/pg_setup_roles.py <admin DSN> config/access.yaml [login_role] [login_password]

Creates qm_<role> (NOLOGIN, SELECT on exactly the allowed tables/columns) for every role in the
file, and a NOINHERIT login role (default qm_app) that may only switch into them. Point
DB_URL at the login role, e.g. postgresql://qm_app:<password>@localhost/qm
"""

import sys

from querymind.pgtools import setup_roles

if len(sys.argv) < 3:
    raise SystemExit(__doc__)
login = sys.argv[3] if len(sys.argv) > 3 else "qm_app"
password = sys.argv[4] if len(sys.argv) > 4 else None
print("roles:", ", ".join(setup_roles(sys.argv[1], sys.argv[2], login, password)))
