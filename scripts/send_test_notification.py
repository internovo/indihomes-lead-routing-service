"""
Controlled, one-off REAL WATI send - for the "test with demo data and
confirm the message actually arrives" step, WITHOUT touching Cosmos
data and WITHOUT relying on WATI_DRY_RUN in .env (so your .env can stay
safely at WATI_DRY_RUN=true for the running service the whole time).

This bypasses dry-run ONLY for this one manual invocation, and ONLY
sends to the phone number YOU pass on --phone - it never reads a
salesperson's number from Cosmos. Use your own WhatsApp number (or a
teammate's, with their OK) as --phone for the demo test.

Fields match the CURRENT template (salesperson_lead_notification2,
2026-08-11) - Client Name / Mobile No (masked) / Looking For / Budget,
plus a static CP block baked into the approved template body itself
(not passed as variables at all - see wati_templates/
salesperson_lead_notification.json). --client-mobile is the CUSTOMER's
number (gets masked automatically before being sent, same as
production) - it is NOT the --phone recipient.

Usage:
    python scripts/send_test_notification.py \\
        --phone 91XXXXXXXXXX \\
        --client-name "Ashwini Parab (TEST)" \\
        --client-mobile 91XXXXXX0169 \\
        --configuration "1BHK/1RK" \\
        --budget "90 Lacs" \\
        --confirm SEND

Requires WATI_API_ENDPOINT, WATI_API_KEY, and WATI_TEMPLATE_NAME to
already be set correctly (WATI_TEMPLATE_NAME must be the CURRENT
approved template name, e.g. salesperson_lead_notification2 - sending
against a stale/mismatched template name is exactly what caused the
2026-08-11 incident documented in claude.md).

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
    parser.add_argument("--phone", required=True, help="SAFE test number to RECEIVE the real message, e.g. your own")
    parser.add_argument("--client-name", default="Ashwini Parab (TEST)")
    parser.add_argument("--client-mobile", default="919876540169", help="Customer's number - gets masked automatically before sending, same as production")
    parser.add_argument("--configuration", default="1BHK/1RK")
    parser.add_argument("--budget", default="90 Lacs")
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

    client_mobile_masked = mask_phone(normalize_phone(args.client_mobile))
    parameters = wati_service._build_parameters(
        args.client_name, client_mobile_masked, args.configuration, args.budget,
    )

    print("=== This will send a REAL WhatsApp message via WATI ===")
    print(f"  Template:  {settings.wati_template_name}  (must be the CURRENT approved template name)")
    print(f"  Recipient: {mask_phone(phone)} (full number used for the actual send, not printed here)")
    print(f"  Endpoint:  {settings.wati_api_endpoint}")
    print("  Parameters:")
    for p in parameters:
        print(f"    {p['name']!r}: {p['value']!r}")
    print()
    print("  Reminder: the static CP block (CP Name, CP Firm Name, CP Location,")
    print("  CP Number, Remarks) is literal text in the approved template itself -")
    print("  it is NOT sent as a parameter here and will appear unchanged in the message.")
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
