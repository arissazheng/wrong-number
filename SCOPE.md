# Wrong Number — Software Scope

> A rotary telephone that connects you to a stranger you never knew you needed to hear from.

This doc covers the **code**. Hardware (Pis inside the phone and TV, wiring, printer mounting) is a separate track. Section 2 is the agreement between the two tracks, so both sides can build in parallel against it.

---

## 1. System at a glance

```
┌──────────── PHONE (Pi) ────────────┐        ┌───────────── BRAIN (laptop) ─────────────┐
│ hook switch  → GPIO                │  WS    │ FastAPI server                           │
│ rotary dial  → GPIO (pulse count)  │◄──────►│  • session state machine                 │
│ handset mic  → USB audio in        │  HTTP  │  • STT (transcribe)                      │
│ handset spk  ← USB audio out       │        │  • Claude: analyze / match / connect     │
│ phone-agent.py                     │        │  • SQLite + /data/audio/*.wav            │
└────────────────────────────────────┘        │  • operator page (/admin)                │
                                              └───────┬───────────────────┬──────────────┘
┌──────────── TV (Pi) ───────────────┐          WS    │                   │ USB / network
│ Chromium kiosk → /tv               │◄───────────────┘                   ▼
│ composite out → CRT                │                           Receipt printer (ESC/POS)
│ audio out → TV speaker             │
└────────────────────────────────────┘
```

**Key decision: one "brain" process, thin hardware clients.** The Pis only handle I/O: they report events and play or record what they're told to. All logic, AI calls, and storage live in one Python server on a laptop at the venue. Benefits:
- You develop and test the whole experience on a laptop with a **browser simulator** (Section 6) before the hardware exists.
- A Pi crash only takes down I/O. Restart the Pi and it reconnects.
- One place for API keys and one place for logs.

Run the brain on a laptop at the venue, not in the cloud. Venue Wi-Fi is unreliable, and only the API calls need the internet.

---

## 2. Hardware ↔ software contract (agree on this first)

### Phone Pi → Brain (events, over WebSocket `/ws/phone`)
| Event | Payload | Notes |
|---|---|---|
| `offhook` | — | Handset lifted |
| `onhook` | — | Handset replaced. Ends any session |
| `digit` | `{ "d": 0-9 }` | Rotary pulses counted on the Pi (10 pulses = 0). Send one event per finished digit. The brain assembles the full number |
| `pulse` | — | (optional) each individual pulse, for click feedback/TV animation |
| `recording_done` | `{ "id", "duration_s" }` | After the Pi uploads the WAV to `POST /audio/{id}` |

### Brain → Phone Pi (commands)
| Command | Payload |
|---|---|
| `play` | `{ "url", "id" }`: Pi streams/plays the file into the handset, then sends `play_done {id}` |
| `stop_audio` | — |
| `record_start` | `{ "id", "max_s": 75, "silence_stop_s": 4 }` |
| `record_stop` | — |
| `ring` | `{ "pattern" }` (optional: drive the bell/a speaker if the phone can ring) |

### TV Pi → Brain (events, over WebSocket `/ws/tv-knob`)
| Event | Payload | Notes |
|---|---|---|
| `knob` | `{ "position": 2-13 }` | Sent on every detent change, and once on connect so the brain knows the starting position. The brain maps positions → channels/static |

A small `tv-agent.py` on the TV Pi reads the knob GPIO and sends these events. The TV *page* doesn't touch hardware.

### Brain → TV (WebSocket `/ws/tv`)
The TV is just a web page. The brain pushes the **scene** it should show: `idle`, `listening`, `thinking`, `playback {story, channel, fragments}`, `connection {text}`, `constellation`.

### Hardware questions for your friend
- [ ] **Hook switch + dial:** which GPIO pins? Is the dial wired as pulse contacts (standard) with the off-normal contact also available?
- [ ] **Audio:** USB sound card in the phone (recommended: cheap, works on any Pi) vs. I2S HAT? The handset mic is likely a carbon or dynamic element and may need a preamp. **Test recording quality early**, because STT accuracy depends on it.
- [ ] **TV:** which Pi model? Pi 4/5 have **composite video out** (Pi 4 via the 3.5 mm TRRS jack; Pi 5 via solder pads), which is what an old CRT wants. Resolution is ~720×480, so the UI must be designed for that.
- [ ] **TV channel knob → TV Pi GPIO.** Old TV tuners are usually a mechanical rotary switch with detents. Options, easiest first: (a) keep the original knob and shaft, but couple it to a **new 12-position rotary switch** or a **rotary encoder with detents** behind the panel; (b) reuse the original tuner's contacts if they're clean and accessible. A rotary switch gives an absolute position, which is simpler and survives reboots. An encoder only gives relative steps, so the brain would need to track position.
- [ ] **TV audio:** composite audio from the Pi to the TV's input, or a separate speaker?
- [x] **Printer:** NETUM NT-1809DD, 58 mm, ESC/POS, USB. Plug it into the **brain laptop** so printing has no Pi dependency. Still to check on the unit: its power supply (it uses its own adapter, not USB power) and whether it shows up as a USB printer or a USB-serial device (`lsusb` / `ls /dev/tty*`).
- [x] **Stranger's voice plays through the handset.** The TV shows the visuals and fragments only. The TV speaker is used just for ambient static and sound, if at all.

**No phone number or phone line is needed.** The rotary phone is never connected to the telephone network. The handset mic and earpiece connect straight to the Pi's sound card, and the hook switch and dial connect to GPIO pins. The "call" is simulated entirely in software, including dial tone, ringing, and the "wrong number" greeting, which are just audio files the Pi plays.

---

## 3. The visitor flow (state machine)

```
IDLE ──offhook──► DIAL_TONE ──digits──► DIALING ──number complete──► RINGING (2–4 rings)
                                                                        │
                              PROMPT ◄── GREETING ("You've reached the wrong number…") ◄──┘
                                │
                                ▼
                            RECORDING
  ▲                                                                         │
  │                                               (optional) FOLLOW_UP ◄────┤
  │                                                                         ▼
  │                                                                  CONSENT ("dial 1 to share,
  │                                                                   2 to keep private")
  │                                                                         │
  │                                                                         ▼
  │                                                     THINKING (STT + Claude, TV shows static)
  │                                                                         │
  │                                                                         ▼
  │                                                     PLAYBACK (stranger's voice + fragments)
  │                                                                         │
  │                                                                         ▼
  └──────────── onhook (at any point → reset) ◄──── CONNECTION (text on TV + printed receipt)
```

**The visitor places a real-feeling call.** They lift the handset, hear a dial tone, dial a full number on the rotary dial, hear it ring, and someone (the voice) "picks up." No real phone line is involved. The Pi counts the dial pulses and the brain plays every sound.

**There is one number to dial.** A small card or sign by the phone shows a single number (e.g. `555-0142`). That's the whole instruction.

- **Any number connects**, because every call reaches the wrong number. Misdialing never fails.
- **A number is complete** after 7 digits, or after ~4 s with no new digit (≥3 digits dialed). This rule lives in the brain, not on the Pi.
- The **dial tone stops on the first digit**, like a real phone. Each pulse can click faintly in the earpiece for feedback.
- The **ringing is the anticipation moment**: 2–4 rings, then a click and the greeting.
- **Dialing takes time.** A 7-digit number on a rotary dial takes ~10–15 s, which is part of the ritual. Keep the number to 7 digits, not 10.

**MVP: the rotary dial picks the channel (built; the default).** Each channel is a phone line. After consent, the voice on the phone says three lines are open: "Dial one for a stranger. Dial two for someone like you. Dial three for someone on the other side." There's no TV screen for this choice. The TV keeps showing the searching static while Claude matches. Dialing 1, 2 or 3 during playback switches lines instantly. Any other digit, or the line already playing, is ignored. If nothing is dialed within 12 s, it defaults to line 2.

**Later: the TV's physical channel knob picks the channel** (also built, switched on with `CHANNEL_SELECT=knob` once the knob is wired). The phone is for speaking. The TV is for choosing who to hear. The knob has ~12 detent positions, so map three of them to the channels (e.g. 2, 4, 6, styled like old broadcast channels). Every other position shows **static**, so tuning between stations feels like searching the dial.

- **Before the call (idle):** turning the knob shows each channel's idle card (name, tagline, ambient visuals), so visitors learn what the knob does just by playing with it.
- **When the recording ends**, the brain computes the matches for **all three channels in parallel** (Ch. 1 is just a random pick, so only two Claude match calls). Playback starts on whichever channel the knob is on.
- **During playback, turning the knob switches the voice in the handset** to that channel's stranger, instantly, because the match is already computed. Landing on static fades the voice into line noise. This is the "flipping channels" moment: one story you told, three different strangers answering it.
- The **receipt** prints the connection for the channel the visitor *ended* on (or for every channel they listened to, if it's short enough).
- If the knob hasn't been wired up yet, or breaks on site, the brain falls back to a default channel (Ch. 2) and the experience still works.
- **Stretch:** each receipt prints a callback number. Dialing it later replays that connection. This turns the receipt into a phone number for a stranger.

Sound assets to produce (`brain/sounds/`): dial tone, ringback tone, pickup click, line-busy/off-hook howler (for a handset left off too long), hang-up click, line static bed.

Rules:
- **Hanging up at any moment resets everything.** A recording that never reached CONSENT gets deleted. This is the "easy way out," and people will use it.
- Hard timeouts on every state, so a handset left off the hook goes back to IDLE.
- Channel 1 (random story) needs no AI, so it is the **fallback** when STT, Claude, or the internet fails. The installation must never hang on "thinking."

**Decided:** the stranger's voice plays through the **handset**. The TV shows the visuals and typewriter fragments, synced to the audio. This means the brain sends the phone Pi the matched WAV to play and drives the TV's reveal timing at the same moment. The visitor must keep the handset up through PLAYBACK, so the CONNECTION card and receipt print happen right after playback ends, before the visitor hangs up.

---

## 4. Where Claude does the work

Three calls, all returning structured JSON. Use **`claude-sonnet-5-5`** on the live path for speed. Everything else in the pipeline is plumbing.

### 4a. `analyze_story(transcript) → StoryCard`, run once per story
```json
{
  "summary": "one sentence, no identifying details",
  "themes": ["belonging", "leaving home"],
  "emotion": "wistful",
  "tension": "freedom vs. rootedness",
  "desire": "to be understood without explaining",
  "fragments": ["somewhere I didn't need to explain myself"],
  "safety": { "ok": true, "flags": [], "contains_pii": false }
}
```
`fragments` are **verbatim** short quotes, used later on the TV and the receipt. `safety` feeds moderation (Section 5).

### 4b. `match(new_card, channel, archive_cards) → Match`
- At installation scale (hundreds of stories), **skip embeddings and vector DBs.** Put every approved StoryCard (~80 tokens each) into one prompt and ask Claude to choose. 500 stories is about 40k tokens, which fits easily. Use **prompt caching** on the archive block so repeat calls are fast and cheap.
- Channel 2: "a story that resonates (shared experience)". Channel 3: "a story that contrasts on the surface but shares an underlying emotion, dilemma or desire."
- Return the `story_id`, a private `rationale` (kept for logs and the constellation, not shown to visitors), and which fragments of each story to pair on screen.
- Exclude stories recorded in the last ~10 minutes, so friends who visit together don't just hear each other.

### 4c. `connect(card_a, card_b, channel) → ConnectionText`
The art output, shown on the TV and printed:
```
CONNECTION NO. 028
One left to find themselves. One stayed and wonders what they missed.
Two different decisions. The same unanswered question.
```
Constraints for the prompt: only themes both speakers actually said, no invented details, no advice, no therapy-speak, at most ~40 words. **Spend real time tuning this prompt.** It is the part judges will remember.

### 4d. (Stretch) one follow-up question
Mid-call, after the first recording, Claude writes one short follow-up ("What do you miss most?"), which is then converted to speech and played. This adds STT → Claude → TTS latency (~3–6 s) inside the call, which is risky. Build it last, behind a flag.

---

## 5. Consent, safety, moderation

A minimum to build. This is also part of the artistic statement, so it's worth showing judges.
- **Spoken consent step** after recording: "Dial 1 to let a stranger hear this someday. Dial 2 to keep it just between us." (Private stories can still be matched *against*, but are never played.) Hanging up deletes the recording.
- **No names collected.** If the analyze step sets `contains_pii`, the story is held.
- **Two-gate publishing:** a new story is playable only after (a) Claude's safety check passes **and** (b) an operator approves it on `/admin`, a simple page with a play button, transcript, and approve/reject. During the show, someone checks the queue every hour or so. Until approval, visitors only hear the **seeded archive**.
- **Deletion:** each receipt prints a short code (e.g. `WN-4F7K`). Telling staff the code, or dialing it in after a menu option, deletes that story.
- **Seed archive:** record 20–40 real, consented stories from friends before the event. This is what makes Channels 2 and 3 work on day one. **Start collecting these now**, because it's the item most likely to slip.

---

## 6. Codebase layout

```
wrong-number/
├── brain/                   # Python 3.12, FastAPI
│   ├── server.py            # HTTP + WebSocket endpoints
│   ├── session.py           # state machine (Section 3)
│   ├── claude.py            # analyze / match / connect (+ prompts/)
│   ├── prompts/             # .md prompt templates, easy to iterate on
│   ├── stt.py               # transcription provider wrapper
│   ├── tts.py               # pre-render voice prompts (+ live, for follow-up)
│   ├── store.py             # SQLite: stories, matches, connections
│   ├── printer.py           # python-escpos receipt layout
│   └── admin/               # moderation page
├── tv/                      # static web app, 720×480, served by brain at /tv
│   ├── index.html
│   └── scenes/              # idle-static, thinking, playback, connection, constellation
├── tv-agent/                # runs on TV Pi: channel knob GPIO → WS events
├── phone-agent/             # runs on phone Pi
│   ├── agent.py             # GPIO hook + dial → WS events; record/play commands
│   └── wrong-number-phone.service   # systemd unit, autostart + restart
├── sim/                     # browser phone simulator: keypad, hook button, mic via WebRTC
├── seed/                    # seed archive audio + ingest script
└── data/                    # (gitignored) audio/*.wav, wrong-number.db
```

**The simulator (`sim/`) is the most important dev tool.** It's a web page that acts as a fake phone (lift/hang up button, a 0–9 dial, laptop mic) and talks the same WebSocket protocol as `phone-agent`. You can build and demo the whole experience before your friend's hardware is ready, and you have a fallback if the phone breaks on site.

### Data model (SQLite)
- `stories(id, created_at, audio_path, duration_s, transcript, card_json, consent ENUM(public, private), status ENUM(pending, approved, rejected, deleted), delete_code, is_seed)`
- `connections(id, number, story_a, story_b, channel, rationale, text, created_at)`. `number` drives "CONNECTION NO. 028."

The `connections` table is also the **constellation graph** (stories = nodes, connections = edges) for the idle-screen zoom-out. That gives you the stretch visual nearly for free.

### Provider choices (swap-able behind thin wrappers)
| Need | Suggestion | Why |
|---|---|---|
| STT | Hosted (Deepgram / OpenAI Whisper API / Cartesia STT) | Fast and accurate on low-quality phone audio. Local whisper.cpp on the laptop as an offline fallback |
| TTS | Cartesia | Mentioned in the brief. **Pre-render** all fixed prompts to WAV at build time, so the call flow has zero TTS latency |
| LLM | Claude Sonnet 5.5 | Structured JSON, prompt caching on archive |
| Storage | SQLite + local WAVs | Zero ops. If Snowflake is a **sponsor requirement**, add a one-way sync job that pushes `stories`/`connections` (no audio), and don't put it in the live path |
| Printer | `python-escpos` | NETUM NT-1809DD speaks ESC/POS. Use `printer.Usb(vendor_id, product_id)` (IDs from `lsusb`/System Information) or `printer.Serial` if it enumerates as serial. On macOS, raw USB may need `libusb`. Fallback: add it as a CUPS raw queue and send bytes |

---

## 7. Receipt design (ESC/POS)

```
        W R O N G   N U M B E R
        ───────────────────────
        CONNECTION NO. 028
        26 NOV 2026  ·  CH 3 THE OTHER SIDE

        "I was afraid of becoming the
         same person forever."
                    — caller 001

        "Sometimes I wonder who I
         could've become."
                    — caller 028

        One left to find themselves.
        One stayed and wonders what
        they missed.

        ───────────────────────
        delete code: WN-4F7K
```
**NT-1809DD specifics:** 58 mm paper with a 384-dot print width, which fits **32 characters per line** in the default font (the mock above is formatted for that). It has a **tear bar, not an auto-cutter**, so the receipt should end with ~4 blank feed lines so it can be torn cleanly. Bitmap images are supported, so a small dithered constellation graphic or a QR code is possible as a nice-to-have, up to 384 px wide. Buy extra 58 mm thermal rolls, since an exhibit will go through several a day.

---

## 8. TV (CRT) design notes
- Build for **720×480 at 4:3**, with ~10% overscan margins. CRTs crop the edges.
- Use large, high-contrast type, around 28 px or more. Thin lines and small text shimmer on composite video.
- Use CSS/canvas noise for static and scanlines. Use real noise audio between scenes.
- Typewriter-reveal the fragments **in time with the audio** so the connection reveals itself gradually, as the concept describes. Word-level timestamps from STT make this easy.

---

## 9. Build order

Rough plan, with the simulator-first approach letting hardware and software run in parallel.

| # | Milestone | Done when |
|---|---|---|
| 1 | **Skeleton**: brain server, SQLite, simulator page (clickable rotary dial + a TV channel knob slider), TV page showing scene names | Lift → dial tone → dial 555-0142 → ringing → greeting, and turning the sim knob changes the TV channel |
| 2 | **Record → transcribe → store** | Talking in the sim produces a WAV + transcript in the DB |
| 3 | **Channel 1 end-to-end**: random seeded story plays, fragments shown | A full loop works with no AI |
| 4 | **Claude analyze + match + connect** for Channels 2 & 3, with fallback to Ch. 1 on error/timeout | The headline feature works in the sim |
| 5 | **Prompt tuning pass** against the seed archive: run all pairs, read outputs, iterate | You'd be proud to show a judge 10 random connections |
| 6 | **Consent + admin moderation + delete codes** | A new story can't play until approved |
| 7 | **TV visuals**: static, reveal, connection card at 720×480 on the real CRT | Readable on the actual TV |
| 8 | **Receipt printing** | Prints on the real printer |
| 9 | **phone-agent on the real Pi** (swap sim → hardware) | Real phone runs the full loop |
| 10 | **Hardening**: autostart, reconnect, timeouts, offline fallback, 2-hour soak test | Survives 50 calls in a row unattended |
| S | Stretch: live follow-up question; constellation idle view; Snowflake sync | — |

Milestones 1–5 are the essential path and don't need any hardware. 6–8 are essential for the exhibit. 9 happens when your friend's Pis are ready. 10 should not be skipped.

### Risks to watch
1. **Handset audio quality** → bad transcripts → bad matches. Test a real handset recording through STT in the first days.
2. **Venue internet.** Have a phone hotspot as backup, and make Channel 1 work fully offline.
3. **Latency after hang-up.** Target under 10 s from end of recording to playback. TV static and a ringing tone make the wait part of the experience.
4. **Empty archive.** Collect the seed stories early.
5. **Pi SD card corruption** from power cuts at the venue. Use read-only root or at least have spare SD images.
