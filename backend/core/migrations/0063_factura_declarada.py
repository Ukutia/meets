from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0062_emision_directa_sii'),
    ]

    operations = [
        migrations.AddField(
            model_name='factura',
            name='declarada',
            field=models.BooleanField(default=False, verbose_name='Declarada en el F29'),
        ),
    ]
