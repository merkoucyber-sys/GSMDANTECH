import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SupplierConnectionError(Exception):
    pass


@dataclass(frozen=True)
class FlashXOrderResult:
    provider_reference: str
    status: str
    message: str = ""
    rental_username: str = ""
    rental_password: str = ""
    rental_expires_at: datetime | None = None


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _request_json(url, api_key):
    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "X-API-Key": api_key,
        },
    )
    opener = build_opener(_NoRedirectHandler)
    try:
        with opener.open(request, timeout=10) as response:
            if not 200 <= response.getcode() < 300:
                raise SupplierConnectionError(
                    f"Supplier endpoint returned HTTP {response.getcode()}."
                )
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        raise SupplierConnectionError(
            f"Supplier endpoint returned HTTP {error.code}."
        ) from error
    except URLError as error:
        raise SupplierConnectionError(
            f"Could not reach supplier endpoint: {error.reason}"
        ) from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SupplierConnectionError(
            "Supplier endpoint did not return valid JSON."
        ) from error
    except TimeoutError as error:
        raise SupplierConnectionError("Supplier endpoint timed out.") from error


def test_flashx_connection(supplier):
    api_key = supplier.get_api_credentials().strip()
    if not api_key:
        raise SupplierConnectionError("No API key is configured for this supplier.")

    parsed_url = urlsplit(supplier.api_base_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    base_url = supplier.api_base_url.rstrip("/")
    _request_json(f"{base_url}/balance", api_key)
    _request_json(f"{base_url}/catalog", api_key)


def fetch_flashx_balance(supplier):
    api_key = supplier.get_api_credentials().strip()
    if not api_key:
        raise SupplierConnectionError("No API key is configured for this supplier.")

    parsed_url = urlsplit(supplier.api_base_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    payload = _request_json(
        f"{supplier.api_base_url.rstrip('/')}/balance",
        api_key,
    )
    if not isinstance(payload, dict):
        raise SupplierConnectionError(
            "Supplier balance endpoint returned an unexpected response."
        )
    raw_balance = (
        payload.get("balance")
        or payload.get("available_balance")
        or payload.get("credits")
        or payload.get("credit")
        or payload.get("data")
    )
    if isinstance(raw_balance, dict):
        raw_balance = (
            raw_balance.get("balance")
            or raw_balance.get("available_balance")
            or raw_balance.get("credits")
            or raw_balance.get("credit")
        )
    try:
        balance = Decimal(str(raw_balance))
    except (InvalidOperation, TypeError, ValueError):
        raise SupplierConnectionError(
            "Supplier balance endpoint did not return a numeric balance."
        )
    if not balance.is_finite():
        raise SupplierConnectionError(
            "Supplier balance endpoint returned an invalid balance."
        )
    return balance


def fetch_flashx_catalog(supplier):
    api_key = supplier.get_api_credentials().strip()
    if not api_key:
        raise SupplierConnectionError("No API key is configured for this supplier.")

    parsed_url = urlsplit(supplier.api_base_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    base_url = supplier.api_base_url.rstrip("/")
    return _request_json(f"{base_url}/catalog", api_key)


def _nested_case_insensitive_value(value, *names):
    def find_value(item, name):
        if isinstance(item, dict):
            for key, child in item.items():
                if (
                    str(key).casefold() == name.casefold()
                    and child not in (None, "")
                    and not isinstance(child, (dict, list))
                ):
                    return str(child).strip()
                nested = find_value(child, name)
                if nested:
                    return nested
        elif isinstance(item, list):
            for child in item:
                nested = find_value(child, name)
                if nested:
                    return nested
        return ""

    for name in names:
        result = find_value(value, name)
        if result:
            return result
    return ""


def _nested_string_values(value):
    if isinstance(value, dict):
        return [
            text
            for child in value.values()
            for text in _nested_string_values(child)
        ]
    if isinstance(value, list):
        return [
            text
            for child in value
            for text in _nested_string_values(child)
        ]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _nested_message_values(value):
    messages = []
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).casefold() in ("message", "reply", "detail"):
                messages.extend(_nested_string_values(child))
            else:
                messages.extend(_nested_message_values(child))
    elif isinstance(value, list):
        for child in value:
            messages.extend(_nested_message_values(child))
    return messages


def _rental_login_details(order, payload, message):
    username = (
        _nested_case_insensitive_value(
            order,
            "username",
            "login",
            "user",
            "account_username",
        )
        or _nested_case_insensitive_value(
            payload,
            "username",
            "login",
            "user",
            "account_username",
        )
    )
    password = (
        _nested_case_insensitive_value(
            order,
            "password",
            "pass",
            "account_password",
        )
        or _nested_case_insensitive_value(
            payload,
            "password",
            "pass",
            "account_password",
        )
    )
    expiry_value = (
        _nested_case_insensitive_value(
            order,
            "valid_until",
            "expires_at",
            "expiry",
            "expiration",
        )
        or _nested_case_insensitive_value(
            payload,
            "valid_until",
            "expires_at",
            "expiry",
            "expiration",
        )
    )
    login_match = re.search(
        r"\bLogin\s*:\s*([^\s|,\r\n]+)\s*(?:\|\s*)?Password\s*:\s*([^\s|,\r\n]+)",
        message,
        re.IGNORECASE,
    )
    if login_match:
        username = username or login_match.group(1)
        password = password or login_match.group(2)
    expiry_match = re.search(
        r"\bValid until\s*:\s*([^\r\n]+)",
        message,
        re.IGNORECASE,
    )
    if expiry_match:
        expiry_value = expiry_value or expiry_match.group(1).strip()

    expires_at = None
    if expiry_value:
        expiry_value = re.sub(r"\s*\(UTC\)\s*$", "", expiry_value, flags=re.IGNORECASE)
        if expiry_value.endswith("Z"):
            expiry_value = f"{expiry_value[:-1]}+00:00"
        try:
            expires_at = datetime.fromisoformat(expiry_value)
        except ValueError:
            expires_at = None
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    return username, password, expires_at


def redact_rental_credentials(message):
    message = re.sub(
        r"\bLogin\s*:\s*[^\r\n]*",
        "Rental login details redacted.",
        message,
        flags=re.IGNORECASE,
    )
    return re.sub(
        r"\bPassword\s*:\s*[^\r\n]*",
        "Password details redacted.",
        message,
        flags=re.IGNORECASE,
    )


def place_flashx_order(supplier, offer_type, item_id, customer_email):
    api_key = supplier.get_api_credentials().strip()
    if not api_key:
        raise SupplierConnectionError("No API key is configured for this supplier.")

    parsed_url = urlsplit(supplier.api_base_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    try:
        item_id = int(item_id)
    except (TypeError, ValueError):
        raise SupplierConnectionError("The FlashX service ID is invalid.")

    base_url = supplier.api_base_url.rstrip("/")
    order_payload = {
        "type": offer_type,
        "item_id": item_id,
    }
    if offer_type != "rental" and customer_email:
        order_payload["for_email"] = customer_email
    payload = json.dumps(order_payload).encode("utf-8")
    request = Request(
        f"{base_url}/orders",
        data=payload,
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-API-Key": api_key,
        },
    )
    opener = build_opener(_NoRedirectHandler)
    try:
        with opener.open(request, timeout=20) as response:
            status_code = response.getcode()
            if not 200 <= status_code < 300:
                raise SupplierConnectionError(
                    f"Supplier endpoint returned HTTP {status_code}."
                )
            try:
                payload = json.loads(response.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise SupplierConnectionError(
                    "Supplier order endpoint did not return valid JSON."
                ) from error
    except HTTPError as error:
        try:
            error_payload = json.loads(error.read().decode("utf-8"))
            detail = (
                error_payload.get("message")
                or error_payload.get("detail")
                or error_payload.get("error")
            )
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            detail = None
        raise SupplierConnectionError(
            f"Supplier order failed with HTTP {error.code}"
            + (f": {detail}" if detail else ".")
        ) from error
    except URLError as error:
        raise SupplierConnectionError(
            f"Could not reach supplier endpoint: {error.reason}"
        ) from error
    except TimeoutError as error:
        raise SupplierConnectionError("Supplier order request timed out.") from error

    if not isinstance(payload, dict):
        raise SupplierConnectionError(
            "Supplier order endpoint returned an unexpected response."
        )

    order = payload.get("order")
    if not isinstance(order, dict):
        order = payload
    provider_reference = str(
        _nested_case_insensitive_value(
            order,
            "provider_reference",
            "order_id",
            "id",
            "reference",
        )
        or _nested_case_insensitive_value(
            payload,
            "provider_reference",
            "order_id",
            "id",
            "reference",
        )
    )
    raw_status = _nested_case_insensitive_value(
        order,
        "status",
    ) or _nested_case_insensitive_value(payload, "status")
    raw_status = raw_status.strip().lower()
    if raw_status in ("pending", "processing", "in_progress", "in progress"):
        status = "pending"
    elif raw_status in ("failed", "failure", "error", "rejected", "cancelled", "canceled"):
        status = "failed"
    elif raw_status in (
        "success",
        "successful",
        "complete",
        "completed",
        "done",
    ) or (
        offer_type == "rental"
        and raw_status == "replied"
    ):
        status = "success"
    else:
        status = "pending"
    message = (
        _nested_case_insensitive_value(order, "message", "reply", "detail")
        or _nested_case_insensitive_value(payload, "message", "reply", "detail")
    )
    rental_username = ""
    rental_password = ""
    rental_expires_at = None
    if offer_type == "rental":
        rental_message = "\n".join(
            _nested_message_values(order) + _nested_message_values(payload)
        )
        rental_username, rental_password, rental_expires_at = _rental_login_details(
            order,
            payload,
            rental_message,
        )
        if status == "success" and not (rental_username and rental_password):
            raise SupplierConnectionError(
                "FlashX confirmed the rental but did not return usable login details."
            )
    return FlashXOrderResult(
        provider_reference,
        status,
        message,
        rental_username,
        rental_password,
        rental_expires_at,
    )
