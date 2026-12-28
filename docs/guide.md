# PATCH: what is going on, and where it can go

The one document to read if you want to know what this project does, where it
stands, and what is up to you. Details live in [architecture.md](architecture.md)
(how it works) and [plan.md](plan.md) (the phases).

State of this page: 2026-12-22.

## What PATCH is

A small companion on your desk. You hold a button, say something, and it
answers out loud. It has a face, and it remembers what you told it. Nothing
leaves your home: no cloud, no account.

It is split in two:

| | Body: Raspberry Pi | Brain: your NAS |
|---|---|---|
| Does | microphone, speaker, button, face | understanding, thinking, speaking, remembering |
| Knows | nothing; it can be wiped at any time | everything, in one file: `data/memory.db` |
| Code | [pi/](../pi/) | [core/](../core/) |

## What happens when you talk to it

1. You press the button. The Pi streams your voice to the NAS.
2. You let go. **Parakeet** turns the sound into text.
3. If your sentence needs it, PATCH adds a short note: the date and time, or
   something you said weeks ago.
4. **Gemma**, the language model, starts to answer, word by word.
5. As soon as the first sentence is complete, **Piper** speaks it, while Gemma
   is still writing the second one. That is why it feels quick.
6. While you listen, PATCH prepares for your next sentence.

Pressing the button while it talks interrupts it at once.

The trick that makes this possible on a small NAS: Gemma needs about 37 ms to
read each word-piece, so a whole conversation would take a minute to read. It
keeps what it has already read, and only reads your new sentence. Most of the
design protects that.

## How it remembers

- **The current conversation** is in front of the model word for word. It
  survives restarts.
- **When that gets long**, PATCH waits until you have been quiet for 20
  seconds, then writes the older half down as a short summary and a list of
  facts ("sister: Lena"). If you start talking, it drops that work and tries
  again later.
- **Every sentence ever said** stays in the database. Ask "do you remember…"
  and it searches there.
- **A copy** of the database is made every day; the last 14 are kept.

You can look inside and correct it on the web page (below), or from the dev
client with `/memory`, `/remember I'm allergic to peanuts`, `/forget 3`.
Forgetting removes the fact. The sentence it came from stays in the database
and can still be found.

## Talking to it without a button

- **"Hey PATCH, what's the time?"** You can also say only "Hey PATCH", wait
  for the triangle, and then ask.
- **After an answer** you have 8 seconds to go on without its name. The
  triangle shows that it is listening.
- **"Hey PATCH, just listen"** for a long story. Pauses are fine. "That's it"
  ends it. The limit is ten minutes.
- **"Never mind"** or "stop" sends it back to sleep.
- **"Hey PATCH, shut down"** switches the Raspberry Pi off properly, and
  "restart" restarts it. It says goodbye, then the eye closes. Wait about ten
  seconds before you unplug it. To switch it on again, reconnect the power. The NAS
  keeps running.
- While it speaks, it does not hear you.

Everything the microphone hears goes to your NAS, and nowhere else. What does
not begin with its name is thrown away at once.

## Timers and reminders

"Set a timer for ten minutes", "remind me tomorrow at three to call my mum",
"wake me at seven", "what reminders do I have?", "cancel the timer".

Fixed rules handle these, not the language model. So the answer is instant,
and PATCH always says back the time it understood. When it is time, it plays
two soft notes and speaks up. If you don't react, it repeats itself twice, a
minute apart. If the device was off, it tells you late, and says so.

The rules know the common phrasings, not all of them. With an unusual one,
Gemma answers instead and may *promise* to remind you without having done so.
**Only an "Okay" with a time in it counts.**

## The web page

`http://<NAS-IP>:8765`, from any device at home, with your `PATCH_TOKEN`. It
shows what PATCH knows about you, its reminders, and the last turns with their
speed. You can delete and add facts, and type to PATCH; that answer comes as
text, and the device stays silent.

## Where it stands

| Part | State |
|---|---|
| Phase 0: can the NAS do it? | **Done**, measured on the NAS |
| Phase 1: choose the speech engines | **Done**: Parakeet listens, Piper speaks |
| Phase 1: the real Docker stack | **Runs** on the NAS |
| Phase 2: conversation | **Works** by voice on the NAS |
| Phase 3: memory | **Passes with the NAS as brain** |
| Timers, reminders, web page | Work |
| Phase 4: the Pi | Runs on the Pi 4: hands-free voice and the eye on the round display. Recognition is weaker with the cheap USB microphone |
| Phase 5: the face | **Works** on the round display |
| Phase 6: hands-free | **Works** with a real voice, on the NAS and the Pi |

The dev client and the acceptance test already let you talk to it today, with
no hardware, by typing.

### Known weak spots

- **Gemma is a small model.** In the test talk, "my sister's dog" was
  noted as the user's own dog every time. Expect such mix-ups; `/forget` and `/remember` fix them.
- **Names get misheard.** On a synthetic voice, Whisper made "Bern" into
  "burn", and Moonshine made "Lena" into "Lina". How it copes with your accent is unknown until you speak to it.
- **Listening takes about 0.8 s on the NAS**, up to 1.8 s in the test. The
  target was 0.4 s, and no recogniser reached it.
- **Replies start after 3-4.5 s on the NAS** (measured before the change
  below), plus the 1 to 1.6 s of silence that tells PATCH you are done. The
  first one after a start takes longer. Since 2026-12-28 PATCH uses that silence
  to understand you; on the PC that saved 0.2 to 0.6 s. The NAS is slower at this,
  so it should gain more; not yet measured there.

## Your next steps, in this order

**1. Talk to it (no hardware).** Port 8080 on the NAS is still open from
Phase 0, so this uses the real brain:

```
.venv\Scripts\python -m pip install -r core/requirements.txt -r tools/requirements.txt
$env:PATCH_LLAMA_URL = "http://<NAS-IP>:8080"; .venv\Scripts\python -m core
.venv\Scripts\python tools/devclient.py        # in a second terminal
```

**2. Let it test itself on the NAS. Done on 2026-12-22, all checks passed:**
about 1.5 s until it starts to speak. Repeat it after changing the model, the
llama image or its flags (throwaway memory, no talking):

```
.venv\Scripts\python tools/acceptance.py --llama http://<NAS-IP>:8080
```

**3. Copy everything to the NAS:** `tools\deploy.ps1 -Share \\<NAS-IP>\docker`

**4. Run the speech benchmark. Done on 2026-12-22**; the numbers are in the
[plan](plan.md#phase-1--the-inference-stack).

**5. Start the real stack. Done on 2026-12-28:** put a secret into `PATCH_TOKEN` in
[docker/compose.yml](../docker/compose.yml), stop the Phase 0 project, and
create a new project from that file. If your Container Manager cannot build
images, that is the first thing to tell me. To type to it from the PC:
`tools/devclient.py --url ws://<NAS-IP>:8765/ws --token <your secret>`.

**6. Set up the Raspberry Pi. Done on 2026-12-28.** Step by step in [pi-setup.md](pi-setup.md).

## Decisions that are yours

None of these block steps 1 to 4. The recommendation is what I would do.

| Decision | Options | Recommendation |
|---|---|---|
| **Which voice?** | **Decided 2026-12-28:** Piper `en_GB-northern_english_male-medium`. Second choice: `en_US-joe-medium` | It may sound robotic; speed matters more |
| **Which recogniser?** | Parakeet (set now), Whisper, Moonshine | Keep it, then check it on your own voice |
| **Its character** | [core/persona.md](../core/persona.md) is plain text. Now: warm, brief, honest | Live with it for a week, then change it |
| **Its face** | **Decided 2026-12-28:** one amber pixel eye, shaped like a triangle. See it with `python -m pi.face --demo` | Done |
| **How does it know you mean it?** (no button) | **Decided 2026-12-28:** you say its name | Later: a speakerphone with echo cancellation, so you can interrupt it, and a mute switch |
| **What may it keep?** | Everything forever (now), or delete old sentences after a while | Keep it, but decide on purpose: it is a diary |
| **Old memories** | V0's `data/patch.db` can be imported or left behind | Leave it, unless something in it matters to you |
| **Backups** | Now on the same NAS volume, which does not survive a disk failure | Include `patch/data/backups` in your normal NAS backup |

## What else is possible

Sorted by what you get for the effort. "Slow" means you would notice it.

### Small steps

- **The PC as brain.** You decided against it for now. For later: your RTX 2080 ran the same model at over 100 tokens per
  second here; the NAS does about 8. `PATCH_LLAMA_URL` is all that changes. The
  catch: the PC has to be on. PATCH could use it when it is and fall back to
  the NAS. That would also allow a bigger model with fewer mix-ups, which is
  the biggest quality gain available without buying anything.
- **Different characters** to switch between.

### Medium

- **Weather, calendar, news.** Possible, but each needs something from outside
  or from your accounts. That bends the "nothing leaves the house" rule, so it
  is your call.
- **Smart home** through Home Assistant, all local: "turn off the light".
- **It speaks first**: a good morning, or "how did the interview go?". Nice or
  annoying; it needs careful limits.
- **German.** Needs another recogniser and another voice, and Gemma has to be
  tested in German. Swiss German is much harder.
- **Telling people apart** by voice, so that guests do not end up in your
  memory.

### Large

- **Eyes.** On hold, as you decided. A camera is possible, but looking at one picture would take ten
  seconds or more on the NAS. With a faster brain it becomes realistic.
- **More bodies**, one per room, with one shared memory.
- **A better brain.** A used mini PC with a graphics chip or fast memory. The
  software does not care where it runs.

### Not worth it

- **More RAM for speed.** The NAS has one memory slot; 16 GB gives room, not
  speed.
- **A bigger model on the NAS.** The next size up was measured at 4.5 tokens
  per second, slower than speech.
- **Running it on the Pi again.** That was V0: 20 to 40 seconds per answer.
