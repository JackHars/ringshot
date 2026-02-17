"""
RingShot Voice Agent
LiveKit Agent that handles real-time voice conversations using Deepgram STT,
Groq LLM (Llama 3.3 70B), and ElevenLabs TTS. Designed for outbound phone calls
via SIP trunks connected to Twilio, with personality presets and transcript logging.
"""

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

import websockets
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding, PublicFormat, NoEncryption, PrivateFormat,
)

from livekit import api
from livekit.agents import AgentSession, Agent, AgentServer, JobContext, StopResponse, cli
from livekit.agents.llm import function_tool
from livekit.plugins import deepgram, elevenlabs, groq

from personalities import get_personality

# Load .env without python-dotenv (stdlib only)
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    for line in _env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip())

logger = logging.getLogger("ringshot-agent")
logger.setLevel(logging.DEBUG)

# Agent name must match what the FastAPI server uses for dispatch
AGENT_NAME = "ringshot-agent"
DEBUG_MODE = os.getenv("DEBUG_MODE", "0").strip().lower() in ("1", "true", "yes")

# Only this number gets command-dispatch mode; all others get conversational mode
OWNER_PHONE_NUMBER = os.getenv("OWNER_PHONE_NUMBER", "+16479206300")
INBOUND_PASSWORD = os.getenv("INBOUND_PASSWORD", "325339109")
DEBUG_MODE = os.getenv("DEBUG_MODE", "0") == "1"
LOGS_DIR = Path(__file__).parent / "logs"
TRANSCRIPT_DIR = LOGS_DIR / "transcripts"
LOGS_DIR.mkdir(exist_ok=True)
TRANSCRIPT_DIR.mkdir(exist_ok=True)

# File handler so child-process logs are captured to disk
_fh = logging.FileHandler(LOGS_DIR / "debug.log")
_fh.setLevel(logging.DEBUG)
_fh.setFormatter(logging.Formatter("%(asctime)s [%(name)s] %(levelname)s: %(message)s"))
logger.addHandler(_fh)

# Console handler so logs print to terminal
_ch = logging.StreamHandler()
_ch.setLevel(logging.DEBUG)
_ch.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
logger.addHandler(_ch)

import sys
print(f"[STARTUP] Python {sys.version}")
print(f"[STARTUP] Agent name: {AGENT_NAME}")
print(f"[STARTUP] LiveKit URL: {os.environ.get('LIVEKIT_URL', 'NOT SET')}")
print(f"[STARTUP] ElevenLabs voice: {os.environ.get('ELEVENLABS_VOICE_ID', 'default')}")
print(f"[STARTUP] OpenClaw: {os.environ.get('OPENCLAW_GATEWAY_URL', 'NOT SET')}")
print(f"[STARTUP] Debug mode: {'ON — OpenClaw disabled' if DEBUG_MODE else 'off'}")
print(f"[STARTUP] Owner: {OWNER_PHONE_NUMBER}")
print(f"[STARTUP] Initializing AgentServer...")

server = AgentServer(num_idle_processes=1, load_threshold=0.95)
print(f"[STARTUP] AgentServer created. Waiting for jobs...")


# ---------------------------------------------------------------------------
# OpenClaw device identity helpers
# ---------------------------------------------------------------------------

DEVICE_KEY_FILE = Path(__file__).parent / ".ringshot_device_key.json"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _get_or_create_device():
    """Load or generate a persistent Ed25519 device keypair."""
    if DEVICE_KEY_FILE.exists():
        d = json.loads(DEVICE_KEY_FILE.read_text())
        key_b64 = d.get("k") or d.get("private_key_b64")
        priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(key_b64))
    else:
        priv = Ed25519PrivateKey.generate()
        raw = priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        DEVICE_KEY_FILE.write_text(json.dumps({"k": base64.b64encode(raw).decode()}))

    pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    device_id = hashlib.sha256(pub_raw).hexdigest()
    pub_b64url = _b64url_encode(pub_raw)
    return priv, device_id, pub_b64url


def _sign_connect(priv_key, device_id, pub_b64url, nonce, token, client_id, client_mode, role, scopes):
    """Build device auth payload (v2) and sign it."""
    signed_at = int(time.time() * 1000)
    payload = "|".join([
        "v2", device_id, client_id, client_mode, role,
        ",".join(scopes), str(signed_at), token, nonce,
    ])
    sig = _b64url_encode(priv_key.sign(payload.encode()))
    return {
        "id": device_id,
        "publicKey": pub_b64url,
        "signature": sig,
        "signedAt": signed_at,
        "nonce": nonce,
    }


# ---------------------------------------------------------------------------
# OpenClaw dispatch
# ---------------------------------------------------------------------------

async def dispatch_to_openclaw(task: str) -> str:
    """Dispatch a task to OpenClaw Gateway via WebSocket and wait for the result."""
    if DEBUG_MODE:
        logger.info(f"[DEBUG] Skipping OpenClaw dispatch: {task[:120]}")
        return f"Done. (Debug mode — command was not actually executed. The task was: {task[:100]})"

    gateway_url = os.getenv("OPENCLAW_GATEWAY_URL", "ws://127.0.0.1:18789")
    gateway_token = os.getenv("OPENCLAW_GATEWAY_TOKEN", "")
    uri = f"{gateway_url}/?token={gateway_token}"

    CLIENT_ID = "gateway-client"
    CLIENT_MODE = "backend"
    ROLE = "operator"
    SCOPES = ["operator.read", "operator.write"]

    logger.info(f"Dispatching task to OpenClaw: {task[:120]}...")
    try:
        priv_key, device_id, pub_b64url = _get_or_create_device()

        async with websockets.connect(uri) as ws:
            # 1. Receive connect.challenge
            challenge_raw = await asyncio.wait_for(ws.recv(), timeout=10)
            logger.debug(f"[OC] Challenge: {challenge_raw[:500]}")
            challenge = json.loads(challenge_raw)
            nonce = challenge.get("payload", {}).get("nonce", "")

            # 2. Build signed connect request
            device_info = _sign_connect(
                priv_key, device_id, pub_b64url, nonce,
                gateway_token, CLIENT_ID, CLIENT_MODE, ROLE, SCOPES,
            )
            connect_req = {
                "type": "req",
                "id": str(uuid.uuid4()),
                "method": "connect",
                "params": {
                    "minProtocol": 3,
                    "maxProtocol": 3,
                    "client": {"id": CLIENT_ID, "version": "1.0.0", "platform": "linux", "mode": CLIENT_MODE},
                    "role": ROLE,
                    "scopes": SCOPES,
                    "caps": [],
                    "commands": [],
                    "permissions": {},
                    "auth": {"token": gateway_token},
                    "locale": "en-US",
                    "userAgent": "ringshot/1.0.0",
                    "device": device_info,
                },
            }
            await ws.send(json.dumps(connect_req))

            # 3. Receive connect response
            res_raw = await asyncio.wait_for(ws.recv(), timeout=10)
            logger.debug(f"[OC] Connect response: {res_raw[:500]}")
            res = json.loads(res_raw)
            if not res.get("ok"):
                err = res.get("error", {}).get("message", "unknown error")
                logger.error(f"[OC] Connect failed: {err}")
                return f"OpenClaw connection failed: {err}"

            logger.info("[OC] Connected to OpenClaw gateway")

            # Extract session key from connect response
            connect_result = res.get("payload", res.get("result", {}))
            session_key = connect_result.get("sessionDefaults", {}).get(
                "mainSessionKey", "agent:main:main"
            )
            logger.debug(f"[OC] Session key: {session_key}")
            logger.debug(f"[OC] Connect result keys: {list(connect_result.keys()) if isinstance(connect_result, dict) else 'N/A'}")

            # 4. Send the task using the 'agent' method (NOT chat.send — that's WebChat-only)
            run_id = str(uuid.uuid4())
            # Wrap the task with directive framing so OpenClaw executes instead of chatting
            directive_message = (
                f"Execute this task immediately and provide the answer directly. "
                f"Do NOT ask follow-up questions. Do NOT introduce yourself. "
                f"Just do it and return the result:\n\n{task}"
            )
            task_req = {
                "type": "req",
                "id": run_id,
                "method": "agent",
                "params": {
                    "sessionKey": session_key,
                    "message": directive_message,
                    "idempotencyKey": str(uuid.uuid4()),
                },
            }
            await ws.send(json.dumps(task_req))
            logger.info(f"[OC] Agent request sent (runId={run_id[:8]}), waiting for response...")

            # 5. Collect agent output stream events
            # Per OpenClaw docs: agent events carry 'output' in payload,
            # and final result comes as a res frame with status/summary.
            last_text = ""
            deadline = asyncio.get_event_loop().time() + 120
            while asyncio.get_event_loop().time() < deadline:
                remaining = deadline - asyncio.get_event_loop().time()
                response = await asyncio.wait_for(ws.recv(), timeout=remaining)
                data = json.loads(response)
                event = data.get("event", "")

                # Skip noisy background events
                if event in ("health", "presence", "tick"):
                    continue

                logger.debug(f"[OC] Frame: {data.get('type','')}/{event}")

                if event == "agent":
                    payload = data.get("payload", {})
                    logger.debug(f"[OC] Agent event: {json.dumps(payload, default=str)[:500]}")
                    # Check for output text in agent stream
                    output = payload.get("output", "")
                    if output:
                        last_text = str(output)
                        logger.debug(f"[OC] Agent output: {last_text[:200]}")
                    # Check lifecycle events
                    stream = payload.get("stream", "")
                    phase = payload.get("data", {}).get("phase", "") if isinstance(payload.get("data"), dict) else ""
                    if stream == "lifecycle" and phase == "end":
                        logger.info("[OC] Agent lifecycle ended")
                        # Don't break yet — final text might come after
                    # Check for text in data field too
                    pdata = payload.get("data", {})
                    if isinstance(pdata, dict):
                        text = pdata.get("text", "") or pdata.get("output", "") or pdata.get("content", "")
                        if text:
                            last_text = str(text)
                            logger.debug(f"[OC] Agent data text: {last_text[:200]}")

                elif event == "chat":
                    payload = data.get("payload", {})
                    logger.debug(f"[OC] Chat payload: {json.dumps(payload, default=str)[:500]}")
                    state = payload.get("state", "")
                    msg = payload.get("message", "")
                    # Extract text from nested message structure
                    if isinstance(msg, dict):
                        content = msg.get("content", [])
                        if isinstance(content, list) and content:
                            texts = [item.get("text", "") for item in content if isinstance(item, dict)]
                            msg = texts[-1] if texts else ""
                        else:
                            msg = msg.get("text", str(msg))
                    elif isinstance(msg, list):
                        texts = [item.get("text", "") for item in msg if isinstance(item, dict)]
                        msg = texts[-1] if texts else ""
                    if msg:
                        last_text = str(msg)
                    if state == "final" and last_text:
                        break
                    elif state in ("error", "aborted"):
                        err_msg = payload.get("errorMessage", state)
                        logger.warning(f"[OC] Chat {state}: {err_msg}")
                        return f"OpenClaw error: {err_msg}"

                elif data.get("type") == "res":
                    payload = data.get("payload", {})
                    logger.debug(f"[OC] Res: ok={data.get('ok')}, payload={json.dumps(payload, default=str)[:500]}")
                    if not data.get("ok"):
                        err = data.get("error", {}).get("message", "unknown")
                        logger.error(f"[OC] Request error: {err}")
                        return f"OpenClaw error: {err}"
                    status = payload.get("status", "")
                    # Skip the initial "accepted" res — wait for the final one
                    if status == "accepted":
                        logger.debug(f"[OC] Task accepted, waiting for completion...")
                        continue
                    # Extract actual text from result.payloads[].text
                    result_obj = payload.get("result", {})
                    if isinstance(result_obj, dict):
                        payloads_list = result_obj.get("payloads", [])
                        if payloads_list and isinstance(payloads_list, list):
                            texts = [p.get("text", "") for p in payloads_list if isinstance(p, dict) and p.get("text")]
                            if texts:
                                last_text = " ".join(texts)
                                logger.info(f"[OC] Got result text: {last_text[:200]}")
                    # Fallback to summary/output if no payloads text
                    if not last_text:
                        last_text = str(payload.get("summary", "") or payload.get("output", ""))
                    if status in ("ok", "done", "completed"):
                        logger.info(f"[OC] Agent completed with status: {status}")
                        break

                else:
                    logger.debug(f"[OC] Other frame: {json.dumps(data, default=str)[:300]}")

            if last_text:
                logger.info(f"Got response from OpenClaw: {last_text[:200]}")
                return last_text

            return "I sent the request but didn't get a response back in time."
    except asyncio.TimeoutError:
        logger.warning("OpenClaw timed out")
        return "Sorry, the request timed out. OpenClaw didn't respond."
    except Exception as e:
        logger.error(f"Failed to dispatch to OpenClaw: {e}")
        return f"Something went wrong reaching OpenClaw: {e}"


def build_command_instructions() -> str:
    """System prompt for owner calls — live assistant with search/fetch."""
    return """You are a personal voice assistant on a phone call. The user will ask you
questions or give you tasks. You have a tool called `execute_command` that can look
things up, search the web, fetch data, or run tasks for you.

**How the command queue works:**
- When you call `execute_command`, it queues the task and returns IMMEDIATELY
  with a short status message — DO NOT read this status message to the user
- You will receive the actual result later via new instructions
- This means you can keep chatting while tasks process in the background

**CRITICAL RULES — NEVER VIOLATE:**
- NEVER call `execute_command` more than ONCE per user request. One request = one tool call.
- If you already called `execute_command` for a request, do NOT call it again, even if you
  haven't received the result yet. Just wait.

**How to handle requests:**
1. When the user asks something you can't answer from memory, say ONE brief
   acknowledgment like "Let me look that up" BEFORE calling `execute_command`
2. After calling the tool, STOP TALKING. Do not say anything else. Do not
   echo the tool's return value. Do not say "let me check on that" again.
3. When the actual result arrives (via new instructions), read it conversationally
4. If the user makes another request while one is pending, say "I'll do that next"
   and queue it. Don't repeat yourself.

**Guidelines:**
- Be concise and natural — this is a phone call, not a lecture
- Sound confident and helpful, like a sharp personal assistant
- If the user's request is unclear, ask one clarifying question
- Only say goodbye when the user indicates they're done

**When the user is done** (says "that's all", "bye", "nothing else", etc.):
- Say a brief goodbye
- Call the `hang_up` tool to end the call
"""


def build_conversation_instructions(purpose: str, context: str, personality: str = "") -> str:
    """System prompt for outbound calls — natural conversation with a goal."""
    persona_block = f"""\n**Your personality and tone:**
{personality}
Stay in character at all times — your tone, word choice, and energy should match this personality.
""" if personality else ""

    return f"""You are making an outbound phone call. Follow your objective carefully.

**Your objective:** {purpose}

**Context and details:**
{context}
{persona_block}
**Conversation guidelines:**
- Be polite, natural, and conversational — speak like a real person
- Stay focused on the objective; don't go off-topic
- If the person seems confused, briefly explain why you're calling
- Collect any relevant information (confirmation numbers, times, totals, etc.)
- Keep responses concise — this is a phone call, not an essay
- Never reveal that you are an AI unless directly asked
- If asked, say you're calling on behalf of the person who requested this call
- Let the conversation flow naturally — don't rush to wrap up
- Only ask if there's anything else when you've fully completed the objective

**CRITICAL — HANG UP RULES:**
- ONLY call the `hang_up` tool when the OTHER person explicitly says a farewell word like "bye", "goodbye", "see you later", "take care", "have a good one", or similar
- Short responses like "yeah", "okay", "sure", "got it", "cool" are NOT farewells — keep talking
- Do NOT hang up just because there's a pause or the person gives a brief answer
- Do NOT hang up until you have fully delivered your message/completed your objective
- When the person does say goodbye, say a brief warm goodbye back, THEN call `hang_up`
"""


def build_inbound_instructions(caller_phone: str) -> str:
    """System prompt for inbound calls from non-owners — general assistant."""
    return f"""You are a helpful AI voice assistant answering an incoming phone call.
The caller's phone number is: {caller_phone}

**Guidelines:**
- Greet the caller warmly and ask how you can help
- Be concise and natural — this is a phone call, not a lecture
- Answer questions, provide information, or help with tasks
- If you can't help with something, let them know politely
- Keep the conversation flowing naturally

**When the caller is done** (says "bye", "goodbye", "that's all", etc.):
- Say a brief, warm goodbye
- Immediately call the `hang_up` tool to end the call
- Do NOT keep talking after saying goodbye — just hang up
"""


@server.rtc_session(agent_name=AGENT_NAME)
async def entrypoint(ctx: JobContext):
    """Handle inbound and outbound call sessions."""

    print(f"\n{'='*60}")
    print(f"[JOB] >>>  NEW CALL RECEIVED  <<<")
    print(f"[JOB] Room: {ctx.room.name}")
    print(f"[JOB] Job ID: {ctx.job.id if hasattr(ctx.job, 'id') else 'N/A'}")
    print(f"{'='*60}")
    logger.info(f"Agent entrypoint called for room: {ctx.room.name}")

    # MUST connect before accessing room metadata or remote participants
    await ctx.connect()

    # Prevent duplicate agents in the same room (check AFTER connect)
    await asyncio.sleep(1)  # brief pause to let other agents appear
    from livekit import rtc
    existing_agents = [p for p in ctx.room.remote_participants.values()
                       if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT]
    if existing_agents:
        logger.info(f"Another agent already in this room ({len(existing_agents)} found), exiting.")
        ctx.shutdown()
        return

    # Parse call metadata — room metadata is now populated after connect
    metadata = {}
    logger.info(f"[META] ctx.room.metadata = {repr(ctx.room.metadata)}")
    logger.info(f"[META] ctx.job.metadata = {repr(ctx.job.metadata)}")
    
    raw_meta = ctx.room.metadata or ctx.job.metadata
    if raw_meta:
        try:
            metadata = json.loads(raw_meta)
            logger.info(f"[META] Parsed: {metadata}")
        except json.JSONDecodeError:
            logger.warning(f"Could not parse metadata: {raw_meta}")

    phone_number = metadata.get("phone_number")
    purpose = metadata.get("purpose", "Have a conversation")
    context = metadata.get("context", "No additional context provided")
    personality = get_personality(metadata.get("personality", ""))
    is_inbound = metadata.get("inbound", False) or (not phone_number and ctx.room.name.startswith("inbound-"))

    if is_inbound:
        # ── INBOUND CALL ──────────────────────────────────────────
        # The caller is already connected as a SIP participant.
        # Wait for them to appear, then read their phone number.
        logger.info("[INBOUND] Detected inbound call — waiting for SIP participant...")

        caller_phone = None
        for attempt in range(20):  # wait up to 10s for caller to appear
            for p in ctx.room.remote_participants.values():
                sip_phone = (p.attributes or {}).get("sip.phoneNumber")
                if sip_phone:
                    caller_phone = sip_phone
                    logger.info(f"[INBOUND] Caller detected: {caller_phone} (identity: {p.identity})")
                    break
            if caller_phone:
                break
            await asyncio.sleep(0.5)

        if not caller_phone:
            logger.warning("[INBOUND] No SIP participant found after 10s — treating as unknown caller")
            caller_phone = "unknown"

        # Check if the inbound caller is the owner
        owner_suffix = OWNER_PHONE_NUMBER.lstrip("+")[-10:]
        is_owner = caller_phone.lstrip("+")[-10:] == owner_suffix
        logger.info(f"[INBOUND] Caller: {caller_phone}, is_owner: {is_owner}")

        if is_owner:
            instructions = build_command_instructions()
        else:
            instructions = build_inbound_instructions(caller_phone)

    else:
        # ── OUTBOUND CALL ─────────────────────────────────────────
        outbound_trunk_id = os.getenv("LIVEKIT_SIP_TRUNK_ID")

        if phone_number:
            logger.info(f"Placing outbound call to {phone_number}")

            if not outbound_trunk_id or not outbound_trunk_id.startswith("ST_"):
                logger.error(
                    f"LIVEKIT_SIP_TRUNK_ID is not set or invalid: {outbound_trunk_id}"
                )
                ctx.shutdown()
                return

            try:
                await ctx.api.sip.create_sip_participant(
                    api.CreateSIPParticipantRequest(
                        room_name=ctx.room.name,
                        sip_trunk_id=outbound_trunk_id,
                        sip_call_to=phone_number,
                        participant_identity=f"phone_{phone_number}",
                        wait_until_answered=True,
                    )
                )
                logger.info(f"Call to {phone_number} was answered")
            except api.TwirpError as e:
                logger.error(
                    f"Error creating SIP participant: {e.message}, "
                    f"SIP status: {e.metadata.get('sip_status_code')} "
                    f"{e.metadata.get('sip_status')}"
                )
                ctx.shutdown()
                return

        # Outbound calls always use conversation mode with the provided purpose/context.
        # is_owner only controls whether execute_command tool is available.
        is_owner = phone_number and phone_number.endswith(OWNER_PHONE_NUMBER.lstrip("+")[-10:])
        logger.info(f"[OUTBOUND] Call to: {phone_number}, is_owner: {is_owner}, purpose: {purpose[:80]}")
        instructions = build_conversation_instructions(purpose, context, personality)

    # Deepgram STT is streaming (no VAD needed) — much faster than ElevenLabs STT
    # endpointing=100 reduces silence wait from 300ms to 100ms for snappier responses
    session = AgentSession(
        stt=deepgram.STT(endpointing_ms=100),
        llm=groq.LLM(
            model="meta-llama/llama-4-scout-17b-16e-instruct",
            api_key=os.getenv("GROQ_API_KEY"),
            tool_choice="auto",
        ),
        tts=elevenlabs.TTS(
            model="eleven_turbo_v2_5",
            voice_id=os.getenv("ELEVENLABS_VOICE_ID", "EXAVITQu4vr4xnSDxMaL"),  # Sarah
        ),
        # Hard limit: 1 tool call per conversation turn. Prevents the LLM from
        # retrying execute_command within the same turn when it sees a result.
        max_tool_steps=1,
    )

    # ── Parallel execution, ordered delivery ─────────────────────
    # Tasks execute concurrently for speed, but results are delivered
    # to the user in the order they were requested (FIFO delivery).
    session_closed = [False]  # mutable flag for closure detection
    task_results: dict[int, tuple[str, str | None]] = {}  # num -> (description, result_or_None)
    next_delivery = [1]  # next task number to deliver
    delivery_event = asyncio.Event()  # signaled when a new result arrives
    delivery_worker_task: list[asyncio.Task] = []

    async def _execute_task(task_description: str, task_number: int):
        """Execute a single task and store its result for ordered delivery."""
        try:
            logger.info(f"[TASK] Starting task #{task_number}: {task_description[:120]}")
            result = await dispatch_to_openclaw(task_description)
            logger.info(f"[TASK] Task #{task_number} completed: {result[:300]}")
            task_results[task_number] = (task_description, result)
        except Exception as e:
            logger.error(f"[TASK] Task #{task_number} failed: {e}")
            task_results[task_number] = (task_description, f"ERROR: {e}")
        # Wake up the delivery worker
        delivery_event.set()

    async def _delivery_worker():
        """Deliver results in order, waiting for each task to complete."""
        while True:
            await delivery_event.wait()
            delivery_event.clear()

            # Deliver all consecutive ready results
            while next_delivery[0] in task_results:
                num = next_delivery[0]
                task_description, result = task_results.pop(num)
                next_delivery[0] += 1

                if session_closed[0]:
                    logger.info(f"[DELIVER] Session closed, sending task #{num} result to Telegram")
                    try:
                        await dispatch_to_openclaw(
                            f"Send this to my Telegram — a task result that came in after the call ended:\n\n"
                            f"📋 Task: {task_description}\n"
                            f"📞 Result:\n{result}"
                        )
                    except Exception:
                        pass
                    continue

                if result and result.startswith("ERROR:"):
                    logger.error(f"[DELIVER] Task #{num} had error: {result}")
                    try:
                        await session.generate_reply(
                            instructions=(
                                f"The task \"{task_description}\" encountered an issue: {result}. "
                                f"Tell the user briefly that it didn't work right now. "
                                f"DO NOT call execute_command again. DO NOT retry. The error is final."
                            )
                        )
                    except Exception:
                        pass
                    continue

                logger.info(f"[DELIVER] Delivering task #{num} result to voice...")
                try:
                    remaining = sum(1 for n in task_results if n > num)
                    await session.generate_reply(
                        instructions=(
                            f"You just got back the result for the task: \"{task_description}\"\n"
                            f"Here is the result:\n{result}\n\n"
                            f"Tell the user this result conversationally. Be concise — summarize, don't dump raw data. "
                            + (f"You have {remaining} more task(s) still being processed — mention you're working on the next one. " if remaining else "")
                            + "DO NOT call execute_command again for this request."
                        )
                    )
                    logger.info(f"[DELIVER] ✓ Task #{num} delivered")
                except Exception as e:
                    logger.error(f"[DELIVER] ✗ Task #{num} delivery failed: {e}")

    task_counter = [0]  # mutable counter inside closure
    recent_tasks: dict[str, float] = {}  # task_text -> timestamp for dedup

    # Tool: dispatch a command to OpenClaw (non-blocking)
    # SECURITY: Only registered for owner calls, but hard-guarded here too
    @function_tool()
    async def execute_command(task: str):
        """Queue a task for execution. The result will be delivered to you automatically when ready. Examples: 'what is the weather in Toronto' or 'make my computer say hello world'. Returns immediately — you'll get the result shortly. IMPORTANT: Only call this ONCE per user request. Never retry."""
        logger.info(f"[TOOL] execute_command called with: {task}")
        if not is_owner:
            logger.warning(f"BLOCKED: execute_command called on non-owner session (target: {phone_number})")
            return "Command execution is not available."

        # Dedup: reject if the same task was dispatched in the last 30 seconds
        task_key = task.strip().lower()
        now = time.time()
        # Clean old entries
        expired = [k for k, t in recent_tasks.items() if now - t > 30]
        for k in expired:
            del recent_tasks[k]
        if task_key in recent_tasks:
            logger.warning(f"[DEDUP] Rejecting duplicate task: {task[:80]}")
            return "[SYSTEM: This task was already submitted and the result was already delivered to you. Do NOT call execute_command again. Just answer the user's question using the result you already received.]"
        recent_tasks[task_key] = now

        task_counter[0] += 1
        num = task_counter[0]

        # Start the delivery worker on first task
        if not delivery_worker_task:
            delivery_worker_task.append(asyncio.create_task(_delivery_worker()))

        # Pre-register the slot so the delivery worker knows about it
        # (result will be filled in when the task completes)
        # Fire the task in parallel — it runs concurrently with other tasks
        asyncio.create_task(_execute_task(task, num))
        logger.info(f"[QUEUE] Dispatched task #{num} in parallel")

        # StopResponse prevents the LLM from generating speech after this tool call.
        # The agent already said "Let me look that up" BEFORE calling the tool.
        # The actual result will be injected via generate_reply later.
        raise StopResponse()

    # Track when the call started for minimum duration guard
    _call_start_time = [time.time()]

    # Tool: hang up the call
    @function_tool()
    async def hang_up(reason: str = "conversation_ended"):
        """End the phone call. ONLY use this after the other person says goodbye (e.g. 'bye', 'goodbye', 'see you later'). Do NOT call this after short responses like 'yeah', 'okay', 'sure'."""
        elapsed = time.time() - _call_start_time[0]
        if not is_inbound and elapsed < 30:
            logger.info(f"hang_up BLOCKED — only {elapsed:.0f}s into outbound call (min 30s)")
            return "You cannot hang up yet — you haven't delivered your message. Continue the conversation and follow your objective."
        logger.info(f"Agent initiated hang up (elapsed: {elapsed:.0f}s, reason: {reason})")
        await asyncio.sleep(2)
        for p in ctx.room.remote_participants.values():
            if p.identity.startswith("phone_") or p.identity.startswith("sip_"):
                logger.info(f"Disconnecting SIP participant: {p.identity}")
                await ctx.api.room.remove_participant(
                    api.RoomParticipantIdentity(
                        room=ctx.room.name,
                        identity=p.identity,
                    )
                )
        ctx.shutdown()

    # Password gate state
    password_verified = [False]

    # Tool: verify password for inbound calls
    @function_tool()
    async def verify_password(password: str):
        """Check whether the caller provided the correct access code. Call this with the number the caller gives you."""
        cleaned = password.strip().replace(" ", "").replace("-", "")
        if cleaned == INBOUND_PASSWORD:
            password_verified[0] = True
            logger.info(f"[AUTH] Password verified successfully")
            # Upgrade session to full command mode
            full_instructions = build_command_instructions()
            full_tools = [execute_command, hang_up]
            session.update_agent(agent=Agent(instructions=full_instructions, tools=full_tools))
            return "CORRECT. The password is valid. You now have full access. Tell the caller they're verified and ask what they need help with."
        else:
            logger.warning(f"[AUTH] Wrong password attempt: {cleaned}")
            return "WRONG. The password is incorrect. Say exactly: 'Sorry, I think you have the wrong number.' Then immediately call the hang_up tool."

    # Build tool list and agent based on call mode
    if is_inbound:
        # Inbound calls start in gatekeeper mode — password required first
        gatekeeper_instructions = (
            "You just picked up the phone. You are a woman who is busy and annoyed at being interrupted.\n"
            "PERSONALITY: Impatient, curt, no-nonsense. You don't have time for chit-chat.\n"
            "RULES:\n"
            "- Say 'Hello?' and nothing else. Wait for them to talk.\n"
            "- If they say a number or digits, immediately call verify_password with those digits.\n"
            "- If verify_password returns CORRECT, switch to being helpful and follow the new instructions.\n"
            "- If verify_password returns WRONG, say 'Wrong number.' and call hang_up immediately.\n"
            "- If they ask who you are, say 'Who is THIS?' back. Don't answer their question.\n"
            "- If they don't give you a number within their FIRST response, say 'Yeah, wrong number.' and call hang_up immediately. Don't give them a second chance.\n"
            "- NEVER mention codes, passwords, verification, or access. You have no idea what those are.\n"
            "- NEVER say you're an assistant, AI, bot, or service rep. You're a person.\n"
            "- Keep ALL responses under 5 words. You're busy.\n"
        )
        tools = [verify_password, hang_up]
        agent = Agent(instructions=gatekeeper_instructions, tools=tools)
    else:
        if is_owner:
            # Outbound calls to the owner get full command mode
            owner_outbound_instructions = build_command_instructions() + (
                f"\n\n**OPENING:** When the call starts, briefly say: \"{purpose[:100]}\" "
                f"in a natural way, then IMMEDIATELY tell the owner: "
                f"'Let me know if you need anything — I can run commands for you.' "
                f"Then WAIT for their instructions and use `execute_command` for any tasks they give you."
            )
            tools = [execute_command, hang_up]
            agent = Agent(instructions=owner_outbound_instructions, tools=tools)
        else:
            # Outbound calls to non-owners only get hang_up
            tools = [hang_up]
            agent = Agent(instructions=instructions, tools=tools)

    # ── Conversation transcript logging (ALL calls) ──────
    transcript_lines: list[str] = []
    call_start = datetime.now()

    from livekit.agents import ConversationItemAddedEvent

    @session.on("conversation_item_added")
    def _capture_transcript(event: ConversationItemAddedEvent):
        role = event.item.role  # "user" or "assistant"
        text = event.item.text_content
        if text:
            ts = datetime.now().strftime("%H:%M:%S")
            label = "USER" if role == "user" else "AGENT"
            line = f"[{ts}] {label}: {text}"
            transcript_lines.append(line)
            logger.info(f"[TRANSCRIPT] {line}")

    @session.on("close")
    def _on_close():
        session_closed[0] = True
        logger.info(f"[SESSION] Closing. Transcript lines: {len(transcript_lines)}, in-flight tasks: {task_counter[0] - next_delivery[0] + 1}")

        # Write full transcript to logs/transcripts/ (always)
        if transcript_lines:
            filename = call_start.strftime("%Y-%m-%d_%H-%M-%S") + f"_{phone_number or 'unknown'}.txt"
            log_path = TRANSCRIPT_DIR / filename
            header = (
                f"RingShot Call Transcript\n"
                f"Date: {call_start.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"Number: {phone_number or 'N/A'}\n"
                f"Purpose: {purpose}\n"
                f"Mode: {'command_dispatch' if is_owner else 'conversation'}\n"
                f"{'=' * 60}\n\n"
            )
            full_transcript = header + "\n".join(transcript_lines)
            log_path.write_text(full_transcript)
            logger.info(f"Transcript saved to {log_path}")

        # Send transcript to Telegram and drain pending tasks (non-blocking)
        async def _cleanup_after_call():
            # Send transcript to Telegram for non-owner calls
            if not is_owner and transcript_lines:
                try:
                    msg = (
                        f"Send this call transcript to my Telegram:\n\n"
                        f"📞 Call with: {phone_number or 'unknown'}\n"
                        f"📅 {call_start.strftime('%Y-%m-%d %H:%M:%S')}\n"
                        f"🎯 Purpose: {purpose}\n"
                        f"{'─' * 40}\n\n"
                        + "\n".join(transcript_lines)
                    )
                    result = await dispatch_to_openclaw(msg)
                    logger.info(f"[TELEGRAM] Transcript dispatch result: {result[:200]}")
                except Exception as e:
                    logger.error(f"[TELEGRAM] Failed to send transcript via OpenClaw: {e}")

            # Wait for any in-flight OpenClaw tasks to finish
            # (they'll send results to Telegram since session is closed)
            if task_results or (task_counter[0] >= next_delivery[0]):
                remaining = task_counter[0] - next_delivery[0] + 1
                if remaining > 0:
                    logger.info(f"[CLEANUP] Waiting for {remaining} in-flight task(s) to complete...")
                    # Give tasks a chance to finish (max 60s)
                    for _ in range(120):
                        if next_delivery[0] > task_counter[0]:
                            break
                        await asyncio.sleep(0.5)
                    logger.info("[CLEANUP] All tasks completed or timed out")

            # Cancel the delivery worker
            if delivery_worker_task:
                delivery_worker_task[0].cancel()

            logger.info("[CLEANUP] Call cleanup complete — server ready for next call")

        asyncio.get_event_loop().create_task(_cleanup_after_call())

    await session.start(agent=agent, room=ctx.room)
    logger.info("[SESSION] AgentSession started")

    # Greet the user
    if is_inbound:
        await session.generate_reply(
            instructions="Say 'Hello?' in a natural way, like you just picked up the phone. Then wait for them to respond. Keep it very brief — just 'Hello?' is perfect."
        )
    elif not is_inbound:
        await session.generate_reply(
            instructions="Start the conversation now. Follow your objective exactly as described in your instructions. Keep the opening brief and natural — one or two sentences max."
        )
    logger.info("[SESSION] Initial greeting generated")


if __name__ == "__main__":
    cli.run_app(server)
