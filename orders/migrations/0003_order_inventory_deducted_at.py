from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0002_order_payment_method"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="inventory_deducted_at",
            field=models.DateTimeField(
                blank=True,
                help_text="Timestamp when variant stock was decremented after payment.",
                null=True,
                verbose_name="Inventory Deducted At",
            ),
        ),
    ]
