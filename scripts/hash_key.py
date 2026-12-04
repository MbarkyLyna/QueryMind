"""Print the SHA-256 hash of an API key for config/access.yaml.

python scripts/hash_key.py            # generates a fresh random key
python scripts/hash_key.py my-key     # hashes the key you give
"""

import hashlib
import secrets
import sys

key = sys.argv[1] if len(sys.argv) > 1 else secrets.token_urlsafe(32)
if len(sys.argv) <= 1:
    print(f"key (give it to the user, store nowhere else): {key}")
print(f"api_key_sha256: {hashlib.sha256(key.encode()).hexdigest()}")
