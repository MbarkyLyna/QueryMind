"""Generate an API key and the access.yaml entry for it (the key itself is shown once).

python scripts/new_key.py alice --label 2027-01 --expires 2027-06-30
python scripts/new_key.py alice --revoke-note   # reminder of how to retire the old one
"""

import argparse
import hashlib
import secrets

p = argparse.ArgumentParser()
p.add_argument("user")
p.add_argument("--label", default="")
p.add_argument("--not-before")
p.add_argument("--expires")
a = p.parse_args()
key = secrets.token_urlsafe(32)
print(f"key for {a.user} (give it to them, store it nowhere else): {key}\n")
print(
    f"# add under users.{a.user}.keys in config/access.yaml (the file reloads without a restart):"
)
entry = f'  - {{sha256: "{hashlib.sha256(key.encode()).hexdigest()}"'
for name, val in (("label", a.label), ("not_before", a.not_before), ("expires", a.expires)):
    if val:
        entry += f', {name}: "{val}"'
print(entry + "}")
print(
    "# to retire an old key: add `revoked: true` to its entry, or set `expires:` for a grace period."
)
