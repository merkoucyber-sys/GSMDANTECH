from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("wallet", "0007_transaction_customer_email"),
    ]

    operations = [
        migrations.AlterField(
            model_name="transaction",
            name="transaction_type",
            field=models.CharField(
                choices=[
                    ("deposit", "Deposit"),
                    ("withdrawal", "Withdrawal"),
                    ("rental", "Rental payment"),
                    ("credits", "Tool credits"),
                    ("activation", "Supplier activation"),
                    ("refund", "Refund"),
                    ("sale_income", "Sale income"),
                ],
                max_length=20,
            ),
        ),
    ]
