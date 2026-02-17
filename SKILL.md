---
name: ringshot
description: >
  Bi-modal Voice Assistant Bridge. Enables the agent to receive voice commands
  via phone (Owner Mode) or dispatch contextual AI calls to third parties
  (Guest Mode) with multi-format document ingestion. Also sends SMS messages.
  Powered by LiveKit, Deepgram, Groq, ElevenLabs, and Twilio.
metadata:
  openclaw:
    requires:
      bins:
        - python3.13
        - pip
        - lsof
        - kill
      env:
        - LIVEKIT_URL
        - LIVEKIT_API_KEY
        - LIVEKIT_API_SECRET
        - LIVEKIT_SIP_TRUNK_ID
        - DEEPGRAM_API_KEY
        - GROQ_API_KEY
        - ELEVENLABS_API_KEY
        - OPENCLAW_GATEWAY_URL
        - OPENCLAW_GATEWAY_TOKEN
        - TWILIO_ACCOUNT_SID
        - TWILIO_AUTH_TOKEN
        - TWILIO_PHONE_NUMBER
        - OWNER_PHONE_NUMBER
---

# RingShot – Voice Command & Telephony Skill

## 🛡️ Critical Rules

> [!CAUTION]
> 1. **ALWAYS use `python3.13`** — not `python3` or `python`. System Python will crash.
> 2. **ALWAYS `cd` into the ringshot skill directory first** before running any command.
> 3. **NEVER modify the `.env` file.** It contains sensitive manual configurations.
> 4. **ONE INSTANCE ONLY.** Always run `python3.13 main.py status` before starting. If already running, do NOT start again.
> 5. **If the port is stuck**, run `lsof -i :8081` to find the PID, then `kill -9 <PID>`, then `rm -f .ringshot.pid`.

---

## 📂 File Manifest

| File | What It Does |
| :--- | :--- |
| `main.py` | **Daemon Manager.** Start/stop/restart/status for the background voice agent. |
| `dispatch.py` | **Outbound Call Tool.** Place a phone call and deliver a message via AI voice. |
| `sms.py` | **SMS Tool.** Send a text message to a phone number via Twilio. |
| `call.py` | **Raw Call Tool.** Low-level LiveKit dispatch (no behavioral scaffolding). Use `dispatch.py` instead. |
| `server.py` | **Core Agent.** The LiveKit worker process. Do NOT run directly — use `main.py`. |
| `logs/` | Debug logs (`debug.log`, `ringshot.log`) and call transcripts (`transcripts/`). |

---

## 🕹️ How To Use Each Tool

### Tool 1: Daemon Management (`main.py`)

**When to use:** User says "start the phone system", "boot voice mode", "restart ringshot", "is it running?", etc.

**Commands — run these from the ringshot directory:**

```bash
# Check if the agent is running
python3.13 main.py status

# Start the background agent (check status FIRST — do NOT start if already running)
python3.13 main.py start

# Stop the agent
python3.13 main.py stop

# Restart (e.g. after code changes)
python3.13 main.py restart
```

**After starting**, always verify by running:
```bash
tail -n 20 logs/ringshot.log
```
Look for `"AgentServer created. Waiting for jobs..."` — that means it's working.

---

### Tool 2: Place an Outbound Call (`dispatch.py`)

**When to use:** User says "call [someone]", "phone [number] and tell them [X]", "make a call to [number]".

**The daemon (`main.py`) MUST be running first.** Check with `python3.13 main.py status`. If not running, start it first.

**Commands — run these from the ringshot directory:**

```bash
# Basic call — just a phone number and message
python3.13 dispatch.py "+16479206300" -m "Hey, the deploy finished. Everything is green."

# Call with a name — the AI will verify their identity first ("Is this Alex?")
python3.13 dispatch.py "+16479206300" --name Alex -m "We finished the refactoring."

# Call with file context — the AI can answer follow-up questions from the files
python3.13 dispatch.py "+16479206300" --name Alex \
  -m "Here's your weekly status update" \
  -c report.pdf meeting_notes.docx stats.csv

# Call with a specific personality (friendly, professional, or assertive)
python3.13 dispatch.py "+16479206300" --name Jordan \
  -m "Big update on the project" \
  -p professional
```

**How to construct the command:**
1. First argument is always the phone number in `+1XXXXXXXXXX` format
2. `-m` is the message to deliver (REQUIRED) — write it conversationally, the AI will paraphrase it
3. `--name` is the recipient's name (optional) — if provided, the AI will ask "Is this [Name]?" first
4. `-c` is context files or inline text (optional) — the AI uses these to answer follow-up questions but does NOT read them out loud
5. `-p` is personality (optional, default: friendly) — options: `friendly`, `professional`, `assertive`

**The call happens asynchronously.** After the command runs, the phone will ring within a few seconds. Transcripts are saved to `logs/transcripts/`.

---

### Tool 3: Send an SMS (`sms.py`)

**When to use:** User says "text [someone]", "send an SMS to [number]", "message [number] and say [X]".

**The daemon does NOT need to be running for SMS.**

**Commands — run these from the ringshot directory:**

```bash
# Send a text message
python3.13 sms.py "+16479206300" -m "Hey, the deploy finished. Everything is green."

# Send with a name greeting — prepends "Hey Alex, " to the message
python3.13 sms.py "+16479206300" --name Alex -m "We finished the refactoring."
```

**How to construct the command:**
1. First argument is always the phone number in `+1XXXXXXXXXX` format
2. `-m` is the message body (REQUIRED)
3. `--name` is the recipient's name (optional) — adds "Hey [Name], " to the start of the message

**After sending**, the tool prints the delivery status:
- `✓ SENT` — the message was delivered successfully
- `✗ UNDELIVERED` or `✗ FAILED` — there was an error (error code will be printed)

**Important:** SMS only works reliably to Canadian numbers (+1 with area codes like 416, 647, 905, 289, etc). US numbers require A2P 10DLC registration which is not configured.

---

### Tool 4: Debugging Connection Issues

**When to use:** User says "I can't get through", "the line is busy", "calls aren't working", or `main.py start` fails.

**Steps — run these from the ringshot directory:**

```bash
# Step 1: Find any stuck process on port 8081
lsof -i :8081

# Step 2: Kill it (replace <PID> with the actual PID from step 1)
kill -9 <PID>

# Step 3: Remove stale lockfile
rm -f .ringshot.pid

# Step 4: Restart
python3.13 main.py start

# Step 5: Verify
python3.13 main.py status
tail -n 20 logs/ringshot.log
```

---

## 🔧 Outbound Call Behavioral Rules

These are auto-generated by `dispatch.py` — you do NOT need to configure these manually:

- **Identity Verification:** If `--name` is provided, the AI asks "Is this [Name]?" and waits for confirmation.
- **Confusion Handling:** Responses like "What?", "Huh?", "Who is this?" are treated as confusion (re-explain), NOT rejection.
- **Explicit Rejection Only:** Only "no", "nope", "wrong number" trigger the wrong-person flow.
- **Natural Delivery:** The AI paraphrases the message conversationally — never reads robotically.
- **Context Isolation:** Background context is labeled "do NOT read out loud" — only used for follow-up questions.
- **30-Second Guard:** The AI cannot hang up within the first 30 seconds, preventing premature call termination.