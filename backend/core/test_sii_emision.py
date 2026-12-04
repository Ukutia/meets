"""Emisión directa de boletas al SII: CAF, timbre, firma, envío y estado.
Todo offline: el CAF y el certificado se generan aquí y el SII se simula."""
import base64
import json
import os
import tempfile
from datetime import date
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import CAF, ConfiguracionContable, DocumentoTributario, Pedido
from .sii_dte import SIIError, caf, certificado, dte, envio, firma
from .test_cierre import CierreBase
from .test_sii_directo import CLAVE, PFX, SEMILLA_OK, TOKEN_OK

EMPRESA = '76795561-8'
ENTORNO = {'SII_CERT_PFX_B64': base64.b64encode(PFX).decode(), 'SII_CERT_PASSWORD': CLAVE,
           'SII_AMBIENTE': 'certificacion', 'SII_EMISION': '', 'BOLETAS_AUTOMATICAS': '0',
           'SII_ENVIO_BOLETA': 'rest'}


def generar_caf(rut=EMPRESA, tipo=39, desde=1, hasta=5, llave=None, otra_llave_publica=False):
    llave = llave or rsa.generate_private_key(public_exponent=3, key_size=1024)
    publica = (rsa.generate_private_key(public_exponent=3, key_size=1024) if otra_llave_publica else llave).public_key()
    n = publica.public_numbers()
    m = base64.b64encode(n.n.to_bytes(128, 'big')).decode()
    pem = llave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                              serialization.NoEncryption()).decode()
    # Indentado como lo entrega el SII.
    return f'''<?xml version="1.0" encoding="ISO-8859-1"?>
<AUTORIZACION>
  <CAF version="1.0">
    <DA>
      <RE>{rut}</RE>
      <RS>MEAT YOUR MATCH SPA</RS>
      <TD>{tipo}</TD>
      <RNG><D>{desde}</D><H>{hasta}</H></RNG>
      <FA>2026-11-20</FA>
      <RSAPK><M>{m}</M><E>Aw==</E></RSAPK>
      <IDK>100</IDK>
    </DA>
    <FRMA algoritmo="SHA1withRSA">ZmFsc2E=</FRMA>
  </CAF>
  <RSASK>{pem}</RSASK>
  <RSAPUBK>-</RSAPUBK>
</AUTORIZACION>
'''.encode('latin-1')


EMISOR = {'rut': EMPRESA, 'razon_social': 'MEAT YOUR MATCH SPA', 'giro': 'VENTA DE CARNES',
          'direccion': 'Calle Ñuñoa 1', 'comuna': 'Ñuñoa'}
DATOS = {'Encabezado': {'IdDoc': {'TipoDTE': 39, 'Folio': 0, 'FchEmis': '2026-12-03', 'IndServicio': 3},
                        'Emisor': {}, 'Receptor': {'RUTRecep': '12345678-5', 'RznSocRecep': 'José Peña & Cía 😀'},
                        'Totales': {'MntNeto': 20168, 'IVA': 3832, 'MntTotal': 24000}},
         'Detalle': [{'NroLinDet': 1, 'NmbItem': 'Lomo vetado (2 kg)', 'QtyItem': 1, 'PrcItem': 24000, 'MontoItem': 24000}]}


def con_entorno(test):
    p = mock.patch.dict(os.environ, ENTORNO)
    p.start()
    test.addCleanup(p.stop)
    certificado._cache.clear()


class XMLBoletaTests(TestCase):
    def setUp(self):
        con_entorno(self)
        self.cert = certificado.cargar()
        self.caf = caf.leer(generar_caf())

    def armar(self, folio=1):
        return dte.boleta(DATOS, self.caf, folio, self.cert, EMISOR)

    def test_timbre_firmado_con_la_llave_del_caf(self):
        nodo = self.armar()
        ted = nodo.find(f'.//{{{dte.SII}}}TED')
        dd = dte.dd_bytes(ted)
        self.assertNotIn(b'xmlns', dd)
        self.assertNotIn(b'> <', dd)
        self.assertIn(b'<F>1</F>', dd)
        self.assertIn(b'<MNT>24000</MNT>', dd)
        frmt = base64.b64decode(ted.findtext(f'{{{dte.SII}}}FRMT'))
        self.caf.llave.public_key().verify(frmt, dd, padding.PKCS1v15(), hashes.SHA1())

    def test_firma_del_dte_se_verifica_y_sobrevive_al_sobre(self):
        nodo = self.armar()
        firma.verificar(nodo, self.cert.llave.public_key())
        sobre = dte.envio_boleta([nodo], self.cert, EMPRESA, self.cert.rut, '2026-11-20', 0)
        # Ida y vuelta por texto ISO-8859-1, como lo recibe el SII.
        leido = dte.desde_texto(dte.a_texto(sobre))
        firma.verificar(leido, self.cert.llave.public_key())
        dte_en_sobre = leido.find(f'.//{{{dte.SII}}}DTE')
        firma.verificar(dte_en_sobre, self.cert.llave.public_key())
        self.assertEqual(leido.findtext(f'.//{{{dte.SII}}}NroDTE'), '1')
        self.assertNotIn('xsi', dte.a_texto(sobre))

    def test_textos_en_latin1_y_recortados(self):
        texto = dte.a_texto(self.armar())
        self.assertTrue(texto.startswith("<?xml version='1.0' encoding='ISO-8859-1'?>"))
        self.assertIn('José Peña &amp; Cía', texto)
        self.assertNotIn('😀', texto)
        self.assertIn('<CmnaOrigen>Ñuñoa</CmnaOrigen>', texto)
        texto.encode('latin-1')

    def test_documento_alterado_no_verifica(self):
        nodo = self.armar()
        nodo.find(f'.//{{{dte.SII}}}MntTotal').text = '1'
        with self.assertRaises(ValueError):
            firma.verificar(nodo, self.cert.llave.public_key())


class CAFTests(TestCase):
    def test_lee_rango_y_llave(self):
        d = caf.leer(generar_caf(desde=10, hasta=20))
        self.assertEqual((d.tipo, d.rut_emisor, d.desde, d.hasta), (39, EMPRESA, 10, 20))
        self.assertEqual(d.fecha_autorizacion, date(2026, 11, 20))

    def test_rechaza_llave_que_no_calza(self):
        with self.assertRaisesMessage(SIIError, 'no corresponde'):
            caf.leer(generar_caf(otra_llave_publica=True))

    def test_rechaza_archivo_que_no_es_caf(self):
        with self.assertRaises(SIIError):
            caf.leer(b'<hola/>')

    def test_rechaza_caf_de_otra_empresa_y_duplicado(self):
        with self.assertRaisesMessage(SIIError, 'no de la empresa'):
            caf.guardar(generar_caf(rut='11111111-1'), 'certificacion', EMPRESA)
        xml = generar_caf()
        guardado = caf.guardar(xml, 'certificacion', '76.795.561-8')
        self.assertNotIn(b'RSASK', guardado.xml_cifrado.encode())
        with self.assertRaisesMessage(SIIError, 'ya estaba cargado'):
            caf.guardar(xml, 'certificacion', EMPRESA)

    def test_folios_correlativos_sin_repetir_y_se_agotan(self):
        caf.guardar(generar_caf(desde=1, hasta=2), 'certificacion', EMPRESA)
        caf.guardar(generar_caf(desde=3, hasta=3), 'certificacion', EMPRESA)
        folios = []
        for _ in range(3):
            with transaction.atomic():
                folios.append(caf.reservar_folio(39, 'certificacion', EMPRESA)[1])
        self.assertEqual(folios, [1, 2, 3])
        with self.assertRaisesMessage(SIIError, 'No quedan folios'), transaction.atomic():
            caf.reservar_folio(39, 'certificacion', EMPRESA)
        # Otro ambiente no comparte folios.
        with self.assertRaisesMessage(SIIError, 'No quedan folios'), transaction.atomic():
            caf.reservar_folio(39, 'produccion', EMPRESA)

    def test_folio_vuelve_si_la_transaccion_se_revierte(self):
        caf.guardar(generar_caf(), 'certificacion', EMPRESA)
        try:
            with transaction.atomic():
                caf.reservar_folio(39, 'certificacion', EMPRESA)
                raise RuntimeError
        except RuntimeError:
            pass
        with transaction.atomic():
            self.assertEqual(caf.reservar_folio(39, 'certificacion', EMPRESA)[1], 1)


class FalsoSII:
    """Reemplaza envio._pedir: responde como la API REST de boletas."""

    def __init__(self):
        self.envios = []
        self.falla_envio = False

    def __call__(self, metodo, url, cuerpo=None, encabezados=None):
        if url.endswith('.semilla'):
            return SEMILLA_OK.encode()
        if url.endswith('.token'):
            return TOKEN_OK.encode()
        if url.endswith('.envio') and metodo == 'POST':
            if self.falla_envio:
                raise SIIError('No se pudo conectar con el SII: caído')
            assert 'pangal.sii.cl' in url and encabezados['Cookie'] == 'TOKEN=ABC123TOKEN'
            self.envios.append(cuerpo)
            return json.dumps({'trackid': 9000 + len(self.envios), 'estado': 'REC'}).encode()
        if '.envio/' in url:
            return json.dumps({'estado': 'EPR', 'estadistica': [{'tipo': 39, 'aceptados': 1}]}).encode()
        raise AssertionError(url)


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class EmisionDirectaTests(CierreBase):
    def setUp(self):
        super().setUp()
        con_entorno(self)
        cache.clear()
        cfg = ConfiguracionContable.actual()
        cfg.rut_empresa, cfg.razon_social, cfg.giro = EMPRESA, 'MEAT YOUR MATCH SPA', 'VENTA DE CARNES'
        cfg.sii_fecha_resolucion = date(2026, 11, 20)
        cfg.save()
        caf.guardar(generar_caf(desde=50, hasta=60), 'certificacion', EMPRESA)
        self.sii = FalsoSII()
        p = mock.patch.object(envio, '_pedir', self.sii)
        p.start()
        self.addCleanup(p.stop)

    def emitir(self):
        return self.client.post(reverse('emitir_boleta', args=[self.pedido.id]))

    def test_emite_firma_envia_y_registra(self):
        r = self.emitir()
        self.assertEqual(r.status_code, 201, r.content)
        doc = DocumentoTributario.objects.get()
        self.assertEqual((doc.folio, doc.origen, doc.ambiente, doc.track_id, doc.estado_sii),
                         (50, 'sii_directo', 'pruebas', '9001', 'Enviado'))
        self.assertEqual((doc.total, doc.neto, doc.iva), (24000, 20168, 3832))
        nodo = dte.desde_texto(doc.xml)
        firma.verificar(nodo, certificado.cargar().llave.public_key())
        self.assertEqual(Pedido.objects.get(pk=self.pedido.pk).boleta_estado, 'emitida')
        self.assertEqual(CAF.objects.get().siguiente, 51)
        # Lo enviado es un EnvioBOLETA con el DTE dentro.
        self.assertIn(b'EnvioBOLETA', self.sii.envios[0])
        self.assertIn(b'name="rutCompany"\r\n\r\n76795561', self.sii.envios[0])

    def test_no_emite_dos_veces(self):
        self.emitir()
        r = self.emitir()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(DocumentoTributario.objects.count(), 1)
        self.assertEqual(CAF.objects.get().siguiente, 51)

    def test_envio_fallido_guarda_la_boleta_y_se_reenvia_con_el_mismo_folio(self):
        self.sii.falla_envio = True
        r = self.emitir()
        self.assertEqual(r.status_code, 201, r.content)
        doc = DocumentoTributario.objects.get()
        self.assertEqual((doc.folio, doc.track_id), (50, ''))
        self.assertTrue(doc.estado_sii.startswith('Error de envío'))
        self.sii.falla_envio = False
        r = self.client.post(reverse('estado_documento', args=[doc.id]))
        self.assertEqual(r.status_code, 200, r.content)
        doc.refresh_from_db()
        self.assertEqual((doc.folio, doc.track_id, doc.estado_sii), (50, '9001', 'Enviado'))
        r = self.client.post(reverse('estado_documento', args=[doc.id]))
        doc.refresh_from_db()
        self.assertEqual(doc.estado_sii, 'Procesado')
        self.assertEqual(CAF.objects.get().siguiente, 51)

    def test_sin_folios_no_registra_nada(self):
        CAF.objects.update(siguiente=61)
        r = self.emitir()
        self.assertEqual(r.status_code, 502)
        self.assertIn('No quedan folios', r.json()['error'] if 'error' in r.json() else str(r.content))
        self.assertFalse(DocumentoTributario.objects.exists())

    def test_faltan_datos_del_emisor(self):
        ConfiguracionContable.objects.filter(pk=1).update(giro='')
        r = self.emitir()
        self.assertEqual(r.status_code, 502)
        self.assertFalse(DocumentoTributario.objects.exists())
        self.assertEqual(CAF.objects.get().siguiente, 50)

    def test_sin_certificado_no_esta_habilitada(self):
        with mock.patch.dict(os.environ, {'SII_CERT_PFX_B64': ''}):
            r = self.emitir()
        self.assertEqual(r.status_code, 400)

    def test_subir_y_listar_caf(self):
        archivo = SimpleUploadedFile('caf.xml', generar_caf(desde=100, hasta=199), content_type='text/xml')
        r = self.client.post(reverse('sii_caf'), {'archivo': archivo})
        self.assertEqual(r.status_code, 201, r.content)
        lista = self.client.get(reverse('sii_caf')).json()
        self.assertEqual(sorted((c['desde'], c['disponibles']) for c in lista), [(50, 11), (100, 100)])
        self.assertNotIn('xml_cifrado', lista[0])


# --- Transporte SOAP, XSD, impreso, sitio público y datos del emisor ---------

UPLOAD_OK = b'<?xml version="1.0"?><RECEPCIONDTE><RUTSENDER>12345678-5</RUTSENDER><STATUS>0</STATUS><TRACKID>123456789012345</TRACKID></RECEPCIONDTE>'
UPLOAD_MAL = b'<?xml version="1.0"?><RECEPCIONDTE><STATUS>7</STATUS></RECEPCIONDTE>'


class TransporteTests(TestCase):
    def test_por_defecto_soap_en_certificacion_y_rest_en_produccion(self):
        with mock.patch.dict(os.environ, {'SII_ENVIO_BOLETA': ''}):
            self.assertEqual(envio.transporte('certificacion'), 'soap')
            self.assertEqual(envio.transporte('produccion'), 'rest')
        with mock.patch.dict(os.environ, {'SII_ENVIO_BOLETA': 'rest'}):
            self.assertEqual(envio.transporte('certificacion'), 'rest')

    def test_upload_soap_devuelve_track_id(self):
        llamadas = []

        def falso(metodo, url, cuerpo=None, encabezados=None):
            llamadas.append((url, encabezados))
            return UPLOAD_OK
        with mock.patch.dict(os.environ, {'SII_ENVIO_BOLETA': 'soap'}), \
                mock.patch.object(envio, '_pedir', falso), mock.patch.object(envio.auth, 'token', return_value='TK'):
            self.assertEqual(envio.enviar(b'<x/>', EMPRESA, '12345678-5', 'certificacion'), '123456789012345')
        self.assertEqual(llamadas[0][0], 'https://maullin.sii.cl/cgi_dte/UPL/DTEUpload')
        self.assertEqual(llamadas[0][1]['Cookie'], 'TOKEN=TK')

    def test_upload_soap_rechazado(self):
        with mock.patch.dict(os.environ, {'SII_ENVIO_BOLETA': 'soap'}), \
                mock.patch.object(envio, '_pedir', return_value=UPLOAD_MAL), mock.patch.object(envio.auth, 'token', return_value='TK'):
            with self.assertRaisesMessage(SIIError, 'Esquema inválido'):
                envio.enviar(b'<x/>', EMPRESA, '12345678-5', 'certificacion')


class XSDTests(TestCase):
    def test_sin_esquema_no_bloquea(self):
        from .sii_dte import xsd
        with mock.patch.dict(os.environ, {'SII_XSD_DIR': tempfile.mkdtemp()}):
            self.assertIsNone(xsd.validar(dte.etree.fromstring('<a/>')))

    def test_valida_y_rechaza_con_esquema(self):
        from .sii_dte import xsd
        carpeta = tempfile.mkdtemp()
        with open(os.path.join(carpeta, 'EnvioBOLETA_v11.xsd'), 'w') as f:
            f.write('<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="a" type="xs:int"/></xs:schema>')
        xsd._esquema.cache_clear()
        with mock.patch.dict(os.environ, {'SII_XSD_DIR': carpeta}):
            self.assertTrue(xsd.validar(dte.etree.fromstring('<a>1</a>')))
            with self.assertRaisesMessage(SIIError, 'no cumple el esquema'):
                xsd.validar(dte.etree.fromstring('<a>x</a>'))


try:
    import pdf417gen  # noqa: F401
    HAY_PDF417 = True
except ImportError:
    HAY_PDF417 = False


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ImpresoYVerificacionTests(EmisionDirectaTests.__base__):
    def setUp(self):
        super().setUp()
        con_entorno(self)
        cache.clear()
        cfg = ConfiguracionContable.actual()
        cfg.rut_empresa, cfg.razon_social, cfg.giro = EMPRESA, 'MEAT YOUR MATCH SPA', 'VENTA DE CARNES'
        cfg.comuna, cfg.sii_fecha_resolucion = 'Santiago', date(2026, 11, 20)
        cfg.save()
        caf.guardar(generar_caf(desde=50, hasta=60), 'certificacion', EMPRESA)
        p = mock.patch.object(envio, '_pedir', FalsoSII())
        p.start()
        self.addCleanup(p.stop)
        self.client.post(reverse('emitir_boleta', args=[self.pedido.id]))
        self.doc = DocumentoTributario.objects.get()

    def test_ted_del_pdf417_es_el_timbre_firmado(self):
        from .sii_dte import pdf
        ted = pdf.ted_bytes(dte.desde_texto(self.doc.xml))
        self.assertTrue(ted.startswith(b'<TED version="1.0"><DD><RE>76795561-8</RE><TD>39</TD><F>50</F>'))
        self.assertNotIn(b'xmlns', ted)

    @__import__('unittest').skipUnless(HAY_PDF417, 'pdf417gen no instalado')
    def test_pdf_generado_al_emitir(self):
        self.assertTrue(self.doc.pdf)
        self.assertTrue(self.doc.pdf.read().startswith(b'%PDF'))

    def test_sin_pdf417_la_boleta_igual_se_emite(self):
        self.assertEqual(self.doc.track_id, '9001')
        if not HAY_PDF417:
            self.assertFalse(self.doc.pdf)

    def test_sitio_publico_encuentra_solo_con_los_tres_datos(self):
        url = reverse('verificar_boleta')
        self.client.logout()
        ok = self.client.get(url, {'folio': 50, 'fecha': self.doc.fecha_emision.isoformat(), 'monto': '24.000'})
        self.assertEqual(ok.status_code, 200)
        self.assertContains(ok, 'Documento encontrado')
        self.assertContains(ok, 'sin validez tributaria')
        mal = self.client.get(url, {'folio': 50, 'fecha': self.doc.fecha_emision.isoformat(), 'monto': '23000'})
        self.assertContains(mal, 'No encontramos')
        self.assertNotContains(self.client.get(url, {'folio': 50}), 'Documento encontrado')

    def test_sitio_publico_limita_consultas(self):
        url = reverse('verificar_boleta')
        q = {'folio': 1, 'fecha': '2026-01-01', 'monto': 1}
        for _ in range(20):
            self.client.get(url, q)
        self.assertEqual(self.client.get(url, q).status_code, 429)

    def test_sitio_publico_escapa_html(self):
        r = self.client.get(reverse('verificar_boleta'), {'folio': '<script>', 'fecha': 'x', 'monto': '1'})
        self.assertNotContains(r, '<script>')

    def test_emisor_se_lee_y_guarda(self):
        r = self.client.get(reverse('sii_emisor'))
        self.assertEqual(r.status_code, 200)
        req = {x['clave']: x['ok'] for x in r.json()['requisitos']}
        self.assertTrue(req['certificado'] and req['emisor'] and req['folios'])
        r = self.client.put(reverse('sii_emisor'), {'giro': 'CARNES', 'sii_numero_resolucion': '80'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        cfg = ConfiguracionContable.actual()
        self.assertEqual((cfg.giro, cfg.sii_numero_resolucion), ('CARNES', 80))
        r = self.client.put(reverse('sii_emisor'), {'rut_empresa': '1-2-3'}, format='json')
        self.assertEqual(r.status_code, 400)
