from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from .contabilidad import resumen_mensual
from .models import (AsignacionMovimiento, ImportacionSII, Cobro, ConfiguracionContable, DocumentoTributario, Factura,
                     MovimientoBancario, Pedido, Periodo)
from .test_finanzas import BaseFinanzas


def csv(*filas):
    return SimpleUploadedFile("RCV.csv", "\n".join(";".join(map(str, f)) for f in filas).encode("latin-1"))


VENTAS_ENC = ["Nro", "Tipo Doc", "Tipo Venta", "Rut cliente", "Razon Social", "Folio", "Fecha Docto",
              "Fecha Recepcion", "Monto Exento", "Monto Neto", "Monto IVA", "Monto total"]
COMPRAS_ENC = ["Nro", "Tipo Doc", "Tipo Compra", "RUT Proveedor", "Razon Social", "Folio", "Fecha Docto",
               "Monto Exento", "Monto Neto", "Monto IVA Recuperable", "Monto Iva No Recuperable", "Monto Total",
               "Codigo Otro Impuesto", "Valor Otro Impuesto", "Tasa Otro Impuesto"]


class CierreBase(BaseFinanzas):
    def setUp(self):
        super().setUp()
        self.pedido = Pedido.objects.get(id=self.crear_pedido().json()["id"])  # total 24.000
        self.fecha = self.pedido.fecha.astimezone(ZoneInfo("America/Santiago")).date()
        self.mes = self.fecha.strftime("%Y-%m")

    def ventas(self, **params):
        r = self.client.get(reverse("cierre_ventas"), {"mes": self.mes, **params})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()


class VentasMesTests(CierreBase):
    def test_periodo_recorta_ventas_resumen_documentos_y_cobros(self):
        self.mes = '2026-10'
        periodo = Periodo.objects.create(nombre='Corte', fecha_inicio=date(2026, 10, 15),
                                         fecha_fin=date(2026, 10, 20))
        for dia in [14, 15, 20, 21]:
            Cobro.objects.create(pedido=self.pedido, fecha=date(2026, 10, dia), monto=100,
                                 receptor='vendedor', vendedor=self.vendedor)
            DocumentoTributario.objects.create(tipo=39, folio=dia, fecha_emision=date(2026, 10, dia),
                                               neto=100, iva=19, total=119, ambiente='produccion')
        # Los extremos son inclusivos, según la fecha local de Santiago.
        for dia, hora, cantidad in [(14, 23, 0), (15, 0, 1), (20, 23, 1), (21, 0, 0)]:
            Pedido.objects.filter(pk=self.pedido.pk).update(
                fecha=datetime(2026, 10, dia, hora, 59, tzinfo=ZoneInfo('America/Santiago')))
            datos = self.ventas(periodo=periodo.pk)
            self.assertEqual(len(datos['pedidos']), cantidad)
            self.assertEqual(datos['resumen']['cantidad'], cantidad)
            self.assertEqual(Decimal(datos['resumen']['ventas_total']), Decimal(24000 * cantidad))
            self.assertEqual(Decimal(datos['resumen']['cobros_recibidos_mes']), Decimal(200))
            self.assertEqual(Decimal(datos['resumen']['iva_debito_documentos']), Decimal(0))
            self.assertCountEqual([d['folio'] for d in datos['documentos_sin_pedido']], [15, 20])
            self.assertEqual(datos['rango'], {'desde': '2026-10-15', 'hasta': '2026-10-20'})

    def test_mes_fuera_del_periodo_queda_vacio(self):
        self.mes = '2026-10'
        for inicio, fin in [(date(2026, 11, 1), None), (date(2026, 8, 1), date(2026, 9, 30))]:
            periodo = Periodo.objects.create(nombre='Fuera', fecha_inicio=inicio, fecha_fin=fin)
            datos = self.ventas(periodo=periodo.pk)
            self.assertIsNone(datos['rango'])
            self.assertEqual(datos['pedidos'], [])
            self.assertEqual(datos['documentos_sin_pedido'], [])
            self.assertEqual(datos['recibido_por'], [])
            self.assertEqual(datos['resumen']['cantidad'], 0)

    def test_periodo_abierto_y_todo_historial(self):
        self.mes = '2026-10'
        periodo = Periodo.objects.create(nombre='Vigente', fecha_inicio=date(2026, 10, 15))
        self.assertEqual(self.ventas(periodo=periodo.pk)['rango'],
                         {'desde': '2026-10-15', 'hasta': '2026-10-31'})
        self.assertEqual(self.ventas()['rango'], {'desde': '2026-10-01', 'hasta': '2026-10-31'})
        self.assertEqual(self.ventas(mes='2026-11', periodo=periodo.pk)['rango'],
                         {'desde': '2026-11-01', 'hasta': '2026-11-30'})

    def test_rechaza_periodo_invalido(self):
        for periodo in ['incorrecto', '999999']:
            self.assertEqual(self.client.get(reverse('cierre_ventas'),
                                             {'mes': self.mes, 'periodo': periodo}).status_code, 400)

    def test_venta_sin_cobro_ni_documento(self):
        datos = self.ventas()
        p = datos["pedidos"][0]
        self.assertEqual(p["estado_cobro"], "pendiente")
        self.assertEqual(p["estado_tributario"], "pendiente")
        self.assertEqual(Decimal(p["neto"]), Decimal("20168"))  # 24.000 / 1,19
        self.assertEqual(Decimal(p["costo"]), Decimal("16000"))
        self.assertEqual(datos["resumen"]["sin_documento"], 1)
        self.assertEqual(Decimal(datos["resumen"]["saldo_pendiente"]), Decimal("24000"))

    def test_cobro_parcial_va_al_vendedor_por_defecto(self):
        r = self.client.post(reverse("cierre_cobros"), {"pedido": self.pedido.id, "monto": 10000,
                                                        "fecha": "2026-10-05", "medio": "efectivo"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["receptor"], "vendedor")
        self.assertEqual(r.json()["vendedor"], self.vendedor.id)
        p = self.ventas()["pedidos"][0]
        self.assertEqual(p["estado_cobro"], "parcial")
        self.assertEqual(Decimal(p["saldo"]), Decimal("14000"))

    def test_receptor_configurable_a_empresa(self):
        ConfiguracionContable.objects.update_or_create(pk=1, defaults={"receptor_cobro": "empresa"})
        r = self.client.post(reverse("cierre_cobros"), {"pedido": self.pedido.id, "monto": 24000,
                                                        "marcar_pagado": "true"})
        self.assertEqual(r.json()["receptor"], "empresa")
        self.assertIsNone(r.json()["vendedor"])
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "Pagado")

    def test_pagado_sin_cobro_se_avisa(self):
        Pedido.objects.filter(pk=self.pedido.pk).update(estado="Pagado")
        datos = self.ventas()
        self.assertEqual(datos["pedidos"][0]["estado_cobro"], "pendiente")
        self.assertIn("Marcado Pagado sin cobro registrado", datos["pedidos"][0]["alertas"])
        self.assertEqual(datos["resumen"]["pagado_sin_cobro"], 1)

    def test_documento_manual_marca_emitido(self):
        r = self.client.post(reverse("cierre_documentos"), {
            "tipo": 39, "folio": 1501, "fecha_emision": str(self.fecha), "total": 24000, "pedido": self.pedido.id})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Decimal(r.json()["iva"]), Decimal("3832"))
        datos = self.ventas()
        self.assertEqual(datos["pedidos"][0]["estado_tributario"], "emitido")
        self.assertEqual(Decimal(datos["resumen"]["iva_debito_documentos"]), Decimal("3832"))
        # Mismo folio dos veces no.
        r = self.client.post(reverse("cierre_documentos"), {
            "tipo": 39, "folio": 1501, "fecha_emision": str(self.fecha), "total": 1000})
        self.assertEqual(r.status_code, 400)

    def test_documento_no_acepta_fecha_futura(self):
        r = self.client.post(reverse("cierre_documentos"), {
            "tipo": 39, "folio": 1, "fecha_emision": "2999-01-01", "total": 24000})
        self.assertEqual(r.status_code, 400)

    def test_factura_si_se_pidio_boleta_queda_por_revisar(self):
        self.client.post(reverse("cierre_documentos"), {
            "tipo": 33, "folio": 9, "fecha_emision": str(self.fecha), "total": 24000, "pedido": self.pedido.id})
        datos = self.ventas()
        p = datos["pedidos"][0]
        self.assertEqual(p["estado_tributario"], "por_revisar")
        self.assertEqual(Decimal(datos['resumen']['iva_debito_documentos']), Decimal(p['iva']))

    def test_iva_suma_pedidos_documentados_sin_importar_tipo_solicitado(self):
        for solicitado, tipo in [('Boleta', 39), ('Boleta', 33), ('Factura', 39), ('Factura', 33)]:
            with self.subTest(solicitado=solicitado, tipo=tipo):
                Pedido.objects.filter(pk=self.pedido.pk).update(tipo_recibo=solicitado)
                DocumentoTributario.objects.all().delete()
                DocumentoTributario.objects.create(pedido=self.pedido, tipo=tipo, folio=1,
                                                   fecha_emision=self.fecha, neto=100, iva=19, total=119)
                datos = self.ventas()
                # Se usa el IVA del pedido aun si el documento tiene otro monto.
                self.assertEqual(Decimal(datos['resumen']['iva_debito_documentos']), Decimal('3832'))

    def test_iva_cuenta_cada_pedido_una_vez_con_varios_documentos(self):
        for tipo in [39, 33, 61]:
            DocumentoTributario.objects.create(pedido=self.pedido, tipo=tipo, folio=1,
                                               fecha_emision=self.fecha, neto=20168, iva=3832, total=24000)
        otro = Pedido.objects.create(cliente=self.cliente, vendedor=self.vendedor, total=1190,
                                     fecha=self.pedido.fecha)
        DocumentoTributario.objects.create(pedido=otro, tipo=33, folio=2,
                                           fecha_emision=self.fecha, neto=1000, iva=190, total=1190)
        datos = self.ventas()
        self.assertEqual(Decimal(datos['resumen']['iva_debito_documentos']), Decimal('4022'))

    def test_iva_sigue_fecha_del_pedido_y_filtros_de_periodo_y_vendedor(self):
        self.mes = '2026-10'
        Pedido.objects.filter(pk=self.pedido.pk).update(
            fecha=datetime(2026, 10, 16, 12, tzinfo=ZoneInfo('America/Santiago')))
        DocumentoTributario.objects.create(pedido=self.pedido, tipo=33, folio=1,
                                           fecha_emision=date(2026, 11, 1), neto=20168, iva=3832, total=24000)
        periodo = Periodo.objects.create(nombre='Corte', fecha_inicio=date(2026, 10, 15),
                                         fecha_fin=date(2026, 10, 20))
        self.assertEqual(Decimal(self.ventas(periodo=periodo.pk)['resumen']['iva_debito_documentos']), 3832)
        self.assertEqual(Decimal(self.ventas(vendedor=self.vendedor.pk + 99)['resumen']['iva_debito_documentos']), 0)
        periodo.fecha_inicio = date(2026, 10, 17)
        periodo.save()
        self.assertEqual(Decimal(self.ventas(periodo=periodo.pk)['resumen']['iva_debito_documentos']), 0)
        self.assertEqual(Decimal(self.ventas(mes='2026-11')['resumen']['iva_debito_documentos']), 0)

    def test_iva_excluye_pedidos_sin_documento_real_de_venta(self):
        for tipo, ambiente, operacion in [(39, 'pruebas', 'ventas'), (33, 'produccion', 'compras'),
                                          (61, 'produccion', 'ventas')]:
            with self.subTest(tipo=tipo, ambiente=ambiente, operacion=operacion):
                DocumentoTributario.objects.all().delete()
                DocumentoTributario.objects.create(pedido=self.pedido, tipo=tipo, folio=1,
                                                   fecha_emision=self.fecha, neto=20168, iva=3832, total=24000,
                                                   ambiente=ambiente, operacion=operacion)
                self.assertEqual(Decimal(self.ventas()['resumen']['iva_debito_documentos']), 0)

    def test_iva_excluye_pedidos_anulados(self):
        DocumentoTributario.objects.create(pedido=self.pedido, tipo=39, folio=1,
                                           fecha_emision=self.fecha, neto=20168, iva=3832, total=24000)
        Pedido.objects.filter(pk=self.pedido.pk).update(estado='Anulado')
        self.assertEqual(Decimal(self.ventas()['resumen']['iva_debito_documentos']), 0)

    def test_filtro_vendedor(self):
        self.assertEqual(len(self.ventas(vendedor=self.vendedor.id + 99)["pedidos"]), 0)


class DeclaracionMesTests(CierreBase):
    def declarar(self, mes, pedidos):
        return self.client.post(reverse("cierre_declaracion"), {"mes": mes, "pedidos": pedidos}, format="json")

    def test_no_declarados_pasan_al_mes_siguiente(self):
        Pedido.objects.filter(pk=self.pedido.pk).update(fecha=datetime(2026, 10, 10, 12, tzinfo=ZoneInfo('America/Santiago')))
        otro = Pedido.objects.get(id=self.crear_pedido().json()["id"])
        Pedido.objects.filter(pk=otro.pk).update(fecha=datetime(2026, 10, 12, 12, tzinfo=ZoneInfo('America/Santiago')))
        r = self.declarar('2026-10', [self.pedido.id])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json(), {'declarados': 1, 'diferidos': 1, 'mes_siguiente': '2026-11'})

        octubre = self.ventas(mes='2026-10')
        estados = {p['id']: p['declaracion']['estado'] for p in octubre['pedidos']}
        self.assertEqual(estados, {self.pedido.id: 'declarado', otro.id: 'diferido'})
        self.assertEqual(octubre['resumen']['cantidad'], 1)
        self.assertEqual(octubre['resumen']['diferidos'], 1)
        self.assertEqual(Decimal(octubre['resumen']['ventas_total']), Decimal(24000))

        noviembre = self.ventas(mes='2026-11')
        self.assertEqual([p['id'] for p in noviembre['pedidos']], [otro.id])
        self.assertTrue(noviembre['pedidos'][0]['declaracion']['arrastrado'])
        self.assertEqual(noviembre['resumen']['arrastrados'], 1)

        # Se puede corregir octubre mientras noviembre no lo declare.
        self.assertEqual(self.declarar('2026-10', [self.pedido.id, otro.id]).json()['diferidos'], 0)
        self.assertEqual(self.ventas(mes='2026-11')['pedidos'], [])
        resumen = self.ventas(mes='2026-10')['resumen']
        self.assertEqual(resumen['declarados'], 2)
        self.assertEqual(resumen['iva_declarado'], resumen['iva_debito_teorico'])

    def test_rechaza_pedidos_de_otro_mes(self):
        Pedido.objects.filter(pk=self.pedido.pk).update(fecha=datetime(2026, 9, 10, 12, tzinfo=ZoneInfo('America/Santiago')))
        self.assertEqual(self.declarar('2026-10', [self.pedido.id]).status_code, 400)


class CobrosBancoTests(CierreBase):
    def test_asignar_cartola_crea_cobro_y_quitarla_lo_borra(self):
        m = MovimientoBancario.objects.create(fecha=date(2026, 10, 6), descripcion="Transf", monto=24000, huella="h1")
        r = self.client.post(reverse("movimiento_asignar", args=[m.id]), {"pedido": self.pedido.id, "monto": 24000},
                             format="json")
        self.assertEqual(r.status_code, 201, r.content)
        cobro = Cobro.objects.get(pedido=self.pedido)
        self.assertEqual(cobro.monto, Decimal("24000"))
        self.assertEqual(self.ventas()["pedidos"][0]["estado_cobro"], "pagado")
        # No se puede borrar desde el cierre; sí al quitar la asociación.
        self.assertEqual(self.client.delete(reverse("cierre_cobro", args=[cobro.id])).status_code, 400)
        AsignacionMovimiento.objects.all().delete()
        self.assertFalse(Cobro.objects.exists())


class ImportacionSIITests(CierreBase):
    def test_ventas_rcv_crea_sin_confirmar_candidato_comercial(self):
        self.cliente.rut = "76.123.456-0"
        self.cliente.save()
        f = self.fecha.strftime("%d/%m/%Y")
        archivo = csv(VENTAS_ENC,
                      [1, 33, "Del Giro", "76123456-0", "Restaurante SpA", 501, f, f, 0, 20168, 3832, 24000],
                      [2, 33, "Del Giro", "11111111-1", "Otro", 502, f, f, 0, 1000, 190, 1190])
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["tipo"], "ventas")
        self.assertEqual(r.json()["resultado"]["nuevos"], 2)
        self.assertEqual(r.json()["resultado"]["asociados"], 0)
        self.assertIsNone(DocumentoTributario.objects.get(folio=501).pedido_id)
        datos = self.ventas()
        self.assertEqual(len(datos["documentos_sin_pedido"]), 2)
        # Subirlo de nuevo no duplica.
        archivo.seek(0)
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo})
        self.assertEqual(r.json()["actualizados"], 2)
        self.assertEqual(DocumentoTributario.objects.count(), 2)

    def test_documento_manual_se_borra_aunque_tenga_historial(self):
        r = self.client.post(reverse("cierre_documentos"), {
            "pedido": self.pedido.id, "tipo": 39, "folio": 10,
            "fecha_emision": self.fecha.isoformat(), "total": "119"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        doc = DocumentoTributario.objects.get(pk=r.json()["id"])
        self.assertTrue(doc.historial_conciliacion.exists())
        self.assertEqual(self.client.delete(reverse("cierre_documento", args=[doc.id])).status_code, 204)
        self.assertFalse(DocumentoTributario.objects.filter(pk=doc.pk).exists())

    def test_documento_del_sii_no_se_borra(self):
        f = self.fecha.strftime("%d/%m/%Y")
        self.client.post(reverse("cierre_sii"), {"archivo": csv(
            VENTAS_ENC, [1, 33, "Del Giro", "1-9", "X", 7, f, f, 0, 100, 19, 119])})
        doc = DocumentoTributario.objects.get()
        self.assertEqual(self.client.delete(reverse("cierre_documento", args=[doc.id])).status_code, 400)
        # La fecha del SII no se edita a mano.
        self.client.patch(reverse("cierre_documento", args=[doc.id]), {"fecha_emision": "2026-01-01"}, format="json")
        doc.refresh_from_db()
        self.assertEqual(doc.fecha_emision, self.fecha)

    def test_compras_rcv_detecta_anticipo_faltante(self):
        archivo = csv(COMPRAS_ENC,
                      [1, 33, "Del Giro", "77.777.777-7", "Frigorífico", 100, "01/10/2026", 0, 160000, 30400, 0,
                       198400, 18, 8000, 5],
                      [2, 33, "Del Giro", "77.777.777-7", "Frigorífico", 999, "02/10/2026", 0, 1000, 190, 0,
                       1240, 18, 50, 5])
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo, 'estado_registro': 'registrado'})
        self.assertEqual(r.status_code, 201, r.content)
        res = r.json()["resultado"]
        self.assertEqual(r.json()["tipo"], "compras")
        self.assertEqual(res['nuevos'], 2)
        self.assertEqual(res['asociados'], 0)  # Sin RUT proveedor no se confirma por folio.
        self.proveedor.refresh_from_db()
        self.assertEqual(self.proveedor.rut, '')
        self.assertEqual(DocumentoTributario.objects.get(folio=100).anticipo, Decimal('8000'))

    def test_resumen_boletas(self):
        archivo = csv(["Tipo Documento", "Total Documentos", "Monto Exento", "Monto Neto", "Monto IVA", "Monto Total"],
                      ["Boleta Electronica (39)", 12, 0, 100840, 19160, 120000])
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo, "mes": self.mes})
        self.assertEqual(r.status_code, 201, r.content)
        tipo = r.json()["resultado"]["tipos"][0]
        self.assertEqual((tipo["tipo"], tipo["cantidad_sii"], tipo["cantidad_registrada"]), (39, 12, 0))

    def test_archivo_que_no_es_rcv(self):
        r = self.client.post(reverse("cierre_sii"), {"archivo": csv(["a", "b"], [1, 2])})
        self.assertEqual(r.status_code, 400)


class CierreComprasTests(BaseFinanzas):
    def crear(self, numero, fecha):
        Factura.objects.create(proveedor=self.proveedor, fecha=fecha, numero_factura=numero,
                               subtotal=Decimal("100"), iva=Decimal("19"), total=Decimal("119"))

    def estados(self, mes):
        r = self.client.get(reverse("cierre_compras"), {"mes": mes})
        self.assertEqual(r.status_code, 200, r.content)
        return {f["numero_factura"]: f["declaracion"] for f in r.json()["facturas"]}

    def declarar(self, mes, facturas):
        return self.client.post(reverse("cierre_declaracion_compras"), {"mes": mes, "facturas": facturas}, format="json")

    def test_declarar_y_pasar_al_mes_siguiente(self):
        for n in ("A1", "A2", "A3"):
            self.crear(n, "2026-10-05")
        self.assertEqual({e["estado"] for e in self.estados("2026-10").values() if e["mes"] == "2026-10"}, {"pendiente"})
        r = self.declarar("2026-10", ["A1"])
        # Incluye la factura "100" que crea BaseFinanzas en octubre.
        self.assertEqual((r.json()["declaradas"], r.json()["diferidas"], r.json()["mes_siguiente"]), (1, 3, "2026-11"))
        oct_ = self.estados("2026-10")
        self.assertEqual(oct_["A1"]["estado"], "declarado")
        self.assertEqual(oct_["A2"]["estado"], "diferido")
        self.assertEqual(oct_["100"]["estado"], "diferido")
        nov = self.estados("2026-11")
        self.assertNotIn("A1", nov)
        self.assertEqual((nov["A2"]["estado"], nov["A2"]["arrastrado"], nov["A2"]["editable"]), ("pendiente", True, True))
        # En noviembre se declara una y la otra sigue a diciembre.
        self.declarar("2026-11", ["A2"])
        self.assertEqual(self.estados("2026-11")["A3"]["estado"], "diferido")
        self.assertEqual(self.estados("2026-12")["A3"]["estado"], "pendiente")
        self.assertEqual(Factura.objects.get(pk="A2").mes_f29, "2026-11")
        self.assertEqual(Factura.objects.get(pk="A1").mes_f29, "")

    def test_gasto_con_factura_se_declara_y_va_al_f29_como_una_compra(self):
        from .conciliacion import compras_internas
        from .models import Gasto
        g = Gasto.objects.create(fecha="2026-10-07", descripcion="Arriendo", neto=Decimal("1000"), iva=Decimal("190"),
                                 total=Decimal("1190"), con_factura=True, proveedor="Inmobiliaria", numero_documento="77")
        Gasto.objects.create(fecha="2026-10-08", descripcion="Café", neto=Decimal("500"), total=Decimal("500"))
        r = self.client.get(reverse("cierre_compras"), {"mes": "2026-10"})
        self.assertEqual([x["id"] for x in r.json()["gastos"]], [g.id])  # el gasto sin factura no aparece

        docs, listado, _ = compras_internas("2026-10")
        fila = next(x for x in listado if x["clase"] == "gasto")
        self.assertEqual((fila["id"], fila["estado"], fila["numero"]), (str(g.id), "considerada", "77"))
        self.assertIn(Decimal("190"), [d.iva for d in docs])

        # Pasar al mes siguiente desde Revisión tributaria lo saca del crédito de octubre.
        r = self.client.patch(reverse("gasto_f29", args=[g.id]), {"accion": "postergar", "mes": "2026-10"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        docs, listado, _ = compras_internas("2026-10")
        self.assertEqual(next(x for x in listado if x["clase"] == "gasto")["estado"], "postergada")
        self.assertNotIn(Decimal("190"), [d.iva for d in docs])
        self.assertEqual(next(x for x in compras_internas("2026-11")[1] if x["clase"] == "gasto")["estado"], "considerada")

        # Y en el cierre de noviembre se declara junto con las facturas.
        r = self.client.post(reverse("cierre_declaracion_compras"), {"mes": "2026-11", "facturas": [], "gastos": [g.id]}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        g.refresh_from_db()
        self.assertEqual((g.declarada, g.mes_f29), (True, "2026-11"))

    def test_rechaza_facturas_fuera_del_mes_y_se_puede_corregir(self):
        self.crear("B1", "2026-10-05")
        self.crear("B2", "2026-09-05")
        self.assertEqual(self.declarar("2026-10", ["B2"]).status_code, 400)
        self.declarar("2026-10", [])
        self.assertEqual(self.estados("2026-10")["B1"]["estado"], "diferido")
        self.assertEqual(self.declarar("2026-10", ["B1"]).status_code, 200)
        self.assertEqual(self.estados("2026-10")["B1"]["estado"], "declarado")


class CruceFolioTests(CierreBase):
    def test_compras_formato_sii_sin_tipo_doc_y_diferencias_por_folio(self):
        # Formato de la descarga del SII: sin columna Tipo Doc (va en el nombre) y ';' al final de cada fila.
        enc = ["Nro", "Tipo Compra", "RUT Proveedor", "Razon Social", "Folio", "Fecha Docto", "Monto Exento",
               "Monto Neto", "Monto IVA Recuperable", "Monto Iva No Recuperable", "Monto Total",
               "Codigo Otro Impuesto", "Valor Otro Impuesto", "Tasa Otro Impuesto"]
        filas = [enc, [1, "Del Giro", "77.777.777-7", "Frigorífico", 100, "01/10/2026", 0, 160000, 30400, "",
                       198400, 18, 8000, 5],
                 [2, "Del Giro", "76.086.428-5", "Otro", 555, "03/10/2026", 0, 1000, 190, "", 1190, "", "", ""]]
        texto = ";".join(enc) + "\n" + "\n".join(";".join(map(str, f)) + ";" for f in filas[1:])
        archivo = SimpleUploadedFile("RCV_COMPRA_REGISTRO_202610_33.csv", texto.encode("latin-1"))
        self.proveedor.rut = "77.777.777-7"
        self.proveedor.save()
        Factura.objects.create(proveedor=self.proveedor, fecha="2026-10-09", numero_factura="300",
                               subtotal=Decimal("100"), iva=Decimal("19"), total=Decimal("119"))
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo, "estado_registro": "registrado"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["tipo"], r.json()["mes"]), ("compras", "2026-10"))
        res = r.json()["resultado"]
        self.assertEqual([(d["folio"], d["motivo"]) for d in res["diferencias"]], [(100, "Total distinto, Anticipo distinto")])
        self.assertEqual([d["folio"] for d in res["faltan_en_sistema"]], [555])
        self.assertEqual([d["folio"] for d in res["faltan_en_sii"]], ["300"])

    def test_ventas_cruce_por_folio_con_pedidos(self):
        f = self.fecha.strftime("%d/%m/%Y")
        r = self.client.post(reverse("cierre_documentos"), {"pedido": self.pedido.id, "tipo": 39, "folio": 10,
                             "fecha_emision": self.fecha.isoformat(), "total": "24000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        r = self.client.post(reverse("cierre_documentos"), {"pedido": None, "tipo": 39, "folio": 12,
                             "fecha_emision": self.fecha.isoformat(), "total": "5000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        archivo = csv(VENTAS_ENC, [1, 39, "Del Giro", "", "", 10, f, f, 0, 21849, 4151, 26000],
                      [2, 39, "Del Giro", "", "", 11, f, f, 0, 840, 160, 1000])
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo, "operacion": "ventas"})
        self.assertEqual(r.status_code, 201, r.content)
        res = r.json()["resultado"]
        self.assertEqual([(d["folio"], d["registro"]) for d in res["diferencias"]], [(10, f"pedido {self.pedido.id}")])
        self.assertEqual([d["folio"] for d in res["faltan_en_sistema"]], [11])
        self.assertEqual([d["folio"] for d in res["faltan_en_sii"]], [12])


class DeshacerImportacionTests(BaseFinanzas):
    def subir(self, folio):
        archivo = csv(COMPRAS_ENC, [1, 33, "Del Giro", "77.777.777-7", "Frigorífico", folio, "01/10/2026", 0, 1000,
                                    190, 0, 1190, "", "", ""])
        r = self.client.post(reverse("cierre_sii"), {"archivo": archivo, "estado_registro": "registrado"})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["id"]

    def test_deshacer_importacion_equivocada_y_volver_a_subir(self):
        imp = self.subir(4001)
        self.assertEqual(DocumentoTributario.objects.filter(importacion_id=imp).count(), 1)
        r = self.client.delete(reverse("cierre_sii_detalle", args=[imp]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(DocumentoTributario.objects.filter(folio=4001).exists())
        self.assertFalse(ImportacionSII.objects.filter(pk=imp).exists())
        self.assertEqual(self.client.delete(reverse("cierre_sii_detalle", args=[imp])).status_code, 404)
        self.subir(4001)  # Se puede volver a subir el archivo correcto.
        self.assertTrue(DocumentoTributario.objects.filter(folio=4001).exists())

    def test_no_deshace_si_el_documento_tiene_cambios_posteriores(self):
        imp = self.subir(4002)
        doc = DocumentoTributario.objects.get(folio=4002)
        r = self.client.patch(reverse("cierre_documento", args=[doc.id]), {"comentario": "revisado"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        r = self.client.delete(reverse("cierre_sii_detalle", args=[imp]))
        self.assertEqual(r.status_code, 400, r.content)
        self.assertTrue(DocumentoTributario.objects.filter(folio=4002).exists())
        self.assertTrue(ImportacionSII.objects.filter(pk=imp).exists())


class BoletaVariosPedidosTests(CierreBase):
    def estado(self, pedido_id):
        return next(p for p in self.ventas()["pedidos"] if p["id"] == pedido_id)

    def compartir(self, **data):
        return self.client.post(reverse("cierre_documento_compartir"), data, format="json")

    def test_una_boleta_cubre_dos_pedidos(self):
        from .conciliacion import ventas_declaradas
        otro = self.crear_pedido().json()["id"]
        r = self.client.post(reverse("cierre_documentos"), {"pedido": self.pedido.id, "tipo": 39, "folio": 50,
                             "fecha_emision": self.fecha.isoformat(), "total": "48000"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        doc_id = r.json()["id"]
        self.assertEqual(self.estado(self.pedido.id)["estado_tributario"], "por_revisar")

        r = self.compartir(accion="agregar", pedido=otro, tipo=39, folio=50)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["pedidos_adicionales"], [otro])
        self.assertEqual(self.estado(self.pedido.id)["estado_tributario"], "emitido")
        self.assertEqual(self.estado(otro)["estado_tributario"], "emitido")
        self.assertEqual([d["id"] for d in self.estado(otro)["documentos"]], [doc_id])
        self.assertEqual(self.compartir(accion="agregar", pedido=otro, tipo=39, folio=50).status_code, 400)

        # Declarados ambos, la boleta suma una sola vez en el F29.
        r = self.client.post(reverse("cierre_declaracion"), {"mes": self.mes, "pedidos": [self.pedido.id, otro]}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        lineas, sin_documento, _ = ventas_declaradas(self.mes)
        self.assertEqual((len(lineas), sin_documento), (1, []))

        r = self.compartir(accion="quitar", pedido=otro, documento=doc_id)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.estado(otro)["estado_tributario"], "pendiente")

    def test_folio_existente_del_sii_no_se_duplica_y_se_asocia(self):
        f = self.fecha.strftime("%d/%m/%Y")
        archivo = csv(VENTAS_ENC, [1, 39, "Del Giro", "66.666.666-6", "", 33, f, f, 0, 840, 160, 1000])
        self.assertEqual(self.client.post(reverse("cierre_sii"), {"archivo": archivo, "operacion": "ventas"}).status_code, 201)
        r = self.client.post(reverse("cierre_documentos"), {"pedido": self.pedido.id, "tipo": 39, "folio": 33,
                             "fecha_emision": self.fecha.isoformat(), "total": "24000"}, format="json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("usa Asociar", r.json()["error"])
        r = self.compartir(accion="agregar", pedido=self.pedido.id, tipo=39, folio=33)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["pedido"], self.pedido.id)
        self.assertEqual(DocumentoTributario.objects.filter(tipo=39, folio=33).count(), 1)

    def test_no_comparte_si_el_pedido_ya_tiene_su_boleta(self):
        otro = self.crear_pedido().json()["id"]
        for pedido, folio in ((self.pedido.id, 60), (otro, 61)):
            r = self.client.post(reverse("cierre_documentos"), {"pedido": pedido, "tipo": 39, "folio": folio,
                                 "fecha_emision": self.fecha.isoformat(), "total": "24000"}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.compartir(accion="agregar", pedido=otro, tipo=39, folio=60).status_code, 400)
        self.assertEqual(self.compartir(accion="agregar", pedido=otro, tipo=39, folio=999).status_code, 400)


class AnticipoCarneTests(BaseFinanzas):
    def test_anticipo_suma_al_total_separado_del_credito_normal(self):
        r = self.client.post(reverse("crear_factura"), {
            "numero_factura": "200", "proveedor": self.proveedor.id, "fecha": "2026-09-10",
            "subtotal": 100000, "iva": 19000, "anticipo_iva": 5000, "total": 124000,
            "detalles": [{"producto": self.producto.id, "cantidad_kilos": 10, "cantidad_unidades": 5,
                          "costo_por_kilo": 10000}],
        }, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        fila = next(f for f in resumen_mensual()[0] if f["mes"] == "2026-09")
        self.assertEqual(fila["iva_credito_anticipo"], Decimal("5000"))
        self.assertEqual(fila["iva_credito"], Decimal("19000"))

    def test_editar_lineas_recalcula_anticipo(self):
        Factura.objects.filter(pk="100").update(anticipo_iva=8000, total=198400)
        r = self.client.put(reverse("actualizar_factura", args=["100"]), {
            "detalles": [{"producto": self.producto.id, "cantidad_kilos": 20, "cantidad_unidades": 10,
                          "costo_por_kilo": 9000}]}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        f = Factura.objects.get(pk="100")
        self.assertEqual((f.subtotal, f.iva, f.anticipo_iva, f.total),
                         (Decimal("180000"), Decimal("34200"), Decimal("9000"), Decimal("223200")))

    def test_configuracion_tasas(self):
        r = self.client.put(reverse("configuracion_contable"), {"tasa_anticipo_carne": "5", "tasa_iva": "19",
                                                                 "receptor_cobro": "empresa"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["receptor_cobro"], "empresa")
        self.assertEqual(self.client.put(reverse("configuracion_contable"), {"tasa_iva": "90"},
                                         format="json").status_code, 400)
