import base64
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SupplierConnectionError(Exception):
    pass


@dataclass(frozen=True)
class SupplierOrderResult:
    provider_reference: str
    status: str
    message: str = ""
    login_username: str = ""
    login_password: str = ""
    login_expires_at: datetime | None = None

    @property
    def rental_username(self):
        return self.login_username

    @property
    def rental_password(self):
        return self.login_password

    @property
    def rental_expires_at(self):
        return self.login_expires_at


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


def dhru_success_items(payload, action):
    if not isinstance(payload, dict):
        raise SupplierConnectionError(
            f"Dhru Fusion {action} endpoint returned an unexpected response."
        )
    response = payload.get("SUCCESS")
    if isinstance(response, dict):
        return [response]
    if isinstance(response, list) and response:
        return response
    raise SupplierConnectionError(
        f"Dhru Fusion {action} endpoint did not confirm the request."
    )


def _dhru_error_message(error):
    entries = error if isinstance(error, list) else [error]
    messages = []
    for entry in entries:
        if isinstance(entry, dict):
            message = entry.get("MESSAGE") or entry.get("message")
        else:
            message = entry
        if message:
            messages.append(str(message).strip())
    return "; ".join(messages) or "Dhru Fusion rejected the request."


def _request_dhru_fusion(supplier, action, parameters=None):
    api_key = supplier.get_api_credentials().strip()
    username = supplier.api_username.strip()
    parsed_url = urlsplit(supplier.api_base_url)
    if not api_key:
        raise SupplierConnectionError("No API key is configured for this supplier.")
    if not username:
        raise SupplierConnectionError(
            "No Dhru Fusion username or account email is configured."
        )
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    fields = {
        "username": username,
        "apiaccesskey": api_key,
        "action": action,
    }
    if parameters is not None:
        encoded_parameters = base64.b64encode(
            json.dumps(parameters).encode("utf-8")
        ).decode("ascii")
        fields["parameters"] = encoded_parameters
    request = Request(
        supplier.api_base_url,
        data=urlencode(fields).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    opener = build_opener(_NoRedirectHandler)
    try:
        with opener.open(request, timeout=20) as response:
            if not 200 <= response.getcode() < 300:
                raise SupplierConnectionError(
                    f"Dhru Fusion endpoint returned HTTP {response.getcode()}."
                )
            try:
                payload = json.loads(response.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise SupplierConnectionError(
                    "Dhru Fusion endpoint did not return valid JSON."
                ) from error
    except HTTPError as error:
        if error.code == 403:
            try:
                error_payload = json.loads(error.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                error_payload = None
            if (
                isinstance(error_payload, dict)
                and error_payload.get("cloudflare_error") is True
                and error_payload.get("error_code") == 1010
            ):
                ray_id = str(
                    error_payload.get("ray_id")
                    or error_payload.get("instance")
                    or ""
                ).strip()
                message = (
                    "Cloudflare blocked this server request "
                    "(Error 1010: browser_signature_banned). This is not a "
                    "Dhru API-key, balance, or customer-email error. Ask "
                    "PureUnlockerPro to allow server-to-server requests to "
                    "distributor-api.html."
                )
                if ray_id:
                    message += f" Cloudflare Ray ID: {ray_id}."
                raise SupplierConnectionError(message) from error
            raise SupplierConnectionError(
                "Dhru Fusion rejected the request with HTTP 403. "
                "Verify the Live API key, account email, distributor API URL, "
                "and whether the account or server IP is allowed."
            ) from error
        raise SupplierConnectionError(
            f"Dhru Fusion endpoint returned HTTP {error.code}."
        ) from error
    except URLError as error:
        raise SupplierConnectionError(
            f"Could not reach Dhru Fusion endpoint: {error.reason}"
        ) from error
    except TimeoutError as error:
        raise SupplierConnectionError("Dhru Fusion request timed out.") from error

    if not isinstance(payload, dict):
        raise SupplierConnectionError(
            f"Dhru Fusion {action} endpoint returned an unexpected response."
        )
    if payload.get("ERROR"):
        message = _dhru_error_message(payload["ERROR"])
        if api_key in message:
            message = message.replace(api_key, "[redacted]")
        raise SupplierConnectionError(message)
    return payload


def _dhru_account_info(supplier):
    payload = _request_dhru_fusion(supplier, "accountinfo")
    response = dhru_success_items(payload, "accountinfo")[0]
    account_info = response.get("AccoutInfo") or response.get("AccountInfo")
    if not isinstance(account_info, dict):
        raise SupplierConnectionError(
            "Dhru Fusion accountinfo response did not include account details."
        )
    credit = next(
        (
            value
            for key, value in account_info.items()
            if str(key).casefold() in ("credit", "credits", "balance")
        ),
        None,
    )
    try:
        balance = Decimal(str(credit))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise SupplierConnectionError(
            "Dhru Fusion accountinfo response did not include a numeric credit balance."
        ) from error
    if not balance.is_finite():
        raise SupplierConnectionError(
            "Dhru Fusion accountinfo response returned an invalid credit balance."
        )
    return balance


def fetch_dhru_fusion_balance(supplier):
    return _dhru_account_info(supplier)


def fetch_dhru_fusion_catalog(supplier):
    return _request_dhru_fusion(supplier, "imeiservicelist")


def test_dhru_fusion_connection(supplier):
    _dhru_account_info(supplier)
    dhru_success_items(fetch_dhru_fusion_catalog(supplier), "imeiservicelist")


def fetch_supplier_balance(supplier):
    if supplier.integration_type == "dhru_fusion":
        return fetch_dhru_fusion_balance(supplier)
    return fetch_flashx_balance(supplier)


def test_supplier_connection(supplier):
    if supplier.integration_type == "dhru_fusion":
        return test_dhru_fusion_connection(supplier)
    return test_flashx_connection(supplier)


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
            if str(key).casefold() in (
                "message",
                "reply",
                "detail",
                "admin_message",
            ):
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
            "rental_username",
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
            "rental_password",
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
            "rental_login_expires_at",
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


def _json_path_value(payload, path):
    if not isinstance(path, str) or not path:
        return None
    if path.startswith("/"):
        parts = [
            part.replace("~1", "/").replace("~0", "~")
            for part in path[1:].split("/")
        ]
    else:
        parts = path.removeprefix("$.").split(".")
    value = payload
    for part in parts:
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit():
            index = int(part)
            value = value[index] if index < len(value) else None
        else:
            return None
    return value


def _render_api_template(value, variables):
    if isinstance(value, dict):
        return {
            key: _render_api_template(item, variables)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_render_api_template(item, variables) for item in value]
    if not isinstance(value, str):
        return value

    exact = re.fullmatch(r"\{\{([a-z_]+)\}\}", value)
    if exact:
        name = exact.group(1)
        if name not in variables:
            raise SupplierConnectionError(
                f"Unknown supplier request template variable: {name}."
            )
        return variables[name]

    def replace(match):
        name = match.group(1)
        if name not in variables:
            raise SupplierConnectionError(
                f"Unknown supplier request template variable: {name}."
            )
        return str(variables[name])

    return re.sub(r"\{\{([a-z_]+)\}\}", replace, value)


def _configured_rest_request(supplier, operation, variables):
    api_config = supplier.api_config
    base_url = supplier.api_base_url.rstrip("/")
    parsed_url = urlsplit(base_url)
    if (
        parsed_url.scheme != "https"
        or not parsed_url.netloc
        or parsed_url.username
        or parsed_url.password
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    request_variables = {
        **variables,
        "api_credential": supplier.get_api_credentials(),
        "api_username": supplier.api_username,
    }
    path = operation["path"]

    def replace_path_variable(match):
        name = match.group(1)
        if name not in variables:
            raise SupplierConnectionError(
                f"Unknown supplier request template variable: {name}."
            )
        return quote(str(variables[name]), safe="")

    path = re.sub(r"\{\{([a-z_]+)\}\}", replace_path_variable, path)
    url = f"{base_url}{path}"
    method = operation["method"].upper()
    headers = {"Accept": "application/json"}
    for name, value in operation.get("headers", {}).items():
        header_value = str(_render_api_template(value, request_variables))
        if "\r" in header_value or "\n" in header_value:
            raise SupplierConnectionError(
                "Supplier request configuration produced an invalid header."
            )
        headers[name] = header_value

    auth = api_config["auth"]
    credentials = request_variables["api_credential"]
    auth_type = auth["type"]
    if auth_type == "api_key_header":
        if "\r" in credentials or "\n" in credentials:
            raise SupplierConnectionError(
                "Supplier API credentials contain invalid header characters."
            )
        headers[auth["header"]] = credentials
    elif auth_type == "bearer":
        if "\r" in credentials or "\n" in credentials:
            raise SupplierConnectionError(
                "Supplier API credentials contain invalid header characters."
            )
        headers["Authorization"] = f"Bearer {credentials}"
    elif auth_type == "basic":
        if "\r" in supplier.api_username or "\n" in supplier.api_username:
            raise SupplierConnectionError(
                "Supplier username contains invalid authentication characters."
            )
        encoded = base64.b64encode(
            f"{supplier.api_username}:{credentials}".encode("utf-8")
        ).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"

    body = operation.get("body")
    request_data = None
    if body is not None:
        request_data = json.dumps(
            _render_api_template(body, request_variables),
        ).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = Request(
        url,
        data=request_data,
        method=method,
        headers=headers,
    )
    opener = build_opener(_NoRedirectHandler)
    try:
        with opener.open(request, timeout=20) as response:
            if not 200 <= response.getcode() < 300:
                raise SupplierConnectionError(
                    f"Supplier endpoint returned HTTP {response.getcode()}."
                )
            try:
                payload = json.loads(response.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise SupplierConnectionError(
                    "Supplier endpoint did not return valid JSON."
                ) from error
    except HTTPError as error:
        raise SupplierConnectionError(
            f"Supplier endpoint returned HTTP {error.code}."
        ) from error
    except URLError as error:
        raise SupplierConnectionError(
            f"Could not reach supplier endpoint: {error.reason}"
        ) from error
    except TimeoutError as error:
        raise SupplierConnectionError("Supplier endpoint timed out.") from error

    if not isinstance(payload, (dict, list)):
        raise SupplierConnectionError(
            "Supplier endpoint returned an unexpected response."
        )
    return payload


def _configured_status_result(
    supplier,
    payload,
    provider_reference="",
    fields=None,
    allow_missing_status=False,
):
    status_config = supplier.api_config["status"]
    fields = fields or status_config["fields"]
    if not isinstance(fields, dict):
        raise SupplierConnectionError(
            "Supplier response field configuration is invalid."
        )
    status_path = fields.get("status", "")
    raw_status = _json_path_value(payload, status_path)
    if raw_status in (None, "") or isinstance(raw_status, (dict, list)):
        if allow_missing_status:
            raw_status = ""
        else:
            raise SupplierConnectionError(
                "Supplier response did not include the configured status field."
            )
    if raw_status:
        raw_status = str(raw_status).strip().casefold()
    status = "pending"
    status_values = status_config.get("status_values", {})
    for result_status in ("success", "failed", "pending"):
        configured_values = status_values.get(result_status)
        if configured_values is None:
            configured_values = {
                "success": ("success", "successful", "complete", "completed", "done", "replied"),
                "failed": ("failed", "failure", "error", "rejected", "cancelled", "canceled"),
                "pending": ("pending", "processing", "in_progress", "in progress"),
            }[result_status]
        if raw_status and raw_status in {
            str(value).strip().casefold()
            for value in configured_values
        }:
            status = result_status
            break

    reference_path = fields.get("provider_reference", "")
    if not isinstance(reference_path, str):
        raise SupplierConnectionError(
            "Supplier response field configuration is invalid."
        )
    response_reference = _json_path_value(
        payload,
        reference_path,
    )
    message_value = _json_path_value(payload, fields.get("message", ""))
    username_value = _json_path_value(payload, fields.get("username", ""))
    password_value = _json_path_value(payload, fields.get("password", ""))
    expiry_value = _json_path_value(payload, fields.get("expires_at", ""))
    message = str(message_value).strip() if message_value is not None else ""
    username = str(username_value).strip() if username_value is not None else ""
    password = str(password_value).strip() if password_value is not None else ""
    if not (username and password) and message:
        username, password, _ = _rental_login_details({}, {}, message)

    expires_at = None
    if expiry_value:
        expiry_text = re.sub(
            r"\s*\(UTC\)\s*$",
            "",
            str(expiry_value).strip(),
            flags=re.IGNORECASE,
        )
        if expiry_text.endswith("Z"):
            expiry_text = f"{expiry_text[:-1]}+00:00"
        try:
            expires_at = datetime.fromisoformat(expiry_text)
        except ValueError:
            expires_at = None
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is None and message:
        _, _, expires_at = _rental_login_details({}, {}, message)

    return SupplierOrderResult(
        provider_reference=(
            str(response_reference).strip()
            if response_reference not in (None, "")
            else provider_reference
        ),
        status=status,
        message=message,
        login_username=username,
        login_password=password,
        login_expires_at=expires_at,
    )


def place_configured_rest_order(
    supplier,
    offer_type,
    item_id,
    customer_email,
    client_reference,
):
    variables = {
        "service_id": str(item_id),
        "offer_type": offer_type,
        "customer_email": customer_email,
        "client_reference": client_reference,
    }
    payload = _configured_rest_request(
        supplier,
        supplier.api_config["submit"],
        variables,
    )
    result = _configured_status_result(
        supplier,
        payload,
        fields=supplier.api_config["submit"].get(
            "fields",
            supplier.api_config["status"]["fields"],
        ),
        allow_missing_status=True,
    )
    if result.status == "pending" and not result.provider_reference:
        raise SupplierConnectionError(
            "Supplier accepted the order without returning its order reference."
        )
    return result


def check_configured_rest_order(supplier, order):
    variables = {
        "service_id": order.offer.service_id,
        "offer_type": order.offer.offer_type,
        "customer_email": order.transaction.customer_email,
        "client_reference": order.transaction.reference,
        "provider_reference": order.provider_reference,
    }
    payload = _configured_rest_request(
        supplier,
        supplier.api_config["status"],
        variables,
    )
    return _configured_status_result(
        supplier,
        payload,
        order.provider_reference,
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

    return _flashx_order_result(payload, offer_type)


def _flashx_order_result(payload, offer_type, provider_reference=""):
    order = payload.get("order") if isinstance(payload, dict) else None
    if not isinstance(order, dict):
        order = payload
    response_reference = (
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
    provider_reference = str(response_reference or provider_reference)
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
        _nested_case_insensitive_value(
            order,
            "message",
            "reply",
            "detail",
            "admin_message",
        )
        or _nested_case_insensitive_value(
            payload,
            "message",
            "reply",
            "detail",
            "admin_message",
        )
    )
    login_username = ""
    login_password = ""
    login_expires_at = None
    if offer_type == "rental":
        rental_message = "\n".join(
            _nested_message_values(order) + _nested_message_values(payload)
        )
        login_username, login_password, login_expires_at = _rental_login_details(
            order,
            payload,
            rental_message,
        )
        if status == "success" and not (login_username and login_password):
            raise SupplierConnectionError(
                "FlashX confirmed the rental but did not return usable login details."
            )
    return SupplierOrderResult(
        provider_reference,
        status,
        message,
        login_username,
        login_password,
        login_expires_at,
    )


def _find_flashx_order(payload, provider_reference):
    reference_names = {
        "id",
        "order_id",
        "order_reference",
        "provider_reference",
        "reference",
    }

    def find(value):
        if isinstance(value, dict):
            for name, candidate in value.items():
                if (
                    str(name).casefold() in reference_names
                    and candidate not in (None, "")
                    and str(candidate).strip() == provider_reference
                ):
                    return value
            for child in value.values():
                match = find(child)
                if match is not None:
                    return match
        elif isinstance(value, list):
            for child in value:
                match = find(child)
                if match is not None:
                    return match
        return None

    return find(payload)


def check_flashx_order(supplier, order):
    api_key = supplier.get_api_credentials().strip()
    if not api_key:
        raise SupplierConnectionError("No API key is configured for this supplier.")

    parsed_url = urlsplit(supplier.api_base_url)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SupplierConnectionError("Supplier API URL must use HTTPS.")

    request = Request(
        f"{supplier.api_base_url.rstrip('/')}/orders",
        headers={
            "Accept": "application/json",
            "X-API-Key": api_key,
        },
    )
    opener = build_opener(_NoRedirectHandler)
    try:
        with opener.open(request, timeout=20) as response:
            if not 200 <= response.getcode() < 300:
                raise SupplierConnectionError(
                    f"Supplier endpoint returned HTTP {response.getcode()}."
                )
            try:
                payload = json.loads(response.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise SupplierConnectionError(
                    "Supplier order list endpoint did not return valid JSON."
                ) from error
    except HTTPError as error:
        raise SupplierConnectionError(
            f"Supplier order list endpoint returned HTTP {error.code}."
        ) from error
    except URLError as error:
        raise SupplierConnectionError(
            f"Could not reach supplier endpoint: {error.reason}"
        ) from error
    except TimeoutError as error:
        raise SupplierConnectionError("Supplier order list request timed out.") from error

    if not isinstance(payload, (dict, list)):
        raise SupplierConnectionError(
            "Supplier order list endpoint returned an unexpected response."
        )

    provider_reference = str(order.provider_reference).strip()
    matching_order = _find_flashx_order(payload, provider_reference)
    if matching_order is None:
        return SupplierOrderResult(provider_reference, "pending")
    return _flashx_order_result(
        matching_order,
        order.offer.offer_type,
        provider_reference,
    )


def _dhru_response_field(response, *names):
    if not isinstance(response, dict):
        return ""
    for key, value in response.items():
        if str(key).casefold() in {name.casefold() for name in names}:
            return str(value).strip() if value is not None else ""
    return ""


def _dhru_license_credentials(code, customer_email):
    def line_value(label):
        match = re.search(
            rf"^\s*{label}\s*:\s*(.*?)\s*$",
            code,
            re.IGNORECASE | re.MULTILINE,
        )
        return match.group(1).strip() if match else ""

    username = line_value("Email") or customer_email
    password = line_value("Password")
    expiry_value = line_value("Expires")
    expiry_value = re.sub(r"\s*UTC\s*$", "", expiry_value, flags=re.IGNORECASE)
    expires_at = None
    if expiry_value:
        try:
            expires_at = datetime.fromisoformat(expiry_value)
        except ValueError:
            expires_at = None
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    return username, password, expires_at


def place_dhru_fusion_order(supplier, item_id, customer_email):
    try:
        service_id = int(item_id)
    except (TypeError, ValueError) as error:
        raise SupplierConnectionError(
            "The Dhru Fusion service ID is invalid."
        ) from error
    if not customer_email:
        raise SupplierConnectionError(
            "A PureUnlockerPro account email is required for this license."
        )

    custom_fields = base64.b64encode(
        json.dumps({"Email": customer_email}).encode("utf-8")
    ).decode("ascii")
    placed_payload = _request_dhru_fusion(
        supplier,
        "placeimeiorder",
        {"ID": service_id, "customfield": custom_fields},
    )
    placed = dhru_success_items(placed_payload, "placeimeiorder")[0]
    provider_reference = _dhru_response_field(
        placed,
        "REFERENCEID",
        "reference",
        "order_id",
    )
    if not provider_reference:
        raise SupplierConnectionError(
            "Dhru Fusion accepted the order without returning a reference ID."
        )

    try:
        order_id = int(provider_reference)
    except ValueError as error:
        raise SupplierConnectionError(
            "Dhru Fusion returned an invalid order reference ID."
        ) from error
    order_payload = _request_dhru_fusion(
        supplier,
        "getimeiorder",
        {"ID": order_id},
    )
    order = dhru_success_items(order_payload, "getimeiorder")[0]
    raw_status = _dhru_response_field(order, "STATUS")
    code = _dhru_response_field(order, "CODE")
    if raw_status == "4":
        username, password, expires_at = _dhru_license_credentials(
            code,
            customer_email,
        )
        if not password:
            raise SupplierConnectionError(
                "Dhru Fusion confirmed the license but returned no login password."
            )
        return SupplierOrderResult(
            provider_reference=provider_reference,
            status="success",
            message="License delivered successfully.",
            login_username=username,
            login_password=password,
            login_expires_at=expires_at,
        )
    if raw_status == "3":
        return SupplierOrderResult(
            provider_reference=provider_reference,
            status="failed",
            message="Dhru Fusion rejected the license order and refunded the supplier charge.",


         )
    return SupplierOrderResult(
        provider_reference=provider_reference,
        status="pending",
        message=f"Dhru Fusion order status {raw_status or 'unknown'} is awaiting confirmation.",
    )
