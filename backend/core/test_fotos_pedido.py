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

    def test_foto_se_guarda_en_bd_y_se_sirve(self):
        from .models import ArchivoGuardado
        r = self.client.post(f'/api/pedidos/{self.pedido.id}/fotos/', {'imagenes': [_img()]}, format='multipart')
        url = r.data['fotos'][0]['url']
        self.assertTrue(url.startswith('/media/fotos_pedidos/'))
        self.assertEqual(ArchivoGuardado.objects.count(), 1)
        self.client.force_authenticate(None)  # las <img> no mandan token
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'image/jpeg')
        self.client.force_authenticate(User.objects.get(username='u'))
        self.client.delete(f"/api/pedidos/fotos/{r.data['fotos'][0]['id']}/")
        self.assertEqual(ArchivoGuardado.objects.count(), 0)
