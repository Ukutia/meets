from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'

    def ready(self):
        from . import cobros  # noqa: F401  (registra las señales del cobro automático)
        from . import boletas  # noqa: F401  (emisión automática de boletas al quedar Pagado)
