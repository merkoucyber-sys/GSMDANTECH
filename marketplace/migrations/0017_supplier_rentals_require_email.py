from django.db import migrations


def require_email_for_supplier_rentals(apps, schema_editor):
    SupplierOffer = apps.get_model("marketplace", "SupplierOffer")
    SupplierOffer.objects.filter(offer_type="rental").update(
        requires_registered_email=True,
    )


def revert_supplier_rental_email_requirement(apps, schema_editor):
    SupplierOffer = apps.get_model("marketplace", "SupplierOffer")
    SupplierOffer.objects.filter(offer_type="rental").update(
        requires_registered_email=False,
    )


class Migration(migrations.Migration):

    dependencies = [
        ("marketplace", "0016_alter_supplieroffer_service_id"),
    ]

    operations = [
        migrations.RunPython(
            require_email_for_supplier_rentals,
            revert_supplier_rental_email_requirement,
        ),
    ]
