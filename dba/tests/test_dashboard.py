"""Tests del dashboard.html y del correo.html: contenido, orden, autocontención, sanitización y escenarios falsos."""
import re
import unittest
from datetime import date
from email.message import EmailMessage

from dba import chequeos as c
from dba import salidas, tendencia
from dba.escenarios import visuales
from dba.modelos import Hallazgo
from dba.tests.fakes import CONTENEDORES, FakeDB, cfg

FECHA = date(2026, 11, 26)
NOMBRES = ["limpio", "todo-ok", "multiples-criticos", "listener-caido", "muchos-hallazgos", "tendencia"]


def render(nombre):
    d = visuales.falso(nombre)
    cf = cfg()
    return (salidas.generar_html(d["hallazgos"], d["fecha"], cf, d["meta"], d["historico"]),
            salidas.generar_correo_html(d["hallazgos"], d["fecha"], cf, d["meta"]), d)


class TestEscenariosFalsos(unittest.TestCase):
    def test_cada_escenario_renderiza_los_dos_html(self):
        for n in NOMBRES:
            with self.subTest(n):
                html, correo, _ = render(n)
                self.assertTrue(html.startswith("<!DOCTYPE html>"))
                self.assertIn("</html>", html)
                self.assertTrue(correo.startswith("<!DOCTYPE html>"))
                self.assertIn("</html>", correo)

    def test_dashboard_es_autocontenido(self):
        for n in NOMBRES:
            with self.subTest(n):
                html, _, _ = render(n)
                for malo in ("http://", "https://", "<script", "<link", "@import", "<iframe", "src="):
                    self.assertNotIn(malo, html)

    def test_dashboard_tiene_tema_oscuro_impresion_y_viewport(self):
        html, _, _ = render("limpio")
        self.assertIn('<html lang="es"', html)
        self.assertIn('name="viewport"', html)
        self.assertIn('name="color-scheme" content="light dark"', html)
        self.assertIn("prefers-color-scheme: dark", html)
        self.assertIn("@media print", html)

    def test_correo_no_tiene_script_svg_ni_style(self):
        for n in NOMBRES:
            with self.subTest(n):
                _, correo, _ = render(n)
                bajo = correo.lower()
                for malo in ("<script", "<svg", "<style", "<link", "http://", "https://", "@import"):
                    self.assertNotIn(malo, bajo)
                self.assertIn('style="', correo)
                self.assertIn("dashboard.html", correo)

    def test_estado_global(self):
        esperado = {"limpio": "AVISO", "todo-ok": "OK", "multiples-criticos": "CRITICO",
                    "listener-caido": "CRITICO", "muchos-hallazgos": "CRITICO", "tendencia": "CRITICO"}
        for n, peor in esperado.items():
            with self.subTest(n):
                d = visuales.falso(n)
                ctx = salidas.construir_contexto(d["hallazgos"], d["fecha"], cfg(), d["meta"], d["historico"])
                self.assertEqual(ctx["peor"], peor)

    def test_criticos_van_antes_que_avisos_en_atencion(self):
        d = visuales.falso("multiples-criticos")
        ctx = salidas.construir_contexto(d["hallazgos"], d["fecha"], cfg(), d["meta"], d["historico"])
        niveles = [f["nivel"] for f in ctx["atencion"]]
        self.assertTrue(niveles)
        self.assertEqual(niveles, sorted(niveles, key=["CRITICO", "AVISO"].index))
        self.assertEqual(niveles[0], "CRITICO")

    def test_atencion_aparece_antes_que_las_areas_en_el_html(self):
        html, _, _ = render("multiples-criticos")
        self.assertLess(html.index("Requiere atención"), html.index('id="espacio"'))
        self.assertLess(html.index("ORA-00600"), html.index('id="espacio"'))

    def test_correo_lista_criticos_antes_que_avisos(self):
        _, correo, _ = render("multiples-criticos")
        self.assertLess(correo.index("ORA-00600"), correo.index("LAB_EXPIRA"))

    def test_todo_ok_no_tiene_filas_de_atencion(self):
        d = visuales.falso("todo-ok")
        ctx = salidas.construir_contexto(d["hallazgos"], d["fecha"], cfg(), d["meta"], d["historico"])
        self.assertEqual(ctx["atencion"], [])
        html, correo, _ = render("todo-ok")
        self.assertIn("Sin hallazgos", html)
        self.assertIn("Sin hallazgos", correo)

    def test_listener_caido_dice_que_no_hay_datos_y_por_que(self):
        html, correo, _ = render("listener-caido")
        self.assertIn("Sin datos de la base", html)
        self.assertIn("ORA-12541", html)
        self.assertIn("Sin datos de la base", correo)
        self.assertIn("ORA-12541", correo)

    def test_muchos_hallazgos_son_50_o_mas_filas_y_siguen_en_tabla(self):
        html, _, d = render("muchos-hallazgos")
        self.assertGreaterEqual(len(d["hallazgos"]), 50)
        self.assertGreaterEqual(html.count("<tr"), 50)
        self.assertIn('role="region"', html)

    def test_tendencia_dibuja_svg_con_series_y_tabla(self):
        html, correo, _ = render("tendencia")
        self.assertIn('<svg', html)
        self.assertIn('class="grafico-tendencia"', html)
        self.assertGreaterEqual(html.count("<polyline"), 2)
        self.assertIn("días hasta llenarse", html)
        self.assertNotIn("<svg", correo)

    def test_sin_historico_el_grafico_explica_por_que_no_hay(self):
        html, _, _ = render("limpio")
        self.assertNotIn('class="grafico-tendencia"', html)
        self.assertIn("Sin histórico suficiente", html)

    def test_se_escapa_el_html_hostil_en_ambos(self):
        hs = [Hallazgo("alert_log", "CDB", "CRITICO", "ORA-00600 <script>alert(1)</script>", 1, "<b>x</b>")]
        html = salidas.generar_html(hs, FECHA, cfg())
        correo = salidas.generar_correo_html(hs, FECHA, cfg())
        for doc in (html, correo):
            self.assertNotIn("<script>alert(1)", doc)
            self.assertIn("&lt;script&gt;", doc)
            self.assertNotIn("<b>x</b>", doc)

    def test_atencion_incluye_donde_valor_umbral_y_accion(self):
        hs = [Hallazgo("tablespaces", "PDB1", "CRITICO", "96.0 % usado", 96.0, "TS_X")]
        ctx = salidas.construir_contexto(hs, FECHA, cfg())
        f = ctx["atencion"][0]
        self.assertEqual(f["donde"], "PDB1 / TS_X")
        self.assertIn("96", f["valor"])
        self.assertIn("85", f["umbral"])
        self.assertIn("95", f["umbral"])
        self.assertIn("ALTER TABLESPACE", f["accion_sql"])
        self.assertIn("TS_X", f["accion_sql"])
        self.assertTrue(f["accion"])

    def test_pie_con_version_duracion_destinos_y_umbrales(self):
        html, _, _ = render("limpio")
        self.assertIn(salidas.VERSION, html)
        self.assertIn("Duración del chequeo", html)
        self.assertIn("FREEPDB1", html)  # destinos
        self.assertIn("tablespace_critico", html)  # umbrales usados

    def test_barras_de_tablespace_marcan_el_umbral(self):
        html, _, _ = render("multiples-criticos")
        self.assertIn('class="medidor"', html)
        self.assertIn("umbral-aviso", html)
        self.assertIn("umbral-critico", html)


class TestHostnameEnmascarado(unittest.TestCase):
    def _hs(self, **ov):
        db = FakeDB({"v$containers": CONTENEDORES,
                     "cdb_unified_audit_trail": [(4, "LAB_EXPIRA", "192.0.2.10", "srv-cliente-01", 3)]})
        return c.logins_fallidos(db, cfg(**ov))

    def test_por_defecto_se_oculta(self):
        d = self._hs()[0].detalle
        self.assertNotIn("srv-cliente-01", d)
        self.assertRegex(d, r"equipo cliente-[0-9a-f]{6}\b")

    def test_es_estable_para_el_mismo_host(self):
        self.assertEqual(self._hs()[0].detalle, self._hs()[0].detalle)

    def test_hosts_distintos_dan_hash_distinto(self):
        self.assertNotEqual(c.enmascarar_host("a"), c.enmascarar_host("b"))

    def test_se_puede_desactivar(self):
        d = self._hs(sanitizacion={"ocultar_hostnames": False})[0].detalle
        self.assertIn("srv-cliente-01", d)

    def test_el_html_final_no_trae_el_hostname(self):
        hs = self._hs()
        self.assertNotIn("srv-cliente-01", salidas.generar_html(hs, FECHA, cfg()))
        self.assertNotIn("srv-cliente-01", salidas.generar_correo_html(hs, FECHA, cfg()))


class TestCorreoMensaje(unittest.TestCase):
    def test_cuerpo_html_es_el_correo_y_el_dashboard_va_adjunto(self):
        hs = [Hallazgo("alert_log", "CDB", "CRITICO", "ORA-00600 x", 1, "ORA-00600")]
        msg = salidas.construir_correo("<html>CORREO</html>", hs, FECHA, cfg(),
                                       adjunto=("dashboard.html", "<html>DASH</html>"))
        self.assertIsInstance(msg, EmailMessage)
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), "<html>CORREO</html>")
        adjuntos = list(msg.iter_attachments())
        self.assertEqual([a.get_filename() for a in adjuntos], ["dashboard.html"])
        self.assertIn("DASH", adjuntos[0].get_content())


class TestEnvioConAdjunto(unittest.TestCase):
    def test_smtp_local_recibe_cuerpo_correo_y_adjunto_dashboard(self):
        import email
        import socket
        from email import policy

        from aiosmtpd.controller import Controller
        recibidos = []

        class Manejador:
            async def handle_DATA(self, server, session, envelope):
                recibidos.append(envelope.content)
                return "250 OK"

        s = socket.socket(); s.bind(("127.0.0.1", 0)); puerto = s.getsockname()[1]; s.close()
        ctl = Controller(Manejador(), hostname="127.0.0.1", port=puerto)
        ctl.start()
        try:
            c = cfg(correo={"puerto": puerto})
            d = visuales.falso("multiples-criticos")
            correo = salidas.generar_correo_html(d["hallazgos"], d["fecha"], c, d["meta"])
            dash = salidas.generar_html(d["hallazgos"], d["fecha"], c, d["meta"], d["historico"])
            salidas.enviar_correo(salidas.construir_correo(correo, d["hallazgos"], d["fecha"], c, ("dashboard.html", dash)), c)
        finally:
            ctl.stop()
        msg = email.message_from_bytes(recibidos[0], policy=policy.default)
        cuerpo = msg.get_body(("html",)).get_content()
        self.assertNotIn("<svg", cuerpo)
        self.assertIn("ORA-00600", cuerpo)
        adj = list(msg.iter_attachments())
        self.assertEqual([a.get_filename() for a in adj], ["dashboard.html"])
        self.assertIn("<svg", adj[0].get_content())


class TestSeriesTendencia(unittest.TestCase):
    def test_series_ordenadas_por_dias_y_con_proyeccion(self):
        hist = {("PDB1", "A"): [(date(2026, 11, d), 50.0 + 2 * d) for d in (20, 21, 22)],
                ("PDB1", "B"): [(date(2026, 11, d), 40.0 + 5 * (d - 20)) for d in (20, 21, 22)],
                ("PDB1", "C"): [(date(2026, 11, 20), 10.0), (date(2026, 11, 21), 10.0)]}
        hoy = [Hallazgo("tablespaces", "PDB1", "OK", "x", v, o) for o, v in (("A", 98.0), ("B", 70.0), ("C", 10.0))]
        s = tendencia.series(date(2026, 11, 26), hoy, hist)
        self.assertEqual([x["dias"] for x in s], sorted(x["dias"] for x in s))
        self.assertEqual({x["objeto"] for x in s}, {"A", "B"})  # C no crece
        self.assertEqual(s[0]["dias"], min(x["dias"] for x in s))
        self.assertEqual(s[0]["puntos"][-1], (date(2026, 11, 26), s[0]["puntos"][-1][1]))


if __name__ == "__main__":
    unittest.main()
