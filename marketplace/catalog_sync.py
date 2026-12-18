import re
from decimal import Decimal

from django.db import transaction

from .models import Supplier, SupplierOffer, ToolProduct
from .supplier_api import SupplierConnectionError, fetch_flashx_catalog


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
    "activation": SupplierOffer.OfferType.ACTIVATION,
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


def _catalog_rows(payload):
    if isinstance(payload, list):
        if payload and all(isinstance(item, dict) for item in payload):
            return payload
        for item in payload:
            try:
                return _catalog_rows(item)
            except SupplierConnectionError:
                continue
    elif isinstance(payload, dict):
        if all(_read_field(payload, _FIELD_NAMES[key]) for key in ("service_id", "offer_type", "name", "duration")):
            return [payload]
        for key in _ENVELOPE_KEYS:
            if key in payload:
                try:
                    return _catalog_rows(payload[key])
                except SupplierConnectionError:
                    continue
    raise SupplierConnectionError(
        "FlashX catalog did not contain a service list with ID, type, name, and duration."
    )


def _normalize_service(item):
    service_id = _read_field(item, _FIELD_NAMES["service_id"])
    raw_type = _read_field(item, _FIELD_NAMES["offer_type"]).casefold()
    name = _read_field(item, _FIELD_NAMES["name"])
    duration = _read_field(item, _FIELD_NAMES["duration"])
    if not all((service_id, raw_type, name, duration)):
        raise SupplierConnectionError(
            "A FlashX catalog service is missing its ID, type, name, or duration."
        )

    offer_type = _OFFER_TYPES.get(raw_type)
    if offer_type is None:
        raise SupplierConnectionError(
            f"FlashX catalog contains unsupported service type: {raw_type}."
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


def sync_flashx_catalog(supplier):
    if supplier.integration_type != Supplier.IntegrationType.REST:
        raise SupplierConnectionError("Only REST API suppliers can sync a catalog.")
    payload = fetch_flashx_catalog(supplier)
    services = [_normalize_service(item) for item in _catalog_rows(payload)]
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
    return created_count, updated_count
