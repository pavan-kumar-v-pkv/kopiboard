"""Secret guard eval: precision/recall on labelled clipboard snippets.

Recall matters most (a missed secret gets synced and indexed); precision matters for
usability (false positives mean normal clips silently don't sync).

  python evals/secret_eval.py [--show-errors]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kopiboard.secret_guard import scan  # noqa: E402

DATA = Path(__file__).parent / "data" / "secrets.jsonl"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show-errors", action="store_true")
    args = ap.parse_args()
    rows = [json.loads(l) for l in DATA.read_text(encoding="utf-8").splitlines() if l.strip()]
    tp = fp = fn = tn = 0
    by_cat: dict[str, list[int]] = {}
    for r in rows:
        pred = bool(scan(r["text"]))
        cat = r.get("category", "other")
        by_cat.setdefault(cat, [0, 0])
        by_cat[cat][1] += 1
        if pred == r["secret"]:
            by_cat[cat][0] += 1
        if pred and r["secret"]:
            tp += 1
        elif pred and not r["secret"]:
            fp += 1
            if args.show_errors:
                print(f"  false positive: {r['text'][:80]!r}")
        elif not pred and r["secret"]:
            fn += 1
            if args.show_errors:
                print(f"  MISSED SECRET:  {r['text'][:80]!r}")
        else:
            tn += 1
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0
    print(f"samples: {len(rows)}  (secrets: {tp + fn}, safe: {tn + fp})")
    print(f"precision {precision:.2f}   recall {recall:.2f}   F1 {f1:.2f}   (TP {tp} FP {fp} FN {fn} TN {tn})\n")
    print("accuracy by category:")
    for cat, (ok, n) in sorted(by_cat.items()):
        print(f"  {cat:<18} {ok}/{n}")


if __name__ == "__main__":
    main()
