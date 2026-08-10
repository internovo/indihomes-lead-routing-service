"""
Manual diagnostic: fetch ONE real Cosmos document by project code and
print it with any phone-shaped value masked, so you can confirm the
actual field names (salesPerson, salesPersonNumber, displayName, ...)
without needing the Azure Portal open.

This is exactly the "pull one redacted real Cosmos document" step from
README.md's "Field-name assumptions" and the implementation plan's
"Verification Items Before Coding" - do this BEFORE trusting the
COSMOS_SALESPERSON_NAME_FIELD / COSMOS_SALESPERSON_PHONE_FIELD defaults
in .env.

Usage:
    python scripts/inspect_cosmos_document.py INV_GW_552
    python scripts/inspect_cosmos_document.py INV_GW_552 --show-raw-phones
    python scripts/inspect_cosmos_document.py INV_GW_552 --auth aad
    python scripts/inspect_cosmos_document.py INV_GW_552 --auth conn

Authentication - three modes, auto-detected in this priority order
(override with --auth):
  conn  Uses COSMOS_CONNECTION_STRING from .env - a single value copied
        via the ONE "Copy" button next to Primary/Secondary Connection
        String in the Portal's Keys blade. Recommended if the bare key
        keeps failing with "Unauthorized / wrong key" - that error
        usually means the key value itself got mangled in copy-paste
        (a masked/dotted input field is easy to under- or over-select
        manually), and the connection string's single self-contained
        copy button sidesteps that entirely. Used automatically first
        if COSMOS_CONNECTION_STRING is set.
  key   Uses COSMOS_KEY from .env (the bare account key). Used
        automatically if COSMOS_CONNECTION_STRING is blank but
        COSMOS_KEY is set.
  aad   Uses your own Azure AD login (the same identity Data Explorer
        uses) via DefaultAzureCredential - requires `az login` to have
        been run in this terminal first, and requires your account to
        have the Cosmos DB Built-in Data Reader role (or higher) on
        this account. Used automatically if neither of the above is
        set. Needs the `azure-identity` package: pip install azure-identity

All three modes read the SAME documents - use whichever is actually
working for you right now. If one fails with an auth error, try the
others explicitly with --auth.
"""
import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
load_dotenv()

from app.config import get_settings  # noqa: E402
from app.utils.field_validation import validate_field_name  # noqa: E402

_PHONE_LIKE = re.compile(r"^\+?\d[\d\s\-()]{8,14}\d$")

# A real Cosmos master/read-only key is a base64-encoded 64-byte value,
# which is always exactly 88 characters (including the trailing "==").
# Not a hard requirement enforced anywhere else - just a red flag worth
# surfacing before wasting a round trip to Cosmos on a key that's
# obviously been truncated or corrupted in copy-paste.
_EXPECTED_COSMOS_KEY_LENGTH = 88


def _mask_value(key: str, value):
    """Best-effort: masks any string value that LOOKS like a phone
    number (digits, optionally with +/space/-/() punctuation, 9-15
    digits total) to its last 4 digits, regardless of which field it's
    in - this is a diagnostic tool, not the request-serving code path,
    so it errs on the side of masking too much rather than too little."""
    if isinstance(value, str):
        digits = re.sub(r"\D", "", value)
        if len(digits) >= 9 and _PHONE_LIKE.match(value.strip()):
            return f"...{digits[-4:]} (masked - {len(digits)} digits, key={key!r})"
    return value


def _mask_document(doc: dict) -> dict:
    return {k: _mask_value(k, v) for k, v in doc.items()}


def _print_key_shape_diagnostic(raw_key: str) -> None:
    """Prints a SAFE (non-secret-revealing) summary of the configured
    key's shape, so a truncated/mangled/wrong-account copy-paste is
    obvious BEFORE hitting Cosmos and getting a generic 401. Never
    prints the key itself - only its length and first/last 2 characters,
    which is not enough to reconstruct it."""
    length = len(raw_key)
    preview = f"{raw_key[:2]}...{raw_key[-2:]}" if length >= 4 else "(too short to preview)"
    has_leading_or_trailing_ws = raw_key != raw_key.strip()
    print(f"COSMOS_KEY shape check: length={length} (expected {_EXPECTED_COSMOS_KEY_LENGTH} for a "
          f"standard Cosmos key), preview={preview!r}, had_surrounding_whitespace={has_leading_or_trailing_ws}")
    if length != _EXPECTED_COSMOS_KEY_LENGTH:
        print(
            f"  \u26a0 This is NOT the usual 88-character length for a Cosmos key.\n"
            f"  Strongly recommend switching to --auth conn (COSMOS_CONNECTION_STRING) instead -\n"
            f"  see this script's --help / module docstring for why the bare key field is fragile\n"
            f"  to copy manually. Or: Portal -> Cosmos DB account -> Settings -> Keys -> Read-only\n"
            f"  Keys, click the COPY ICON next to Primary Key (not manual click-drag), and paste\n"
            f"  over the COSMOS_KEY= line in .env with nothing else on that line."
        )
    if has_leading_or_trailing_ws:
        print("  Note: surrounding whitespace was found and has already been auto-stripped by app/config.py "
              "(see Settings._strip_secret_whitespace) - this alone should NOT be the cause of a failure now.")


def _print_connection_string_shape_diagnostic(raw_conn: str) -> None:
    """Same idea as _print_key_shape_diagnostic but for the connection
    string - checks it has the expected AccountEndpoint=...;AccountKey=...;
    shape without ever printing the key portion."""
    has_endpoint = "AccountEndpoint=" in raw_conn
    has_key = "AccountKey=" in raw_conn
    print(f"COSMOS_CONNECTION_STRING shape check: length={len(raw_conn)}, "
          f"has 'AccountEndpoint='={has_endpoint}, has 'AccountKey='={has_key}")
    if not (has_endpoint and has_key):
        print(
            "  \u26a0 This doesn't look like a full connection string (expected both "
            "'AccountEndpoint=' and 'AccountKey=' segments). Re-copy using the Copy button next "
            "to Primary Connection String (or Read-only Keys' connection string, if shown) in "
            "the Portal - it should be one long string, not something you typed or assembled by hand."
        )


def _build_client_and_mode(auth_mode: str, settings):
    """Returns (CosmosClient instance, mode_used, credential_to_close_or_None).
    Tries conn -> key -> aad in that priority order for 'auto'."""
    from azure.cosmos.aio import CosmosClient

    use_conn = auth_mode == "conn" or (auth_mode == "auto" and settings.cosmos_connection_string)
    use_key = auth_mode == "key" or (auth_mode == "auto" and not settings.cosmos_connection_string and settings.cosmos_key)

    if use_conn:
        if not settings.cosmos_connection_string:
            print("--auth conn requested but COSMOS_CONNECTION_STRING is not set in .env.", file=sys.stderr)
            sys.exit(1)
        _print_connection_string_shape_diagnostic(settings.cosmos_connection_string)
        client = CosmosClient.from_connection_string(settings.cosmos_connection_string)
        return client, "connection string (COSMOS_CONNECTION_STRING from .env)", None

    if use_key:
        if not settings.cosmos_key:
            print("--auth key requested but COSMOS_KEY is not set in .env.", file=sys.stderr)
            sys.exit(1)
        _print_key_shape_diagnostic(settings.cosmos_key)
        client = CosmosClient(settings.cosmos_endpoint, credential=settings.cosmos_key)
        return client, "key (COSMOS_KEY from .env)", None

    # aad mode, either explicit or auto-fallback because neither conn nor key is set
    try:
        from azure.identity.aio import DefaultAzureCredential
    except ImportError:
        print(
            "azure-identity is not installed, which is needed for --auth aad.\n"
            "Install it with: pip install azure-identity\n"
            "...or set COSMOS_CONNECTION_STRING or COSMOS_KEY in .env instead.",
            file=sys.stderr,
        )
        sys.exit(1)
    credential = DefaultAzureCredential()
    client = CosmosClient(settings.cosmos_endpoint, credential=credential)
    return client, "aad (your Azure AD login via DefaultAzureCredential - run `az login` first if this fails)", credential


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project_code", help='e.g. "INV_GW_552"')
    parser.add_argument("--code-field", default=None, help="Override COSMOS_PROJECT_CODE_FIELD for this lookup only")
    parser.add_argument("--auth", choices=["auto", "conn", "key", "aad"], default="auto",
                         help="Which credential to use - default 'auto' tries connection string, then key, then your Azure AD login.")
    parser.add_argument("--show-raw-phones", action="store_true",
                         help="DANGEROUS: print phone numbers unmasked. Only use on your own machine, never paste output anywhere shared.")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.cosmos_endpoint and args.auth != "conn" and not (args.auth == "auto" and settings.cosmos_connection_string):
        print("COSMOS_ENDPOINT is not set in .env - nothing to connect to (unless using --auth conn).", file=sys.stderr)
        sys.exit(1)

    print(f"COSMOS_ENDPOINT = {settings.cosmos_endpoint or '(using connection string instead)'}")
    print(f"COSMOS_DATABASE = {settings.cosmos_database}")
    print(f"COSMOS_PROPERTIES_CONTAINER = {settings.cosmos_properties_container}")

    code_field = validate_field_name(args.code_field or settings.cosmos_project_code_field, "COSMOS_PROJECT_CODE_FIELD")
    client, mode_used, credential_to_close = _build_client_and_mode(args.auth, settings)
    print(f"Connecting using: {mode_used}\n")

    from azure.cosmos.exceptions import CosmosHttpResponseError

    try:
        database = client.get_database_client(settings.cosmos_database)
        container = database.get_container_client(settings.cosmos_properties_container)

        query = f"SELECT * FROM c WHERE c.{code_field} = @code"
        docs = []
        try:
            async for item in container.query_items(query=query, parameters=[{"name": "@code", "value": args.project_code}]):
                docs.append(item)
        except CosmosHttpResponseError as exc:
            if exc.status_code == 401:
                print(
                    "\n\u2716 Unauthorized (401) from Cosmos. This means the credential itself is being\n"
                    "  rejected - not a permissions issue on a specific container. Most likely causes,\n"
                    "  in order of likelihood:\n"
                    "  1. If using --auth key: the key shape check above doesn't say 88 characters, or\n"
                    "     even if it does, try --auth conn instead (COSMOS_CONNECTION_STRING) - a\n"
                    "     single self-contained copy is much harder to get wrong than the bare key field.\n"
                    "  2. The credential belongs to a DIFFERENT Cosmos account than COSMOS_ENDPOINT points\n"
                    "     to - if your subscription has more than one Cosmos account, double check you're\n"
                    "     on the indihomes account's Keys page, not a different project's.\n"
                    "  3. (--auth aad only) `az login` hasn't been run in this terminal, or the logged-in\n"
                    "     account still doesn't have the Cosmos DB Built-in Data Reader role - re-check\n"
                    "     the role assignment actually saved in the Portal (IAM tab on the Cosmos account).\n"
                    f"\nRaw error: {exc}"
                )
                sys.exit(1)
            raise

        if not docs:
            print(f"No document found where c.{code_field} == {args.project_code!r}.")
            print(f"Either the project code doesn't exist, or COSMOS_PROJECT_CODE_FIELD "
                  f"({code_field!r}) is wrong - try --code-field to test another guess.")
            sys.exit(1)

        for i, doc in enumerate(docs, 1):
            print(f"\n=== Document {i} of {len(docs)} (id={doc.get('id')}) ===")
            shown = doc if args.show_raw_phones else _mask_document(doc)
            print(json.dumps(shown, indent=2, ensure_ascii=False, default=str))

        print("\n=== Field names present on this document (top level) ===")
        for k in sorted(docs[0].keys()):
            print(f"  {k}")

        print(f"\nCurrently configured in .env:")
        print(f"  COSMOS_PROJECT_CODE_FIELD       = {settings.cosmos_project_code_field}")
        print(f"  COSMOS_SALESPERSON_NAME_FIELD   = {settings.cosmos_salesperson_name_field}   -> present on doc? {settings.cosmos_salesperson_name_field in docs[0]}")
        print(f"  COSMOS_SALESPERSON_PHONE_FIELD  = {settings.cosmos_salesperson_phone_field}   -> present on doc? {settings.cosmos_salesperson_phone_field in docs[0]}")
        print(f"  COSMOS_PROPERTY_NAME_FIELD      = {settings.cosmos_property_name_field}   -> present on doc? {settings.cosmos_property_name_field in docs[0]}")
    finally:
        await client.close()
        if credential_to_close is not None:
            await credential_to_close.close()


if __name__ == "__main__":
    asyncio.run(main())
