#!/usr/bin/env python3
"""
RingShot Dispatch — standalone outbound call dispatcher with multi-format context ingestion.

Usage as CLI:
    python3.13 dispatch.py +16479206300 \
        --name Gus \
        --message "We finished the refactoring. The file went from 4800 to 3700 lines." \
        --context report.pdf notes.docx stats.txt \
        --personality friendly

Usage as importable function:
    from dispatch import dispatch_call
    await dispatch_call(
        phone="+16479206300",
        message="We finished the refactoring...",
        recipient_name="Gus",
        context=["report.pdf", "Phase 1 extracted 3 hooks..."],  # mix files + inline text
        personality="friendly",
    )

Supported context formats: .txt .md .pdf .docx .doc .json .csv .html .htm
"""

import asyncio
import argparse
import csv
import io
import json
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

from livekit import api


# ── File Readers ─────────────────────────────────────────────────

def read_pdf(path: Path) -> str:
    """Extract text from a PDF file."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        pages = []
        for i, page in enumerate(reader.pages):
            text = page.extract_text()
            if text:
                pages.append(f"[Page {i + 1}]\n{text.strip()}")
        return "\n\n".join(pages)
    except ImportError:
        raise RuntimeError("Install pypdf: pip install pypdf")


def read_docx(path: Path) -> str:
    """Extract text from a .docx file."""
    try:
        from docx import Document
        doc = Document(str(path))
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        return "\n\n".join(paragraphs)
    except ImportError:
        raise RuntimeError("Install python-docx: pip install python-docx")


def read_csv_file(path: Path) -> str:
    """Convert CSV to readable text."""
    with open(path, "r", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        rows = list(reader)
    if not rows:
        return ""
    # Format as a readable table
    header = rows[0]
    lines = [" | ".join(header), "-" * (len(" | ".join(header)))]
    for row in rows[1:]:
        lines.append(" | ".join(row))
    return "\n".join(lines)


def read_json_file(path: Path) -> str:
    """Pretty-print JSON for readability."""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return json.dumps(data, indent=2)


def read_html(path: Path) -> str:
    """Strip HTML tags and return plain text."""
    import re
    text = path.read_text(encoding="utf-8")
    # Remove script/style blocks
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Remove tags
    text = re.sub(r"<[^>]+>", " ", text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


# File extension → reader mapping
_READERS = {
    ".pdf": read_pdf,
    ".docx": read_docx,
    ".doc": read_docx,   # best effort — works for .docx saved as .doc
    ".csv": read_csv_file,
    ".json": read_json_file,
    ".html": read_html,
    ".htm": read_html,
}


def read_file_content(path: Path) -> str:
    """
    Read a file and return its text content.
    Supports: .txt .md .pdf .docx .doc .json .csv .html .htm
    Falls back to plain text for unknown extensions.
    """
    suffix = path.suffix.lower()
    reader = _READERS.get(suffix)
    if reader:
        return reader(path)
    # Default: read as plain text
    return path.read_text(encoding="utf-8")


def resolve_context(sources: list[str] | str | None) -> str:
    """
    Resolve context from a mix of file paths and inline strings.

    Args:
        sources: A string, a list of strings (file paths or inline text), or None.
                 File paths are detected and read automatically.

    Returns:
        Combined context string with source headers.
    """
    if sources is None:
        return ""
    if isinstance(sources, str):
        sources = [sources]

    parts = []
    for source in sources:
        source = source.strip()
        if not source:
            continue
        p = Path(source)
        if p.is_file():
            try:
                content = read_file_content(p)
                parts.append(f"[Source: {p.name}]\n{content}")
                print(f"[dispatch] ✓ Read context from {p.name} ({p.suffix}, {len(content):,} chars)")
            except Exception as e:
                print(f"[dispatch] ⚠ Failed to read {p.name}: {e}")
                parts.append(f"[Source: {p.name}]\n(failed to read: {e})")
        else:
            # Inline text
            parts.append(source)

    return "\n\n".join(parts)


# ── Prompt Builder ───────────────────────────────────────────────

def build_purpose(message: str, recipient_name: str | None = None) -> str:
    """
    Build the purpose/objective string with behavioral scaffolding baked in.
    The caller just provides the raw message — all the confusion-handling,
    identity-verification, and response-interpretation rules are automatic.
    """
    lines = []

    # Identity verification (if recipient name provided)
    if recipient_name:
        lines.append(
            f"Start by saying: Hey, is this {recipient_name}? Then WAIT for their response."
        )
        lines.append("")
        lines.append("IMPORTANT RULES FOR INTERPRETING RESPONSES:")
        lines.append(
            "Only treat the following as a NO: explicit statements like "
            "'no', 'nope', 'wrong number', 'there is no one by that name here'."
        )
        lines.append(
            "If someone says 'what?', 'huh?', 'who is this?', 'what do you want?' "
            "— those are NOT a no. Those mean they are confused or caught off guard. "
            "If confused, calmly re-explain: Hey sorry to bother you, I am calling to "
            f"share a quick update with {recipient_name}. Is this them?"
        )
        lines.append("")
        lines.append(
            f"Once they confirm YES (yeah, yes, yep, that's me, speaking, etc):"
        )

    # The actual message to deliver
    lines.append(
        "Deliver the following update naturally and conversationally, "
        "like you are telling a friend some exciting news. "
        "Paraphrase it in your own words — do NOT read it robotically or word-for-word:"
    )
    lines.append("")
    lines.append(message)
    lines.append("")
    lines.append(
        "After delivering the full update, ask if they have any questions."
    )

    # Wrong-person handling
    if recipient_name:
        lines.append("")
        lines.append(
            f"If they explicitly say NO to being {recipient_name}: "
            "say 'oh sorry about that, have a good night' and politely end the conversation."
        )

    return "\n".join(lines)


def build_context(context: str | None = None) -> str:
    """Wrap context with instructions not to volunteer it."""
    if not context:
        return ""
    return (
        "BACKGROUND REFERENCE (do NOT read this out loud — "
        "only use if asked specific follow-up questions):\n\n"
        + context
    )


# ── Dispatch Function ───────────────────────────────────────────

async def dispatch_call(
    phone: str,
    message: str,
    recipient_name: str | None = None,
    context: list[str] | str | None = None,
    personality: str = "",
    agent_name: str = "ringshot-agent",
) -> dict:
    """
    Dispatch an outbound call with behavioral scaffolding auto-generated.

    Args:
        phone:          E.164 phone number (e.g. "+16479206300")
        message:        The message/update to deliver (plain text, conversational)
        recipient_name: Optional name for identity verification ("Is this Gus?")
        context:        Background context — a string, a list of strings/file paths,
                        or None. File paths (.pdf, .docx, .txt, etc.) are auto-read.
        personality:    Optional personality preset (e.g. "friendly", "professional")
        agent_name:     Agent to dispatch (default: ringshot-agent)

    Returns:
        dict with dispatch details (room_name, dispatch_id, etc.)
    """
    resolved = resolve_context(context)
    purpose = build_purpose(message, recipient_name)
    ctx_str = build_context(resolved)

    lk = api.LiveKitAPI(
        url=os.environ["LIVEKIT_URL"],
        api_key=os.environ["LIVEKIT_API_KEY"],
        api_secret=os.environ["LIVEKIT_API_SECRET"],
    )

    metadata = json.dumps({
        "phone_number": phone,
        "purpose": purpose,
        "context": ctx_str,
        "personality": personality,
    })

    room_name = f"ringshot-{int(time.time())}"
    print(f"[dispatch] Creating room: {room_name}")

    try:
        room = await lk.room.create_room(api.CreateRoomRequest(
            name=room_name,
            metadata=metadata,
            empty_timeout=30,
        ))
        print(f"[dispatch] ✓ Room created: {room.name} (sid: {room.sid})")
    except Exception as e:
        print(f"[dispatch] ✗ FAILED to create room: {e}")
        await lk.aclose()
        raise

    print(f"[dispatch] Dispatching agent: {agent_name}")
    print(f"[dispatch] Phone: {phone}")
    if recipient_name:
        print(f"[dispatch] Recipient: {recipient_name}")
    print(f"[dispatch] Message: {message[:120]}...")

    try:
        dispatch = await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                room=room_name,
                agent_name=agent_name,
                metadata=metadata,
            )
        )
        print(f"[dispatch] ✓ Agent dispatched — {phone} should ring shortly")
    except Exception as e:
        print(f"[dispatch] ✗ FAILED to dispatch: {e}")
        await lk.aclose()
        raise

    await lk.aclose()

    return {
        "room_name": room_name,
        "room_sid": room.sid,
        "dispatch_id": dispatch.id,
        "phone": phone,
        "recipient_name": recipient_name,
    }


# ── CLI Interface ────────────────────────────────────────────────

def cli():
    parser = argparse.ArgumentParser(
        description="RingShot Dispatch — send an outbound update call",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Quick call with inline message
  python3.13 dispatch.py +16479206300 -m "Hey, the deploy finished. All green."

  # Named recipient with identity verification
  python3.13 dispatch.py +16479206300 --name Gus -m "We finished the refactoring..."

  # Context from a PDF
  python3.13 dispatch.py +16479206300 --name Gus -m "Here's your report summary" -c report.pdf

  # Multiple context sources (mix files + inline text)
  python3.13 dispatch.py +16479206300 --name Gus -m "Big update" -c report.pdf notes.docx "extra inline context"

  # With personality
  python3.13 dispatch.py +16479206300 -m "Meeting reminder" --personality professional
        """,
    )
    parser.add_argument("phone", help="Phone number in E.164 format (e.g. +16479206300)")
    parser.add_argument("-m", "--message", required=True, help="The message/update to deliver")
    parser.add_argument("-n", "--name", default=None, help="Recipient name for identity verification")
    parser.add_argument("-c", "--context", nargs="+", default=None,
                        help="Background context: file paths (.pdf .docx .txt .csv .json .html) "
                             "and/or inline strings. Multiple values accepted.")
    parser.add_argument("-p", "--personality", default="friendly",
                        help="Personality preset (default: friendly)")

    args = parser.parse_args()

    asyncio.run(dispatch_call(
        phone=args.phone,
        message=args.message,
        recipient_name=args.name,
        context=args.context,
        personality=args.personality,
    ))


if __name__ == "__main__":
    cli()
