from django.db import migrations


def convert_clients_to_resellers(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    User.objects.using(schema_editor.connection.alias).filter(
        role="client",
    ).update(role="reseller")


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_user_default_reseller"),
    ]

    operations = [
        migrations.RunPython(
            convert_clients_to_resellers,
            migrations.RunPython.noop,
        ),
    ]
