from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_user_role"),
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
                default="client",
                max_length=10,
            ),
        ),
    ]
