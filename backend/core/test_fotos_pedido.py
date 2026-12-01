import tempfile
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from PIL import Image
from rest_framework.test import APITestCase

from .models import Cliente, Pedido


def _img(nombre='pesa.jpg'):
    b = BytesIO()
    Image.new('RGB', (4, 4), 'white').save(b, 'JPEG')
    return SimpleUploadedFile(nombre, b.getvalue(), content_type='image/jpeg')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class FotosPedidoTests(APITestCase):
    def setUp(self):
        self.client.force_authenticate(User.objects.create_user('u', password='x'))
        c = Cliente.objects.create(nombre='C')
        self.pedido = Pedido.objects.create(cliente=c)

    def test_subir_varias_y_eliminar(self):
        r = self.client.post(f'/api/pedidos/{self.pedido.id}/fotos/', {'imagenes': [_img('a.jpg'), _img('b.jpg')]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(len(r.data['fotos']), 2)
        r = self.client.delete(f"/api/pedidos/fotos/{r.data['fotos'][0]['id']}/")
        self.assertEqual(len(r.data['fotos']), 1)

    def test_rechaza_no_imagen(self):
        f = SimpleUploadedFile('x.txt', b'hola', content_type='text/plain')
        r = self.client.post(f'/api/pedidos/{self.pedido.id}/fotos/', {'imagenes': [f]}, format='multipart')
        self.assertEqual(r.status_code, 400)
