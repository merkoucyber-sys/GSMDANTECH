from django.db import migrations


def configure_flashx_supplier(apps, schema_editor):
    Supplier = apps.get_model("marketplace", "Supplier")
    SupplierOffer = apps.get_model("marketplace", "SupplierOffer")
    supplier = Supplier.objects.filter(
        name__iexact="FlashXPro",
        integration_type="rest",
    ).order_by("pk").first()
    if supplier is None:
        supplier = Supplier.objects.filter(
            name__iexact="FlashXPro",
        ).order_by("pk").first()
    if supplier is None:
        supplier = Supplier.objects.create(
            name="FlashXPro",
            integration_type="rest",
            api_base_url="https://api.flashxpro.com/api/v1",
        )

    fields = []
    if supplier.integration_type != "rest":
        supplier.integration_type = "rest"
        fields.append("integration_type")
    if not supplier.api_base_url:
        supplier.api_base_url = "https://api.flashxpro.com/api/v1"
        fields.append("api_base_url")
    if fields:
        supplier.save(update_fields=fields)

    seeded_offer_names = (
        "FlashXPro Tool - 24-hour rental",
        "FlashXPro Tool - 3-month activation",
        "FlashXPro Tool - 6-month activation",
        "FlashXPro Tool - 12-month activation",
    )
    for offer in SupplierOffer.objects.filter(name__in=seeded_offer_names):
        offer.supplier = supplier
        if offer.offer_type == "rental":
            offer.requires_registered_email = False
        offer.save(update_fields=["supplier", "requires_registered_email"])


class Migration(migrations.Migration):

    dependencies = [
        ("marketplace", "0019_toolproduct_official_website"),
    ]

    operations = [
        migrations.RunPython(configure_flashx_supplier, migrations.RunPython.noop),
    ]
