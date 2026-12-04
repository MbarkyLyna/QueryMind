"""Print gold vs predicted SQL for chosen questions from an evaluation result file.

python scripts/show_failures.py q36 q37 q46
python scripts/show_failures.py --file "*1.5b_v1_r2.json" q16
python scripts/show_failures.py --all-failures          # every miss in that file
"""

import argparse
import json
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("ids", nargs="*")
p.add_argument("--file", default="*7b_v2_r2.json", help="glob inside eval_results/")
p.add_argument("--all-failures", action="store_true")
args = p.parse_args()

files = sorted(Path("eval_results").glob(args.file))
if not files:
    raise SystemExit(f"No file matches eval_results/{args.file}")
path = files[-1]
print(f"# {path.name}\n")
for r in json.loads(path.read_text(encoding="utf-8"))["records"]:
    if r["id"] in args.ids or (args.all_failures and not r["correct"]):
        print(f"{r['id']} [{r['outcome']}] {r['question']}")
        print(f"  GOLD: {r['gold_sql']}")
        print(f"  PRED: {r['pred_sql']}")
        if r["error"]:
            print(f"  ERR : {r['error']}")
        print()
