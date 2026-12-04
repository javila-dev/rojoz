from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0012_paymentreceipt_condonacion_mora"),
    ]

    operations = [
        migrations.AlterField(
            model_name="treasuryreceiptrequeststate",
            name="status",
            field=models.CharField(
                choices=[
                    ("PENDING", "Pendiente"),
                    ("VALIDATED", "Validada"),
                    ("REQUIRES_MANUAL", "Requiere revisión manual"),
                    ("BLOCKED", "Bloqueada"),
                    ("REJECTED", "Rechazada"),
                    ("RECEIPT_CREATED", "Recibo creado"),
                ],
                default="PENDING",
                max_length=24,
                verbose_name="Estado",
            ),
        ),
    ]
