"""List answered questions from the audit log for a human to label (grow a gold set from real use).

python scripts/harvest_gold.py logs/audit.jsonl candidates.jsonl
Fill in `gold_sql` for the ones you can vouch for, set reviewed=true, then move them into a
dataset's questions.jsonl (add id, difficulty, tags).
"""

import sys

from querymind.evaluation.external import candidates_from_audit

if len(sys.argv) != 3:
    raise SystemExit(__doc__)
print(candidates_from_audit(sys.argv[1], sys.argv[2]), "candidates written")
