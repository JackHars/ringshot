#!/usr/bin/env python3
"""
RingShot SMS Dispatch — standalone SMS sender via Twilio.

Usage as CLI:
    python3.13 sms.py +16479206300 -m "Hey, the deploy finished. All green."
    python3.13 sms.py +16479206300 --name Alex -m "We finished the refactoring."

Usage as importable function:
    from sms import dispatch_sms
    result = await dispatch_sms(
        phone="+16479206300",
        message="We finished the refactoring.",
        recipient_name="Alex",
    )
"""

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

# Load .env
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    for line in _env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip())

# Terminal statuses — once a message reaches one of these, it won't change
_TERMINAL_STATUSES = {"delivered", "undelivered", "failed", "sent", "canceled"}


async def dispatch_sms(
    phone: str,
    message: str,
    recipient_name: str | None = None,
    from_number: str | None = None,
) -> dict:
    """
    Send an SMS message via Twilio.

    Args:
        phone:          E.164 phone number (e.g. "+16479206300")
        message:        The message body to send
        recipient_name: Optional name — prepends "Hey {name}, " to the message
        from_number:    Override the sender number (default: TWILIO_PHONE_NUMBER env var)

    Returns:
        dict with sid, status, to, from_, body, error_code, error_message
    """
    try:
        from twilio.rest import Client
    except ImportError:
        raise RuntimeError("Install twilio: pip install twilio")

    account_sid = os.environ.get("TWILIO_ACCOUNT_SID")
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN")
    twilio_number = from_number or os.environ.get("TWILIO_PHONE_NUMBER")

    if not account_sid or not auth_token:
        raise RuntimeError("Missing TWILIO_ACCOUNT_SID or TWILIO_AUTH_TOKEN in environment")
    if not twilio_number:
        raise RuntimeError("Missing TWILIO_PHONE_NUMBER in environment (or pass from_number)")

    # Prepend recipient name greeting if provided
    body = message
    if recipient_name:
        body = f"Hey {recipient_name}, {message}"

    print(f"[sms] Sending to {phone} from {twilio_number}")
    print(f"[sms] Body: {body[:120]}{'...' if len(body) > 120 else ''}")

    client = Client(account_sid, auth_token)

    try:
        msg = client.messages.create(
            to=phone,
            from_=twilio_number,
            body=body,
        )
        print(f"[sms] Queued — SID: {msg.sid}, initial status: {msg.status}")
    except Exception as e:
        print(f"[sms] ✗ FAILED to send: {e}")
        raise

    # Poll for delivery status (Twilio is async — 'queued' doesn't mean delivered)
    final_status = msg.status
    error_code = msg.error_code
    error_message = msg.error_message
    for attempt in range(10):
        if final_status in _TERMINAL_STATUSES:
            break
        time.sleep(0.5)
        refreshed = client.messages(msg.sid).fetch()
        final_status = refreshed.status
        error_code = refreshed.error_code
        error_message = refreshed.error_message

    if final_status in ("delivered", "sent"):
        print(f"[sms] ✓ {final_status.upper()} — SID: {msg.sid}")
    elif final_status in ("failed", "undelivered"):
        print(f"[sms] ✗ {final_status.upper()} — SID: {msg.sid}")
        print(f"[sms]   Error {error_code}: {error_message}")
    else:
        print(f"[sms] ⏳ Status after 5s: {final_status} — SID: {msg.sid}")

    return {
        "sid": msg.sid,
        "status": final_status,
        "to": msg.to,
        "from_": msg.from_,
        "body": body,
        "error_code": error_code,
        "error_message": error_message,
    }


# ── CLI Interface ────────────────────────────────────────────────

def cli():
    parser = argparse.ArgumentParser(
        description="RingShot SMS — send an SMS via Twilio",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Quick SMS
  python3.13 sms.py "+16479206300" -m "The build passed. We're good to deploy."

  # Named recipient (adds "Hey Alex, " prefix)
  python3.13 sms.py "+16479206300" --name Alex -m "We finished the refactoring."

  # See all options
  python3.13 sms.py --help
        """,
    )
    parser.add_argument("phone", help="Phone number in E.164 format (e.g. +16479206300)")
    parser.add_argument("-m", "--message", required=True, help="The message body to send")
    parser.add_argument("-n", "--name", default=None, help="Recipient name (prepends greeting)")

    args = parser.parse_args()

    asyncio.run(dispatch_sms(
        phone=args.phone,
        message=args.message,
        recipient_name=args.name,
    ))


if __name__ == "__main__":
    cli()
