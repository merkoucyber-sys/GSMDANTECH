import re
from decimal import Decimal

from django.db import transaction

from .models import Supplier, SupplierOffer, ToolProduct
from .supplier_api import (
    SupplierConnectionError,
    dhru_success_items,
    fetch_dhru_fusion_catalog,
    fetch_flashx_catalog,
)


_FIELD_NAMES = {
    "service_id": ("service_id", "serviceId", "item_id", "id", "Service ID"),
    "offer_type": ("type", "service_type", "serviceType", "Type"),
    "name": ("service_name", "serviceName", "name", "title", "Service Name"),
    "duration": ("duration", "term", "validity", "Duration"),
    "description": ("description", "details", "Description"),
}
_ENVELOPE_KEYS = ("data", "services", "catalog", "items", "products", "result")
_OFFER_TYPES = {
    "rent": SupplierOffer.OfferType.RENTAL,
    "rental": SupplierOffer.OfferType.RENTAL,
    "rentals": SupplierOffer.OfferType.RENTAL,
    "activation": SupplierOffer.OfferType.ACTIVATION,
    "activations": SupplierOffer.OfferType.ACTIVATION,
    "license": SupplierOffer.OfferType.LICENSE,
    "credits": SupplierOffer.OfferType.CREDITS,
    "credit": SupplierOffer.OfferType.CREDITS,
}


def _read_field(item, names):
    values = {str(key).casefold(): value for key, value in item.items()}
    for name in names:
        value = values.get(name.casefold())
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _catalog_rows(payload, inferred_type=None):
    rows = []
    if isinstance(payload, list):
        if payload and all(isinstance(item, dict) for item in payload):
            is_service_list = inferred_type is not None or any(
                _read_field(item, _FIELD_NAMES["service_id"])
                and _read_field(item, _FIELD_NAMES["name"])
                and _read_field(item, _FIELD_NAMES["offer_type"])
                for item in payload
            )
            if is_service_list:
                for item in payload:
                    if inferred_type and not _read_field(
                        item,
                        _FIELD_NAMES["offer_type"],
                    ):
                        item = {**item, "type": inferred_type}
                    rows.append(item)
                return rows
        for item in payload:
            try:
                rows.extend(_catalog_rows(item, inferred_type))
            except SupplierConnectionError:
                continue
    elif isinstance(payload, dict):
        if all(
            _read_field(payload, _FIELD_NAMES[key])
            for key in ("service_id", "name")
        ) and (
            _read_field(payload, _FIELD_NAMES["offer_type"])
            or inferred_type is not None
        ):
            if inferred_type and not _read_field(
                payload,
                _FIELD_NAMES["offer_type"],
            ):
                payload = {**payload, "type": inferred_type}
            return [payload]
        preferred_items = [
            (key, payload[key])
            for key in _ENVELOPE_KEYS
            if key in payload
        ]
        nested_items = [
            (key, value)
            for key, value in payload.items()
            if key not in _ENVELOPE_KEYS
        ]
        for key, value in preferred_items + nested_items:
            category_type = _OFFER_TYPES.get(str(key).casefold(), inferred_type)
            try:
                rows.extend(_catalog_rows(value, category_type))
            except SupplierConnectionError:
                continue
    if rows:
        return rows
    raise SupplierConnectionError(
        "FlashX catalog did not contain a service list with ID, type, and name."
    )


def _normalize_service(item):
    service_id = _read_field(item, _FIELD_NAMES["service_id"])
    raw_type = _read_field(item, _FIELD_NAMES["offer_type"]).casefold()
    name = _read_field(item, _FIELD_NAMES["name"])
    duration = _read_field(item, _FIELD_NAMES["duration"])
    period = _read_field(item, ("period", "duration_unit", "durationUnit"))
    if duration and period:
        duration = f"{duration} {period}"
    if not all((service_id, raw_type, name)):
        raise SupplierConnectionError(
            "A FlashX catalog service is missing its ID, type, or name."
        )

    offer_type = _OFFER_TYPES.get(raw_type)
    if offer_type is None:
        return None
    if not duration:
        raise SupplierConnectionError(
            "A supported FlashX catalog service is missing its duration."
        )
    description = _read_field(item, _FIELD_NAMES["description"])
    if not description:
        description = f"{name} {offer_type} for {duration}."
    return {
        "service_id": service_id,
        "offer_type": offer_type,
        "name": name,
        "duration": duration,
        "description": description[:255],
    }


def _dhru_catalog_rows(payload):
    services = []
    for result in dhru_success_items(payload, "imeiservicelist"):
        service_groups = result.get("LIST")
        if isinstance(service_groups, dict):
            service_groups = service_groups.values()
        elif not isinstance(service_groups, list):
            continue
        for group in service_groups:
            if not isinstance(group, dict):
                continue
            group_services = group.get("SERVICES")
            if isinstance(group_services, dict):
                entries = group_services.items()
            elif isinstance(group_services, list):
                entries = enumerate(group_services)
            else:
                continue
            for service_key, item in entries:
                if not isinstance(item, dict):
                    continue
                service_id = _read_field(item, ("SERVICEID",)) or str(service_key)
                raw_type = _read_field(item, ("SERVICETYPE",))
                name = _read_field(item, ("SERVICENAME",))
                duration_match = re.search(
                    r"\b(\d+)\s+(hours?|days?|months?|years?)\b",
                    name,
                    re.IGNORECASE,
                )
                duration = (
                    f"{duration_match.group(1)} {duration_match.group(2).lower()}"
                    if duration_match
                    else "License"
                )
                services.append({
                    "service_id": service_id,
                    "type": (
                        "activation"
                        if raw_type.casefold() == "server"
                        else raw_type or "activation"
                    ),
                    "name": name,
                    "duration": duration,
                    "description": (
                        "PureUnlockerPro account activation; login details are "
                        "delivered to your order history."
                    ),
                })
    if not services:
        raise SupplierConnectionError(
            "Dhru Fusion catalog did not contain any services."
        )
    return services


def _new_offer_name(supplier, service):
    duration_match = re.fullmatch(
        r"(\d+)\s+(hours?|days?|months?|credits?)",
        service["duration"],
        re.IGNORECASE,
    )
    duration_label = service["duration"]
    if duration_match:
        unit = duration_match.group(2).casefold().rstrip("s")
        duration_label = f"{duration_match.group(1)}-{unit}"
    base_name = f"{service['name']} - {duration_label} {service['offer_type']}"
    return base_name[:120]


def _available_offer_name(supplier, service, current_offer=None):
    base_name = _new_offer_name(supplier, service)
    conflicts = SupplierOffer.objects.filter(name=base_name)
    if current_offer:
        conflicts = conflicts.exclude(pk=current_offer.pk)
    if not conflicts.exists():
        return base_name

    supplier_name = f"{base_name[:80]} ({supplier.name})"[:120]
    conflicts = SupplierOffer.objects.filter(name=supplier_name)
    if current_offer:
        conflicts = conflicts.exclude(pk=current_offer.pk)
    if not conflicts.exists():
        return supplier_name
    return f"{supplier.name[:40]}-{supplier.pk}-{service['service_id']}"[:120]


def _sync_supplier_services(supplier, items):
    services = []
    skipped_services = []
    for item in items:
        try:
            service = _normalize_service(item)
        except SupplierConnectionError as error:
            label = (
                _read_field(item, _FIELD_NAMES["name"])
                or _read_field(item, _FIELD_NAMES["service_id"])
                or "Unknown service"
            )
            skipped_services.append(f"{label}: {error}")
            continue
        if service is None:
            label = (
                _read_field(item, _FIELD_NAMES["name"])
                or _read_field(item, _FIELD_NAMES["service_id"])
                or "Unknown service"
            )
            raw_type = _read_field(item, _FIELD_NAMES["offer_type"]).casefold()
            skipped_services.append(
                f"{label}: unsupported service type '{raw_type}'"
            )
        else:
            services.append(service)

    service_ids = [service["service_id"] for service in services]
    if len(service_ids) != len(set(service_ids)):
        raise SupplierConnectionError("FlashX catalog contains duplicate service IDs.")

    created_count = 0
    updated_count = 0
    with transaction.atomic():
        for service in services:
            offer = SupplierOffer.objects.filter(
                supplier=supplier,
                service_id=service["service_id"],
            ).first()
            if offer is None:
                offer = SupplierOffer.objects.filter(
                    supplier=supplier,
                    offer_type=service["offer_type"],
                    duration__iexact=service["duration"],
                    name__istartswith=f"{service['name']} -",
                ).first()
            if offer is None:
                offer = SupplierOffer(
                    supplier=supplier,
                    name=_available_offer_name(supplier, service),
                    offer_type=service["offer_type"],
                    duration=service["duration"],
                    description=service["description"],
                    service_id=service["service_id"],
                    price=Decimal("0.01"),
                    is_active=False,
                )
                offer.save()
                created_count += 1
                continue

            previous_service_id = offer.service_id
            offer.name = _available_offer_name(supplier, service, offer)
            offer.service_id = service["service_id"]
            offer.offer_type = service["offer_type"]
            offer.duration = service["duration"]
            offer.description = service["description"]
            offer.save(update_fields=(
                "service_id",
                "name",
                "offer_type",
                "duration",
                "description",
            ))
            if previous_service_id and previous_service_id != service["service_id"]:
                ToolProduct.objects.filter(
                    supplier=supplier,
                    supplier_product_code=previous_service_id,
                ).update(supplier_product_code=service["service_id"])
            updated_count += 1
    return created_count, updated_count, tuple(skipped_services)


def sync_flashx_catalog(supplier):
    if (
        supplier.integration_type != Supplier.IntegrationType.REST
        or supplier.api_config
    ):
        raise SupplierConnectionError("Only FlashX suppliers can sync this catalog.")
    return _sync_supplier_services(
        supplier,
        _catalog_rows(fetch_flashx_catalog(supplier)),
    )


def sync_supplier_catalog(supplier):
    if supplier.integration_type == Supplier.IntegrationType.REST:
        if supplier.api_config:
            raise SupplierConnectionError(
                "Catalog sync is not configured for custom REST suppliers."
            )
        return sync_flashx_catalog(supplier)
    if supplier.integration_type == Supplier.IntegrationType.DHRU_FUSION:
        return _sync_supplier_services(
            supplier,
            _dhru_catalog_rows(fetch_dhru_fusion_catalog(supplier)),
        )
    raise SupplierConnectionError(
        "Only API suppliers can synchronize a catalog."
    )
