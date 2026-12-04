"""Administra los tokens del servidor MCP (core/mcp_server.py).

    python manage.py token_mcp crear <usuario> --nombre "Claude de Ana" [--dias 90]
    python manage.py token_mcp listar
    python manage.py token_mcp revocar <id>
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from core.mcp_server import crear_token
from core.models import TokenMCP


class Command(BaseCommand):
    help = 'Crea, lista o revoca tokens de acceso al servidor MCP de solo lectura.'

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest='accion', required=True)
        crear = sub.add_parser('crear')
        crear.add_argument('usuario')
        crear.add_argument('--nombre', required=True)
        crear.add_argument('--dias', type=int, default=None, help='Días de vigencia (sin valor: no vence)')
        sub.add_parser('listar')
        revocar = sub.add_parser('revocar')
        revocar.add_argument('id', type=int)

    def handle(self, *args, **opts):
        getattr(self, f"_{opts['accion']}")(opts)

    def _crear(self, opts):
        usuario = get_user_model().objects.filter(username=opts['usuario']).first()
        if usuario is None:
            raise CommandError(f"No existe el usuario {opts['usuario']!r}.")
        if not usuario.is_staff and getattr(usuario, 'vendedor_profile', None) is None:
            raise CommandError('El usuario no es admin ni vendedor: el servidor MCP lo rechazaría.')
        obj, token = crear_token(usuario, opts['nombre'], opts['dias'])
        alcance = 'todo (admin)' if usuario.is_staff else f'solo sus clientes y pedidos ({usuario.vendedor_profile})'
        self.stdout.write(self.style.SUCCESS(f'Token #{obj.pk} creado para {usuario} — ve {alcance}.'))
        self.stdout.write('Cópialo ahora, no se vuelve a mostrar:\n')
        self.stdout.write(token)

    def _listar(self, opts):
        for t in TokenMCP.objects.select_related('usuario'):
            estado = 'activo' if t.activo else 'revocado'
            self.stdout.write(f'#{t.pk}  {t.prefijo}…  {t.usuario}  {t.nombre!r}  {estado}  '
                              f'vence={t.expira or "-"}  último uso={t.ultimo_uso or "-"}')

    def _revocar(self, opts):
        if not TokenMCP.objects.filter(pk=opts['id']).update(activo=False):
            raise CommandError(f"No existe el token #{opts['id']}.")
        self.stdout.write(self.style.SUCCESS(f"Token #{opts['id']} revocado."))
