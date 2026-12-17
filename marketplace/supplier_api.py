import json
from dataclasses import dataclass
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
    payload = json.dumps({
        "type": offer_type,
        "item_id": item_id,
        "for_email": customer_email,
    }).encode("utf-8")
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
        order.get("provider_reference")
        or order.get("order_id")
        or order.get("id")
        or order.get("reference")
        or payload.get("provider_reference")
        or payload.get("order_id")
        or payload.get("id")
        or payload.get("reference")
        or ""
    )
    raw_status = str(
        order.get("status")
        or payload.get("status")
        or ""
    ).strip().lower()
    if raw_status in ("pending", "processing", "in_progress", "in progress"):
        status = "pending"
    elif raw_status in ("failed", "failure", "error", "rejected", "cancelled", "canceled"):
        status = "failed"
    elif raw_status in ("success", "successful", "complete", "completed", "done"):
        status = "success"
    else:
        status = "pending"
    message = str(
        order.get("message")
        or payload.get("message")
        or payload.get("detail")
        or ""
    )
    return FlashXOrderResult(provider_reference, status, message)
