#!/usr/bin/env python3
"""Quick diagnostic: checks LiveKit rooms, agents, and dispatches."""
from __future__ import annotations
import asyncio, os, subprocess
from pathlib import Path

# Load .env
for line in (Path(__file__).parent / ".env").read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip())

from livekit import api

async def main():
    lk = api.LiveKitAPI(
        os.environ["LIVEKIT_URL"],
        os.environ["LIVEKIT_API_KEY"],
        os.environ["LIVEKIT_API_SECRET"],
    )

    print("=" * 50)
    print("RINGSHOT DIAGNOSTIC")
    print("=" * 50)

    # 1. Check local processes
    print("\n[1] Local server.py processes:")
    result = subprocess.run(
        ["bash", "-c", "ps aux | grep server.py | grep -v grep"],
        capture_output=True, text=True
    )
    if result.stdout.strip():
        for line in result.stdout.strip().split("\n"):
            parts = line.split()
            print(f"    PID={parts[1]}  CMD={' '.join(parts[10:])}")
    else:
        print("    ⚠️  NO server.py process found!")

    # 2. Check port 8081
    print("\n[2] Port 8081:")
    result = subprocess.run(
        ["bash", "-c", "lsof -i :8081 2>/dev/null"],
        capture_output=True, text=True
    )
    if result.stdout.strip():
        for line in result.stdout.strip().split("\n")[1:]:  # skip header
            parts = line.split()
            print(f"    PID={parts[1]}  PROCESS={parts[0]}")
    else:
        print("    ⚠️  Nothing listening on 8081 — server NOT running")

    # 3. List rooms
    print("\n[3] LiveKit rooms:")
    rooms = await lk.room.list_rooms(api.ListRoomsRequest())
    if rooms.rooms:
        for r in rooms.rooms:
            print(f"    Room: {r.name}  participants: {r.num_participants}  sid: {r.sid}")
    else:
        print("    (none)")

    # 4. Check dispatches in recent rooms
    print("\n[4] Agent dispatches in rooms:")
    for r in rooms.rooms:
        try:
            dispatches = await lk.agent_dispatch.list_dispatch(
                api.ListAgentDispatchRequest(room=r.name)
            )
            for d in dispatches.agent_dispatches:
                print(f"    Room={r.name}  Agent={d.agent_name}  ID={d.id}")
        except Exception as e:
            print(f"    Room={r.name}  Error: {e}")

    # 5. List SIP trunks  
    print("\n[5] SIP config:")
    trunk_id = os.environ.get("LIVEKIT_SIP_TRUNK_ID", "NOT SET")
    print(f"    Trunk ID: {trunk_id}")

    print("\n" + "=" * 50)
    await lk.aclose()

asyncio.run(main())
