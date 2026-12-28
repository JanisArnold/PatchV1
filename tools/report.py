"""Latency per day from patch-core's turn log, to notice drift.

    py tools/report.py data/turns.jsonl

On the NAS the log is /volume1/docker/patch/data/turns.jsonl.
"""
import json
import sys
from collections import defaultdict
from statistics import median


def main() -> None:
    days = defaultdict(list)
    with open(sys.argv[1], encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            days[r["ts"][:10]].append(r)

    def mid(rows, key):
        values = [r[key] for r in rows if r.get(key) is not None]
        return f"{median(values):.0f}" if values else "-"

    print(f"{'day':<11}{'turns':>6}{'first audio':>13}{'worst':>8}{'stt':>7}"
          f"{'new tokens':>12}{'tok/s':>7}{'errors':>8}")
    for day, rows in sorted(days.items()):
        audio = [r["first_audio_ms"] for r in rows if r.get("first_audio_ms")]
        errors = sum(r["outcome"] == "error" for r in rows)
        print(f"{day:<11}{len(rows):>6}{mid(rows, 'first_audio_ms'):>13}"
              f"{max(audio, default='-'):>8}{mid(rows, 'stt_ms'):>7}"
              f"{mid(rows, 'prompt_n'):>12}{mid(rows, 'tok_per_s'):>7}"
              f"{errors:>8}")
    print("\nTimes in ms, medians. Targets: first audio under 3000, new "
          "tokens under 50.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main()
