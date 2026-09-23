"""Phase 0 llama-server benchmark: prompt eval and generation speed.

Runs every prompt in prompts/ several times against a running llama-server,
prints the median speeds, and appends every run to results.csv so different
configs can be compared side by side.

    python bench.py --host 192.168.1.50 --label baseline
    python bench.py --host 192.168.1.50 --label tb4

With --cache it instead tests the thing PATCH's design depends on: that a
follow-up turn only pays for the new tokens. It primes the medium and long
prompts, then holds a short conversation on top of each, appending every reply
and a new user line, and records how many prompt tokens each turn actually had
to evaluate. Results go to results-cache.csv.

    python bench.py --host 192.168.1.50 --label tb4 --cache

Stdlib only. Run it from any machine on the LAN; the NAS needs no changes.
"""

import argparse
import csv
import json
import statistics
import time
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).parent
PROMPTS = HERE / "prompts"
RESULTS = HERE / "results.csv"
FIELDS = ["time", "label", "prompt", "run", "prompt_n", "prompt_tps",
          "predicted_n", "predicted_tps"]
CACHE_RESULTS = HERE / "results-cache.csv"
CACHE_FIELDS = ["time", "label", "prompt", "turn", "prompt_n", "prompt_ms",
                "predicted_n", "predicted_tps"]

# Short, generic follow-ups that fit the end of either conversation.
FOLLOW_UPS = [
    "Okay, that makes sense.",
    "Wait, say that again but shorter.",
    "Ha, fair enough. What should I do next?",
    "Can you remind me to take a break in an hour?",
    "Alright, thanks PATCH.",
]
# Tokens in a typical first spoken sentence, for the time-to-first-audio
# estimate. Matches the anatomy of a turn in docs/architecture.md.
FIRST_SENTENCE_TOKENS = 15


def post(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.load(resp)


def complete(url, prompt, n_predict):
    return post(url, {
        "prompt": prompt,
        "n_predict": n_predict,
        # Without this, every run after the first is served from the prompt
        # cache and skips prompt eval, which is the thing being measured.
        "cache_prompt": False,
        # A fixed reply length, so generation runs are comparable.
        "ignore_eos": True,
        "temperature": 0,
        "seed": 1,
    })["timings"]


def reply(url, prompt):
    """One conversational turn with the prompt cache on, as PATCH will run."""
    return post(url, {
        "prompt": prompt,
        "n_predict": 64,
        "cache_prompt": True,
        "stop": ["\nUser:"],
        "temperature": 0,
        "seed": 1,
    })


def cache_test(url, label, prompts):
    new_file = not CACHE_RESULTS.exists()
    with CACHE_RESULTS.open("a", newline="") as f:
        out = csv.DictWriter(f, CACHE_FIELDS)
        if new_file:
            out.writeheader()

        for path in prompts:
            if path.stem.startswith("1-"):
                continue  # too short to say anything about the cache
            convo = path.read_text(encoding="utf-8")
            print(f"\n{path.stem}")
            print(f"  {'turn':<6}{'evaluated':>10}{'prompt eval':>13}"
                  f"{'est. first audio':>18}")
            for turn in range(len(FOLLOW_UPS) + 1):
                if turn:
                    convo += f"\n\nUser: {FOLLOW_UPS[turn - 1]}\nPATCH:"
                r = reply(url, convo)
                convo += r["content"].rstrip()
                t = r["timings"]
                out.writerow({
                    "time": datetime.now().isoformat(timespec="seconds"),
                    "label": label,
                    "prompt": path.stem,
                    "turn": turn,
                    "prompt_n": t["prompt_n"],
                    "prompt_ms": round(t["prompt_ms"]),
                    "predicted_n": t["predicted_n"],
                    "predicted_tps": round(t["predicted_per_second"], 2),
                })
                f.flush()
                first_audio = (t["prompt_ms"] / 1000
                               + FIRST_SENTENCE_TOKENS / t["predicted_per_second"])
                name = "prime" if turn == 0 else str(turn)
                print(f"  {name:<6}{t['prompt_n']:>10}"
                      f"{t['prompt_ms'] / 1000:>12.1f}s{first_audio:>17.1f}s",
                      flush=True)

    print(f"\nappended to {CACHE_RESULTS}")
    print("A follow-up should evaluate roughly the new user line plus the "
          "template around it:\n~10-40 tokens. Hundreds means the prefix broke.")


def wait_healthy(base, limit=300):
    """Poll /health until the server answers, after a crash or restart."""
    deadline = time.time() + limit
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{base}/health", timeout=5) as resp:
                if resp.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(5)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True, help="NAS address")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--label", required=True,
                    help="name for this config, e.g. baseline or tb4")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--n-predict", type=int, default=128)
    ap.add_argument("--cache", action="store_true",
                    help="run the prompt-cache test instead of the speed test")
    args = ap.parse_args()

    base = f"http://{args.host}:{args.port}"
    url = f"{base}/completion"
    prompts = sorted(PROMPTS.glob("*.txt"))

    # The first request after a (re)start can include lazy page-ins of the
    # model file. Throw one away so it does not skew run 1.
    print("warm-up...", flush=True)
    complete(url, prompts[0].read_text(encoding="utf-8"), 16)

    if args.cache:
        cache_test(url, args.label, prompts)
        return

    new_file = not RESULTS.exists()
    with RESULTS.open("a", newline="") as f:
        out = csv.DictWriter(f, FIELDS)
        if new_file:
            out.writeheader()

        print(f"\n{'prompt':<12}{'tokens':>8}{'prompt tok/s':>16}"
              f"{'gen tok/s':>13}   (median of {args.runs}, min-max)")
        for path in prompts:
            text = path.read_text(encoding="utf-8")
            rows = []
            for run in range(1, args.runs + 1):
                try:
                    t = complete(url, text, args.n_predict)
                except OSError as e:
                    # Report it loudly rather than hide it: a dropped
                    # connection usually means the server crashed or was
                    # restarted, which is a finding in itself.
                    print(f"  {path.stem} run {run} FAILED: {e}", flush=True)
                    print("  waiting for the server to come back...", flush=True)
                    if not wait_healthy(base):
                        raise SystemExit("server did not come back; giving up")
                    continue
                row = {
                    "time": datetime.now().isoformat(timespec="seconds"),
                    "label": args.label,
                    "prompt": path.stem,
                    "run": run,
                    "prompt_n": t["prompt_n"],
                    "prompt_tps": round(t["prompt_per_second"], 2),
                    "predicted_n": t["predicted_n"],
                    "predicted_tps": round(t["predicted_per_second"], 2),
                }
                out.writerow(row)
                f.flush()
                rows.append(row)
                time.sleep(1)

            if not rows:
                print(f"{path.stem:<12}  every run failed")
                continue
            p = [r["prompt_tps"] for r in rows]
            g = [r["predicted_tps"] for r in rows]
            print(f"{path.stem:<12}{rows[0]['prompt_n']:>8}"
                  f"{statistics.median(p):>9.1f} ({min(p):.0f}-{max(p):.0f})"
                  f"{statistics.median(g):>7.1f} ({min(g):.1f}-{max(g):.1f})")

    print(f"\nappended to {RESULTS}")


if __name__ == "__main__":
    main()
