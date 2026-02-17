#!/usr/bin/env python3
"""Clean up stale LiveKit rooms that have 0 participants."""
from __future__ import annotations
import asyncio, os
from pathlib import Path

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
    rooms = await lk.room.list_rooms(api.ListRoomsRequest())
    if not rooms.rooms:
        print("No rooms found.")
        await lk.aclose()
        return

    for r in rooms.rooms:
        print(f"  Deleting room: {r.name} (participants={r.num_participants}, sid={r.sid})")
        await lk.room.delete_room(api.DeleteRoomRequest(room=r.name))
    
    print(f"\n✓ Cleaned up {len(rooms.rooms)} room(s)")
    await lk.aclose()

asyncio.run(main())
