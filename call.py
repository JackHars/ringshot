#!/usr/bin/env python3
"""
Quick script to dispatch an outbound call via LiveKit Agent API.
Usage: python3.13 call.py [+phonenumber] [purpose]
"""

import asyncio
import json
import os
import sys
from pathlib import Path

# Load .env
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    for line in _env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip())

from livekit import api


async def main():
    if len(sys.argv) < 3:
        print("Usage: python call.py <+phonenumber> <purpose> [context] [personality]")
        sys.exit(1)

    phone = sys.argv[1]
    purpose = sys.argv[2]
    context = sys.argv[3] if len(sys.argv) > 3 else purpose
    personality = sys.argv[4] if len(sys.argv) > 4 else ""

    lk = api.LiveKitAPI(
        url=os.environ["LIVEKIT_URL"],
        api_key=os.environ["LIVEKIT_API_KEY"],
        api_secret=os.environ["LIVEKIT_API_SECRET"],
    )

    print(f"[call] LiveKit URL: {os.environ['LIVEKIT_URL']}")

    # Build metadata first — we'll set it on both the room and the dispatch
    metadata = json.dumps({
        "phone_number": phone,
        "purpose": purpose,
        "context": context,
        "personality": personality,
    })

    # Create a unique room for this call — with metadata on the room itself
    import time
    room_name = f"ringshot-{int(time.time())}"
    print(f"[call] Creating room: {room_name}")

    try:
        room = await lk.room.create_room(api.CreateRoomRequest(
            name=room_name,
            metadata=metadata,
            empty_timeout=30,  # auto-delete 30s after everyone leaves
        ))
        print(f"[call] ✓ Room created: {room.name} (sid: {room.sid})")
    except Exception as e:
        print(f"[call] ✗ FAILED to create room: {e}")
        await lk.aclose()
        return

    # Dispatch the agent into the room
    print(f"[call] Dispatching agent:")
    print(f"       Agent: ringshot-agent")
    print(f"       Phone: {phone}")
    print(f"       Purpose: {purpose}")

    try:
        dispatch = await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                room=room_name,
                agent_name="ringshot-agent",
                metadata=metadata,
            )
        )
        print(f"[call] ✓ Dispatch response: {dispatch}")
    except Exception as e:
        print(f"[call] ✗ FAILED to dispatch: {e}")
        await lk.aclose()
        return

    print(f"[call] ✓ Agent dispatched — {phone} should ring shortly")
    await lk.aclose()


if __name__ == "__main__":
    asyncio.run(main())
