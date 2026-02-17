#!/usr/bin/env python3
"""
One-time setup script: creates LiveKit SIP Inbound Trunk + Dispatch Rule
so that incoming calls to the Twilio number are routed to the ringshot-agent.

Usage:
    python3.13 setup_inbound.py

Prerequisites:
    - .env must contain LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, TWILIO_PHONE_NUMBER
    - The LiveKit SDK must be installed (already in .venv)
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
    # Accept optional --trunk-id to skip step 1 if trunk already exists
    trunk_id_override = None
    for i, arg in enumerate(sys.argv[1:], 1):
        if arg == "--trunk-id" and i < len(sys.argv) - 1:
            trunk_id_override = sys.argv[i + 1]

    lk_url = os.environ.get("LIVEKIT_URL")
    lk_key = os.environ.get("LIVEKIT_API_KEY")
    lk_secret = os.environ.get("LIVEKIT_API_SECRET")
    twilio_number = os.environ.get("TWILIO_PHONE_NUMBER")

    if not all([lk_url, lk_key, lk_secret, twilio_number]):
        print("ERROR: Missing required env vars. Check .env for:")
        print("  LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET, TWILIO_PHONE_NUMBER")
        sys.exit(1)

    lk = api.LiveKitAPI(url=lk_url, api_key=lk_key, api_secret=lk_secret)

    print(f"[setup] LiveKit URL: {lk_url}")
    print(f"[setup] Twilio number: {twilio_number}")
    print()

    # ── Step 1: Create SIP Inbound Trunk ──────────────────────────
    if trunk_id_override:
        trunk_id = trunk_id_override
        print("━" * 50)
        print(f"Step 1: SKIPPED — using existing trunk: {trunk_id}")
        print("━" * 50)
    else:
        print("━" * 50)
        print("Step 1: Creating SIP Inbound Trunk...")
        print("━" * 50)

        try:
            trunk = await lk.sip.create_sip_inbound_trunk(
                api.CreateSIPInboundTrunkRequest(
                    trunk=api.SIPInboundTrunkInfo(
                        name="RingShot Inbound",
                        numbers=[twilio_number],
                        krisp_enabled=True,
                    )
                )
            )
            trunk_id = trunk.sip_trunk_id
            print(f"  ✓ Inbound trunk created: {trunk_id}")
            print(f"    Name: RingShot Inbound")
            print(f"    Number: {twilio_number}")
        except Exception as e:
            print(f"  ✗ Failed to create inbound trunk: {e}")
            print(f"    If trunk already exists, re-run with: --trunk-id <ID>")
            await lk.aclose()
            sys.exit(1)

    # ── Step 2: Create SIP Dispatch Rule ──────────────────────────
    print()
    print("━" * 50)
    print("Step 2: Creating SIP Dispatch Rule...")
    print("━" * 50)

    try:
        dispatch = await lk.sip.create_sip_dispatch_rule(
            api.CreateSIPDispatchRuleRequest(
                rule=api.SIPDispatchRule(
                    dispatch_rule_individual=api.SIPDispatchRuleIndividual(
                        room_prefix="inbound-",
                    )
                ),
                name="RingShot Inbound Dispatch",
                trunk_ids=[trunk_id],
                room_config=api.RoomConfiguration(
                    agents=[
                        api.RoomAgentDispatch(
                            agent_name="ringshot-agent",
                            metadata=json.dumps({"inbound": True}),
                        )
                    ]
                ),
            )
        )
        rule_id = dispatch.sip_dispatch_rule_id
        print(f"  ✓ Dispatch rule created: {rule_id}")
        print(f"    Room prefix: inbound-")
        print(f"    Agent: ringshot-agent")
        print(f"    Trunk: {trunk_id}")
    except Exception as e:
        print(f"  ✗ Failed to create dispatch rule: {e}")
        await lk.aclose()
        sys.exit(1)

    # ── Step 3: Print Twilio Config Instructions ──────────────────
    # Extract the SIP host from the LiveKit URL
    # wss://main-molck3o5.livekit.cloud -> main-molck3o5.sip.livekit.cloud
    lk_host = lk_url.replace("wss://", "").replace("ws://", "")
    sip_host = lk_host.replace(".livekit.cloud", ".sip.livekit.cloud")

    print()
    print("━" * 50)
    print("Step 3: Configure Twilio (MANUAL)")
    print("━" * 50)
    print()
    print("  Now configure Twilio to forward calls to LiveKit:")
    print()
    print("  1. Go to: https://console.twilio.com/us1/develop/sip-trunking/trunks")
    print("  2. Create a new Elastic SIP Trunk (e.g., 'RingShot Inbound')")
    print("  3. Under 'Origination' tab, add URI:")
    print(f"     sip:{sip_host}")
    print("     Priority: 1, Weight: 1")
    print("  4. Go to: Phone Numbers → Active Numbers → {twilio_number}")
    print("     Voice Configuration → Configure With: 'SIP Trunk'")
    print("     Select the trunk you just created")
    print()
    print("━" * 50)
    print("DONE! Save these IDs:")
    print("━" * 50)
    print(f"  Inbound Trunk ID: {trunk_id}")
    print(f"  Dispatch Rule ID: {rule_id}")
    print(f"  SIP Host: {sip_host}")
    print()
    print("  Add to .env (optional, for reference):")
    print(f"  LIVEKIT_SIP_INBOUND_TRUNK_ID={trunk_id}")
    print(f"  LIVEKIT_SIP_DISPATCH_RULE_ID={rule_id}")

    await lk.aclose()


if __name__ == "__main__":
    asyncio.run(main())
