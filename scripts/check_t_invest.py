"""Check read access to T-Invest without printing account data."""

import os
from pathlib import Path
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


env_path = Path(__file__).resolve().parents[1] / ".env"
settings = {}
if env_path.exists():
    for line in env_path.read_text().splitlines():
        key, separator, value = line.partition("=")
        if separator and not key.lstrip().startswith("#"):
            settings[key.strip()] = value.strip().strip("'\042")

token = os.environ.get("T_INVEST_TOKEN", settings.get("T_INVEST_TOKEN", ""))
verify = os.environ.get(
    "T_INVEST_VERIFY", settings.get("T_INVEST_VERIFY", "true")
).lower()
if not token:
    raise SystemExit("T_INVEST_TOKEN is missing.")
if verify not in {"true", "false"}:
    raise SystemExit("T_INVEST_VERIFY must be true or false.")

context = ssl.create_default_context()
if verify == "false":
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

request = Request(
    "https://invest-public-api.tbank.ru/rest/"
    "tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts",
    data=b"{}",
    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
)
try:
    with urlopen(request, context=context, timeout=10) as response:
        print(f"T-Invest GetAccounts: HTTP {response.status}")
except HTTPError as error:
    raise SystemExit(f"T-Invest GetAccounts: HTTP {error.code}") from None
except URLError as error:
    raise SystemExit(f"T-Invest connection error: {error.reason}") from None
