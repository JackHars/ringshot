#!/usr/bin/env python3.13
"""Quick diagnostic: test OpenClaw chat.send vs exec methods."""
import asyncio, json, os, uuid, sys
from pathlib import Path
from dotenv import load_dotenv
import websockets

load_dotenv(Path(__file__).parent / ".env")

# Reuse device key logic from server.py
sys.path.insert(0, str(Path(__file__).parent))
from server import _get_or_create_device, _sign_connect

GATEWAY_URL = os.getenv("OPENCLAW_GATEWAY_URL", "ws://127.0.0.1:18789")
GATEWAY_TOKEN = os.getenv("OPENCLAW_GATEWAY_TOKEN", "")
CLIENT_ID = "gateway-client"
CLIENT_MODE = "backend"
ROLE = "operator"
SCOPES = ["operator.read", "operator.write"]

async def test():
    uri = f"{GATEWAY_URL}/?token={GATEWAY_TOKEN}"
    priv_key, device_id, pub_b64url = _get_or_create_device()

    async with websockets.connect(uri) as ws:
        # 1. Challenge
        challenge = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        nonce = challenge["payload"]["nonce"]

        # 2. Connect
        device_info = _sign_connect(priv_key, device_id, pub_b64url, nonce,
                                     GATEWAY_TOKEN, CLIENT_ID, CLIENT_MODE, ROLE, SCOPES)
        connect_req = {
            "type": "req", "id": str(uuid.uuid4()), "method": "connect",
            "params": {
                "minProtocol": 3, "maxProtocol": 3,
                "client": {"id": CLIENT_ID, "version": "1.0.0", "platform": "linux", "mode": CLIENT_MODE},
                "role": ROLE, "scopes": SCOPES, "caps": [], "commands": [],
                "permissions": {}, "auth": {"token": GATEWAY_TOKEN},
                "locale": "en-US", "userAgent": "ringshot-diag/1.0.0",
                "device": device_info,
            },
        }
        await ws.send(json.dumps(connect_req))
        res = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))

        if not res.get("ok"):
            print(f"❌ Connect failed: {res}")
            return

        # Dump full connect response (methods, snapshot, etc.)
        payload = res.get("payload", {})
        methods = payload.get("features", {}).get("methods", [])
        print(f"✅ Connected. Available methods ({len(methods)}):")
        for m in methods:
            print(f"  - {m}")

        snapshot = payload.get("snapshot", {})
        print(f"\n📸 Snapshot keys: {list(snapshot.keys()) if isinstance(snapshot, dict) else type(snapshot)}")
        if isinstance(snapshot, dict):
            for k, v in snapshot.items():
                print(f"  {k}: {json.dumps(v, default=str)[:300]}")

        # Extract session key
        session_key = payload.get("sessionDefaults", {}).get("mainSessionKey", "agent:main:main")
        print(f"\n🔑 Session key: {session_key}")

        # --- Test 1: chat.send ---
        print(f"\n{'='*60}")
        print("TEST 1: chat.send")
        print(f"{'='*60}")
        chat_req = {
            "type": "req", "id": str(uuid.uuid4()), "method": "chat.send",
            "params": {"sessionKey": session_key, "message": "What is 2+2?", "idempotencyKey": str(uuid.uuid4())},
        }
        await ws.send(json.dumps(chat_req))
        deadline = asyncio.get_event_loop().time() + 30
        while asyncio.get_event_loop().time() < deadline:
            remaining = deadline - asyncio.get_event_loop().time()
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            data = json.loads(raw)
            event = data.get("event", "")
            if event in ("health", "presence", "tick"):
                continue
            print(f"  [{data.get('type','')}/{event}] {json.dumps(data, default=str)[:500]}")
            # Stop on chat final with content, or after agent ends + chat final
            if event == "chat":
                state = data.get("payload", {}).get("state", "")
                msg = data.get("payload", {}).get("message", "")
                if state == "final" and msg:
                    print(f"  ✅ Got response: {msg}")
                    break
                elif state == "final":
                    print(f"  ⚠️  Empty final. Waiting 5 more seconds...")
                    try:
                        for _ in range(10):
                            extra = await asyncio.wait_for(ws.recv(), timeout=0.5)
                            edata = json.loads(extra)
                            eevent = edata.get("event", "")
                            if eevent in ("health", "presence", "tick"):
                                continue
                            print(f"  [{edata.get('type','')}/{eevent}] {json.dumps(edata, default=str)[:500]}")
                    except asyncio.TimeoutError:
                        pass
                    print("  ❌ No further response after empty final.")
                    break

    # --- Test 2: exec method (separate connection) ---
    if "exec" in methods:
        print(f"\n{'='*60}")
        print("TEST 2: exec method")
        print(f"{'='*60}")
        async with websockets.connect(uri) as ws2:
            challenge2 = json.loads(await asyncio.wait_for(ws2.recv(), timeout=10))
            nonce2 = challenge2["payload"]["nonce"]
            device_info2 = _sign_connect(priv_key, device_id, pub_b64url, nonce2,
                                          GATEWAY_TOKEN, CLIENT_ID, CLIENT_MODE, ROLE, SCOPES)
            connect_req2 = dict(connect_req)
            connect_req2["id"] = str(uuid.uuid4())
            connect_req2["params"] = dict(connect_req["params"])
            connect_req2["params"]["device"] = device_info2
            await ws2.send(json.dumps(connect_req2))
            res2 = json.loads(await asyncio.wait_for(ws2.recv(), timeout=10))
            if not res2.get("ok"):
                print(f"❌ Connect failed: {res2}")
                return

            exec_req = {
                "type": "req", "id": str(uuid.uuid4()), "method": "exec",
                "params": {"input": "What is 2+2?"},
            }
            print(f"  Sending: {json.dumps(exec_req)}")
            await ws2.send(json.dumps(exec_req))

            deadline2 = asyncio.get_event_loop().time() + 30
            while asyncio.get_event_loop().time() < deadline2:
                remaining2 = deadline2 - asyncio.get_event_loop().time()
                try:
                    raw2 = await asyncio.wait_for(ws2.recv(), timeout=min(remaining2, 5))
                except asyncio.TimeoutError:
                    print("  ⏰ Timed out waiting for exec response.")
                    break
                data2 = json.loads(raw2)
                event2 = data2.get("event", "")
                if event2 in ("health", "presence", "tick"):
                    continue
                print(f"  [{data2.get('type','')}/{event2}] {json.dumps(data2, default=str)[:500]}")
                if data2.get("type") == "res" and data2.get("id") == exec_req["id"]:
                    break
                if event2 == "chat":
                    state2 = data2.get("payload", {}).get("state", "")
                    if state2 == "final":
                        msg2 = data2.get("payload", {}).get("message", "")
                        if msg2:
                            print(f"  ✅ Got response: {msg2}")
                        else:
                            print(f"  ⚠️  Empty final.")
                        break
    else:
        print("\n⚠️  'exec' method not available.")

    print("\nDone.")

if __name__ == "__main__":
    asyncio.run(test())
