"""Storage de Django que guarda los archivos subidos en la base de datos.

En Railway el disco del contenedor es efímero: todo lo que se guardaba en
MEDIA_ROOT desaparecía en el siguiente deploy (los comprobantes daban 404).
Guardándolos en Postgres sobreviven a los deploys y entran en los respaldos.
"""
import mimetypes
import os

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible


def _normalizar(name):
    return name.replace(chr(92), '/').lstrip('/')


@deconstructible
class BaseDatosStorage(Storage):
    def _modelo(self):
        from .models import ArchivoGuardado
        return ArchivoGuardado

    def _open(self, name, mode='rb'):
        name = _normalizar(name)
        fila = self._modelo().objects.filter(nombre=name).only('contenido').first()
        if fila is not None:
            return ContentFile(bytes(fila.contenido), name=name)
        # Archivos antiguos que siguen en disco (entorno local).
        return open(os.path.join(settings.MEDIA_ROOT, name), mode)

    def _save(self, name, content):
        name = _normalizar(name)
        if hasattr(content, 'seek'):
            content.seek(0)
        datos = content.read()
        if isinstance(datos, str):
            datos = datos.encode()
        tipo = getattr(content, 'content_type', None) or mimetypes.guess_type(name)[0] or ''
        self._modelo().objects.create(nombre=name, contenido=datos, tipo=tipo, tamano=len(datos))
        return name

    def exists(self, name):
        return self._modelo().objects.filter(nombre=_normalizar(name)).exists()

    def delete(self, name):
        if name:
            self._modelo().objects.filter(nombre=_normalizar(name)).delete()

    def size(self, name):
        fila = self._modelo().objects.filter(nombre=_normalizar(name)).values('tamano').first()
        return fila['tamano'] if fila else 0

    def url(self, name):
        return settings.MEDIA_URL + _normalizar(name)
