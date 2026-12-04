"""Create the demo database: python scripts/create_demo_db.py [path]"""

import sys

from querymind.demo import create_demo_db

if __name__ == "__main__":
    out = create_demo_db(sys.argv[1] if len(sys.argv) > 1 else "data/demo.db")
    print(f"Demo database created at {out}")
