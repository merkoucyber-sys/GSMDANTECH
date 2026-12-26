from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0004_user_display_currency"),
    ]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="role",
            field=models.CharField(
                choices=[
                    ("client", "Client"),
                    ("reseller", "Reseller"),
                    ("staff", "Staff"),
                    ("admin", "Admin"),
                ],
                default="reseller",
                max_length=10,
            ),
        ),
    ]
