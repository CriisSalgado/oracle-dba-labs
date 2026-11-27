import tempfile
import threading
import unittest
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from dba import salidas, tendencia
from dba.modelos import Hallazgo
from dba.tests.fakes import cfg


def h_ts(pct, objeto="TS_X", destino="PDB1"):
    return Hallazgo("tablespaces", destino, "OK", "x", pct, objeto)


def escribe_csv(raiz: Path, fecha: str, hallazgos):
    d = raiz / fecha
    d.mkdir(parents=True)
    salidas.escribir_csv(d / "metricas.csv", date.fromisoformat(fecha), hallazgos)


class TestTendencia(unittest.TestCase):
    def test_dias_hasta_llenarse_lineal(self):
        pts = [(date(2026, 11, 1), 80.0), (date(2026, 11, 2), 82.0), (date(2026, 11, 3), 84.0)]
        self.assertAlmostEqual(tendencia.dias_hasta_llenarse(pts), 8.0)  # (100-84)/2

    def test_sin_crecimiento_es_none(self):
        pts = [(date(2026, 11, 1), 50.0), (date(2026, 11, 2), 50.0)]
        self.assertIsNone(tendencia.dias_hasta_llenarse(pts))

    def test_decreciente_es_none(self):
        pts = [(date(2026, 11, 1), 50.0), (date(2026, 11, 2), 40.0)]
        self.assertIsNone(tendencia.dias_hasta_llenarse(pts))

    def test_un_solo_punto_es_none(self):
        self.assertIsNone(tendencia.dias_hasta_llenarse([(date(2026, 11, 1), 50.0)]))

    def test_dias_irregulares_usan_la_fecha_real(self):
        pts = [(date(2026, 11, 1), 60.0), (date(2026, 11, 5), 80.0)]  # 5 %/dia
        self.assertAlmostEqual(tendencia.dias_hasta_llenarse(pts), 4.0)

    def test_leer_historico_de_tres_csv_sinteticos(self):
        with tempfile.TemporaryDirectory() as d:
            raiz = Path(d)
            for f, p in [("2026-11-01", 80), ("2026-11-02", 82), ("2026-11-03", 84)]:
                escribe_csv(raiz, f, [h_ts(p), Hallazgo("jobs", "PDB1", "OK", "x")])
            hist = tendencia.leer_historico(raiz, date(2026, 11, 4), 14)
            self.assertEqual(list(hist), [("PDB1", "TS_X")])
            self.assertEqual([p for _, p in hist[("PDB1", "TS_X")]], [80.0, 82.0, 84.0])

    def test_leer_historico_respeta_la_ventana_y_excluye_hoy_y_futuro(self):
        with tempfile.TemporaryDirectory() as d:
            raiz = Path(d)
            for f in ["2026-10-01", "2026-11-03", "2026-11-04", "2026-11-05"]:
                escribe_csv(raiz, f, [h_ts(10)])
            hist = tendencia.leer_historico(raiz, date(2026, 11, 4), 14)
            self.assertEqual([f for f, _ in hist[("PDB1", "TS_X")]], [date(2026, 11, 3)])

    def test_leer_historico_sin_carpeta(self):
        self.assertEqual(tendencia.leer_historico(Path("/no/existe"), date(2026, 11, 4), 14), {})

    def test_chequeo_estima_n_dias_con_3_csv_mas_hoy(self):
        # historico 80, 82, 84 + hoy 86 -> 2 %/dia -> 7 dias -> CRITICO (<= 7)
        hist = {("PDB1", "TS_X"): [(date(2026, 11, d), 80.0 + 2 * (d - 1)) for d in (1, 2, 3)]}
        hs = tendencia.tendencia(cfg(), date(2026, 11, 4), [h_ts(86)], hist)
        self.assertEqual(len(hs), 1)
        self.assertEqual(hs[0].chequeo, "tendencia")
        self.assertAlmostEqual(hs[0].valor, 7.0)
        self.assertEqual(hs[0].nivel, "CRITICO")
        self.assertIn("7 días", hs[0].detalle)

    def test_chequeo_aviso_entre_7_y_30_dias(self):
        hist = {("PDB1", "TS_X"): [(date(2026, 11, 1), 60.0), (date(2026, 11, 2), 61.0)]}
        hs = tendencia.tendencia(cfg(), date(2026, 11, 3), [h_ts(62)], hist)  # 1 %/dia, 38 dias -> OK
        self.assertEqual(hs[0].nivel, "OK")
        hist = {("PDB1", "TS_X"): [(date(2026, 11, 1), 60.0), (date(2026, 11, 2), 62.0)]}
        hs = tendencia.tendencia(cfg(), date(2026, 11, 3), [h_ts(64)], hist)  # 2 %/dia, 18 dias
        self.assertEqual(hs[0].nivel, "AVISO")

    def test_sin_historico_es_no_aplica(self):
        hs = tendencia.tendencia(cfg(), date(2026, 11, 3), [h_ts(62)], {})
        self.assertEqual([h.nivel for h in hs], ["NO_APLICA"])

    def test_tablespace_estable_no_genera_hallazgo_malo(self):
        hist = {("PDB1", "TS_X"): [(date(2026, 11, 1), 50.0), (date(2026, 11, 2), 50.0)]}
        hs = tendencia.tendencia(cfg(), date(2026, 11, 3), [h_ts(50)], hist)
        self.assertEqual(hs[0].nivel, "OK")
        self.assertIn("sin crecimiento", hs[0].detalle)


class TestSalidas(unittest.TestCase):
    HS = [
        Hallazgo("tablespaces", "PDB1", "AVISO", "90.6 % usado", 90.6, "TS_LLENO"),
        Hallazgo("alert_log", "CDB", "CRITICO", "ORA-00600 <script>alert(1)</script>", 1, "ORA-00600"),
        Hallazgo("jobs", "PDB1", "OK", "sin jobs"),
        Hallazgo("asm", "-", "NO_APLICA", "sin ASM"),
    ]

    def test_csv_tiene_cabecera_y_filas(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.csv"
            salidas.escribir_csv(p, date(2026, 11, 26), self.HS)
            lineas = p.read_text().splitlines()
            self.assertEqual(lineas[0], "fecha,chequeo,destino,objeto,nivel,valor,detalle")
            self.assertEqual(len(lineas), 1 + len(self.HS))
            self.assertIn("2026-11-26,tablespaces,PDB1,TS_LLENO,AVISO,90.6", lineas[1])

    def test_html_resume_ordena_y_escapa(self):
        html = salidas.generar_html(self.HS, date(2026, 11, 26))
        self.assertIn("CRITICO", html)
        self.assertIn("TS_LLENO", html)
        self.assertLess(html.index("ORA-00600"), html.index("TS_LLENO"))  # critico antes que aviso
        self.assertLess(html.index("TS_LLENO"), html.index("sin jobs"))
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        self.assertNotIn("<script", html)

    def test_asunto_con_el_peor_nivel(self):
        msg = salidas.construir_correo("<html>x</html>", self.HS, date(2026, 11, 26), cfg())
        self.assertIsInstance(msg, EmailMessage)
        self.assertIn("CRITICO", msg["Subject"])
        self.assertIn("2026-11-26", msg["Subject"])
        self.assertEqual(msg["To"], "dba@example.test")
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), "<html>x</html>")

    def test_envio_real_a_un_servidor_smtp_local(self):
        from aiosmtpd.controller import Controller
        recibidos = []

        class Manejador:
            async def handle_DATA(self, server, session, envelope):
                recibidos.append(envelope.content.decode("utf-8", "replace"))
                return "250 OK"

        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); puerto = s.getsockname()[1]; s.close()
        ctl = Controller(Manejador(), hostname="127.0.0.1", port=puerto)
        ctl.start()
        try:
            c = cfg(correo={"puerto": puerto})
            msg = salidas.construir_correo("<html>hola</html>", self.HS, date(2026, 11, 26), c)
            salidas.enviar_correo(msg, c)
        finally:
            ctl.stop()
        self.assertEqual(len(recibidos), 1)
        self.assertIn("CRITICO", recibidos[0])

    def test_envio_sin_servidor_lanza(self):
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); puerto = s.getsockname()[1]; s.close()
        c = cfg(correo={"puerto": puerto})
        msg = salidas.construir_correo("x", self.HS, date(2026, 11, 26), c)
        with self.assertRaises(OSError):
            salidas.enviar_correo(msg, c)


if __name__ == "__main__":
    unittest.main()
