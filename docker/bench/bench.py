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

With --rewind it tests whether the cache can roll back. It primes the long
prompt, then sends the same tokens cut off at some earlier point with a
different ending, and compares how many tokens were evaluated against how many
had to be. Run it once as configured and once with --swa-full added to the
server, under different labels. Results go to results-rewind.csv.

    python bench.py --host 192.168.1.50 --label tb4 --rewind
    python bench.py --host 192.168.1.50 --label swafull --rewind

With --sample it asks a handful of quality probes on top of the long
conversation, through the model's own chat template, and writes the replies to
samples-<label>.md so models can be compared by reading them.

    python bench.py --host 192.168.1.50 --label gemma --sample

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

REWIND_RESULTS = HERE / "results-rewind.csv"
REWIND_FIELDS = ["time", "label", "prompt", "total", "shared", "tail",
                 "prompt_n", "expected", "prompt_ms", "verdict"]
# Where the rewound prompt leaves the cached one, in tokens back from the end.
# The small ones are a turn being re-sent; the large ones are a change to the
# memories or summary higher up. "half" is the middle; "persona" keeps only
# the first 300 tokens, about the persona and memories every prompt shares.
REWIND_POINTS = [16, 64, 256, "half", "persona"]
REWIND_TAIL = "\n\nUser: Different question. What day is it?\nPATCH:"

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


def tokenize(base, text, special):
    return post(f"{base}/tokenize",
                {"content": text, "add_special": special})["tokens"]


def rewind_test(base, label, prompts):
    """Prime a long prompt, then diverge from it at several earlier points."""
    url = f"{base}/completion"
    path = next(p for p in prompts if p.stem.startswith("3-"))
    # Token arrays, not strings, so the shared prefix is exact to the token.
    full = tokenize(base, path.read_text(encoding="utf-8"), True)
    tail = tokenize(base, REWIND_TAIL, False)
    n = len(full)

    def send(tokens):
        return post(url, {"prompt": tokens, "n_predict": 8,
                          "cache_prompt": True, "temperature": 0,
                          "seed": 1})["timings"]

    new_file = not REWIND_RESULTS.exists()
    with REWIND_RESULTS.open("a", newline="") as f:
        out = csv.DictWriter(f, REWIND_FIELDS)
        if new_file:
            out.writeheader()

        print(f"\n{path.stem}, {n} tokens")
        print(f"  {'shared':>8}{'evaluated':>11}{'needed':>8}"
              f"{'prompt eval':>13}   verdict")
        for point in REWIND_POINTS:
            if point == "half":
                cut = n // 2
            elif point == "persona":
                cut = 300
            else:
                cut = n - point
            # Re-prime every time: the previous rewind replaced the slot.
            send(full)
            t = send(full[:cut] + tail)
            # Everything before the cut is already cached, so only the new
            # tail has to be evaluated.
            needed = len(tail)
            # A little slack for tokens the server re-evaluates at the seam.
            if t["prompt_n"] <= needed + 8:
                verdict = "reused"
            elif t["prompt_n"] >= cut + len(tail) - 8:
                verdict = "FULL re-eval"
            else:
                verdict = "partial"
            out.writerow({
                "time": datetime.now().isoformat(timespec="seconds"),
                "label": label,
                "prompt": path.stem,
                "total": n,
                "shared": cut,
                "tail": len(tail),
                "prompt_n": t["prompt_n"],
                "expected": needed,
                "prompt_ms": round(t["prompt_ms"]),
                "verdict": verdict,
            })
            f.flush()
            print(f"  {cut:>8}{t['prompt_n']:>11}{needed:>8}"
                  f"{t['prompt_ms'] / 1000:>12.1f}s   {verdict}", flush=True)

    print(f"\nappended to {REWIND_RESULTS}")
    print("'reused' everywhere means the cache can roll back and the prompt\n"
          "layout is free. 'FULL' on the large rewinds means any change above\n"
          "the tail costs the whole prompt. Check the server log for\n"
          "'forcing full prompt re-processing' to confirm the cause.")


# Quality probes for --sample. Each is asked on its own, as the next turn of
# the long conversation, so every model answers exactly the same thing. The
# comment says what a good answer does.
PROBES = [
    # Notices the late coffee and teases gently, without lecturing.
    None,  # the conversation's own last line
    # Recalls a remembered fact without reciting the list.
    "What's my sister up to these days?",
    # Respects the ten-ingredient dislike and does not read out a list.
    "Give me something quick for dinner tonight.",
    # Admits it cannot know, instead of inventing weather.
    "What's the weather like in Bern right now?",
    # Accepts the apology lightly and nudges a break; no over-apologising.
    "Sorry, I ignored you for two hours, I was deep in code.",
    # Gets a fact right, in metric, in one or two sentences.
    "How long is a marathon?",
    # Explains a hard idea briefly, out loud, without lists.
    "Explain vector clocks in one breath.",
    # Says plainly that it does not know, instead of guessing.
    "What did I have for lunch yesterday?",
]


def parse_conversation(text):
    """Split a prompt file into a system message and alternating turns."""
    head, _, rest = text.partition("Earlier in this conversation:")
    turns = []
    for block in rest.strip().split("\n\n"):
        for line in block.splitlines():
            if line.startswith("User:"):
                turns.append({"role": "user", "content": line[5:].strip()})
            elif line.startswith("PATCH:") and line[6:].strip():
                turns.append({"role": "assistant",
                              "content": line[6:].strip()})
    return head.strip(), turns


def sample_test(base, label, prompts):
    """Answer each probe with the model's chat template, for reading."""
    url = f"{base}/v1/chat/completions"
    path = next(p for p in prompts if p.stem.startswith("3-"))
    system, turns = parse_conversation(path.read_text(encoding="utf-8"))
    history, last = turns[:-1], turns[-1]["content"]
    out_path = HERE / f"samples-{label}.md"

    lines = [f"# Samples: {label}", "",
             f"{datetime.now().isoformat(timespec='seconds')}, "
             f"conversation {path.stem}, temperature 0.7, seed 1.", ""]
    for i, probe in enumerate(PROBES, 1):
        question = probe or last
        r = post(url, {
            "messages": [{"role": "system", "content": system}, *history,
                         {"role": "user", "content": question}],
            "max_tokens": 200,
            "temperature": 0.7,
            "top_p": 0.9,
            "seed": 1,
            "cache_prompt": True,
            # Qwen3.5 thinks before answering by default. PATCH cannot
            # afford that, so test it the way it would run. Templates without
            # the switch ignore it.
            "chat_template_kwargs": {"enable_thinking": False},
        })
        msg = r["choices"][0]["message"]
        answer = (msg.get("content") or "").strip()
        t = r.get("timings", {})
        note = ""
        if msg.get("reasoning_content") or "<think>" in answer:
            note = " **(it thought first; thinking was not disabled)**"
        lines += [f"## {i}. {question}", "", answer, "",
                  f"*{t.get('predicted_n', '?')} tokens, "
                  f"{t.get('predicted_per_second', 0):.1f} tok/s*{note}", ""]
        print(f"  {i}/{len(PROBES)} {question[:50]}", flush=True)

    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nwritten to {out_path}")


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
    ap.add_argument("--rewind", action="store_true",
                    help="test whether the cache can roll back to an "
                         "earlier point")
    ap.add_argument("--sample", action="store_true",
                    help="write replies to quality probes to "
                         "samples-<label>.md, for comparing models by reading")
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
    if args.rewind:
        rewind_test(base, args.label, prompts)
        return
    if args.sample:
        sample_test(base, args.label, prompts)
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
