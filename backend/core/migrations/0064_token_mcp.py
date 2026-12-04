import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0063_factura_declarada'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='TokenMCP',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('nombre', models.CharField(help_text="Para qué es, p. ej. 'Claude de Benjamín'", max_length=100)),
                ('prefijo', models.CharField(max_length=12)),
                ('huella', models.CharField(max_length=64, unique=True)),
                ('activo', models.BooleanField(default=True)),
                ('expira', models.DateTimeField(blank=True, null=True)),
                ('ultimo_uso', models.DateTimeField(blank=True, null=True)),
                ('creado', models.DateTimeField(auto_now_add=True)),
                ('usuario', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='tokens_mcp', to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-creado']},
        ),
        migrations.CreateModel(
            name='RegistroMCP',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('herramienta', models.CharField(max_length=60)),
                ('argumentos', models.JSONField(blank=True, default=dict)),
                ('ok', models.BooleanField(default=True)),
                ('error', models.CharField(blank=True, default='', max_length=255)),
                ('duracion_ms', models.PositiveIntegerField(default=0)),
                ('fecha', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('token', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='registros', to='core.tokenmcp')),
            ],
            options={'ordering': ['-fecha', '-id']},
        ),
    ]
