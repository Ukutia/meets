"""Reintenta las boletas automáticas que fallaron o quedaron colgadas.

Pensado para un cron (p. ej. cada 15 minutos en Railway):
    python manage.py emitir_boletas_pendientes
"""
from django.core.management.base import BaseCommand

from core import boletas


class Command(BaseCommand):
    help = 'Emite las boletas automáticas pendientes o con error (hasta MAX_INTENTOS por pedido).'

    def add_arguments(self, parser):
        parser.add_argument('--max-intentos', type=int, default=boletas.MAX_INTENTOS)

    def handle(self, *args, **opts):
        if not boletas.automatica_habilitada():
            self.stdout.write('Emisión automática apagada (falta OPENFACTURA_API_KEY o BOLETAS_AUTOMATICAS no es 1).')
            return
        resultado = boletas.reintentar_pendientes(opts['max_intentos'])
        self.stdout.write(', '.join(f'{k or "liberadas"}: {v}' for k, v in resultado.items()) or 'Nada pendiente.')
