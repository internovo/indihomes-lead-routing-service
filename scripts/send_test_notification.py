"""
Controlled, one-off REAL WATI send - for the "test with demo data and
confirm the message actually arrives" step, WITHOUT touching Cosmos
data and WITHOUT relying on WATI_DRY_RUN in .env (so your .env can stay
safely at WATI_DRY_RUN=true for the running service the whole time).

This bypasses dry-run ONLY for this one manual invocation, and ONLY
sends to the phone number YOU pass on the command line - it never reads
a salesperson's number from Cosmos. Use your own WhatsApp number (or a
teammate's, with their OK) as --phone for the demo test.

Usage:
    python scripts/send_test_notification.py \\
        --phone 91XXXXXXXXXX \\
        --property-name "38 Avenue" \\
        --lead-name "Rituja (TEST)" \\
        --configuration "2BHK" \\
        --budget "1Cr-2Cr" \\
        --possession "Near possession" \\
        --confirm SEND

Requires WATI_API_ENDPOINT and WATI_API_KEY to already be set in .env.
Prints the exact payload and asks you to pass --confirm SEND (not just
a prompt) before it will actually call WATI - this is deliberately a
little annoying so it can never fire by accident.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
load_dotenv()

from app.config import get_settings  # noqa: E402
from app.services import wati_service  # noqa: E402
from app.utils.phone import is_valid_phone, mask_phone, normalize_phone  # noqa: E402


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--phone", required=True, help="SAFE test number to receive the real message, e.g. your own")
    parser.add_argument("--property-name", default="38 Avenue (TEST)")
    parser.add_argument("--lead-name", default="Test Lead")
    parser.add_argument("--configuration", default="2BHK")
    parser.add_argument("--budget", default="1Cr-2Cr")
    parser.add_argument("--possession", default="Near possession")
    parser.add_argument("--confirm", default="", help='Must be exactly "SEND" to actually call WATI')
    args = parser.parse_args()

    settings = get_settings()
    if not wati_service.is_configured():
        print("WATI_API_ENDPOINT / WATI_API_KEY are not set in .env - nothing to send with.", file=sys.stderr)
        sys.exit(1)

    phone = normalize_phone(args.phone)
    if not is_valid_phone(phone):
        print(f"'{args.phone}' -> normalized to {phone!r}, which doesn't look like a valid Indian mobile number. Aborting.", file=sys.stderr)
        sys.exit(1)

    parameters = wati_service._build_parameters(
        args.property_name, args.lead_name, args.configuration, args.budget, args.possession,
    )

    print("=== This will send a REAL WhatsApp message via WATI ===")
    print(f"  Template:  {settings.wati_template_name}")
    print(f"  Recipient: {mask_phone(phone)} (full number used for the actual send, not printed here)")
    print(f"  Endpoint:  {settings.wati_api_endpoint}")
    print("  Parameters:")
    for p in parameters:
        print(f"    {p['name']!r}: {p['value']!r}")
    print()

    if args.confirm != "SEND":
        print('Not sending - pass --confirm SEND to actually call WATI once the above looks correct.')
        sys.exit(0)

    print("Sending...")
    try:
        result = await wati_service._send_template(phone, settings.wati_template_name, parameters)
        print("WATI response:")
        print(result)
        print("\nIf this succeeded, check the recipient's WhatsApp now - message should arrive within a few seconds.")
    except Exception as exc:  # noqa: BLE001 - this is an interactive diagnostic script, show the real error
        print(f"Send failed: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
