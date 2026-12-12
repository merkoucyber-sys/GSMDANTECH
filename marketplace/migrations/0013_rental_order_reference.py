from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("marketplace", "0012_alter_toolproduct_rental_duration_unit"),
    ]

    operations = [
        migrations.AddField(
            model_name="rental",
            name="order_reference",
            field=models.CharField(blank=True, default="", max_length=64),
            preserve_default=False,
        ),
    ]
