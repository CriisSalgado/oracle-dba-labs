"""Insights (portada), vistas del dashboard, diff desde ayer y correo-resumen."""
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from dba import insights, salidas, tendencia
from dba.escenarios import visuales
from dba.modelos import Hallazgo
from dba.tests.fakes import cfg

FECHA = date(2026, 11, 26)
H = Hallazgo
VISTAS = ["insights", "espacio", "seguridad", "disponibilidad", "rendimiento", "detalle"]


def fila(chequeo, destino, objeto, nivel):
    return {"chequeo": chequeo, "destino": destino, "objeto": objeto, "nivel": nivel, "valor": "", "detalle": "x"}


class TestDiffDesdeAyer(unittest.TestCase):
    def test_nuevo_resuelto_y_empeorado(self):
        ayer = [fila("tablespaces", "PDB1", "A", "AVISO"),       # resuelto (hoy OK)
                fila("tablespaces", "PDB1", "B", "AVISO"),       # empeoró (hoy CRITICO)
                fila("alert_log", "CDB", "ORA-01555", "OK")]
        hoy = [H("tablespaces", "PDB1", "OK", "ok", 10, "A"),
               H("tablespaces", "PDB1", "CRITICO", "mal", 97, "B"),
               H("alert_log", "CDB", "AVISO", "ORA-01555 x", 2, "ORA-01555"),   # nuevo (ayer OK)
               H("jobs", "PDB1", "AVISO", "ejecución FAILED", None, "X.J")]     # nuevo (no existía)
        d = insights.diff_desde_ayer(hoy, ayer)
        self.assertEqual({(x["chequeo"], x["objeto"]) for x in d["nuevos"]}, {("alert_log", "ORA-01555"), ("jobs", "X.J")})
        self.assertEqual([(x["objeto"], x["antes"], x["ahora"]) for x in d["resueltos"]], [("A", "AVISO", "OK")])
        self.assertEqual([(x["objeto"], x["antes"], x["ahora"]) for x in d["empeoraron"]], [("B", "AVISO", "CRITICO")])
        self.assertEqual(d["mejoraron"], [])

    def test_hallazgo_que_desaparece_cuenta_como_resuelto(self):
        d = insights.diff_desde_ayer([], [fila("jobs", "PDB1", "X.J", "AVISO")])
        self.assertEqual(len(d["resueltos"]), 1)

    def test_critico_a_aviso_es_mejoria(self):
        d = insights.diff_desde_ayer([H("fra", "-", "AVISO", "x", 85, "FRA")], [fila("fra", "-", "FRA", "CRITICO")])
        self.assertEqual([x["objeto"] for x in d["mejoraron"]], ["FRA"])

    def test_sin_csv_anterior_no_inventa_cambios(self):
        d = insights.diff_desde_ayer([H("fra", "-", "CRITICO", "x", 99, "FRA")], None)
        self.assertIsNone(d)

    def test_no_aplica_no_es_problema(self):
        d = insights.diff_desde_ayer([H("backups", "-", "NO_APLICA", "x")], [fila("backups", "-", "", "AVISO")])
        self.assertEqual(len(d["resueltos"]), 1)
        self.assertEqual(d["nuevos"], [])


class TestLeerAnterior(unittest.TestCase):
    def test_lee_el_dia_anterior_mas_reciente(self):
        with tempfile.TemporaryDirectory() as t:
            raiz = Path(t)
            for dia, nivel in (("2026-11-23", "OK"), ("2026-11-25", "AVISO"), ("2026-11-26", "CRITICO")):
                (raiz / dia).mkdir()
                salidas.escribir_csv(raiz / dia / "metricas.csv", date.fromisoformat(dia), [H("fra", "-", nivel, "x", 1, "FRA")])
            fecha, filas = tendencia.leer_anterior(raiz, FECHA)
            self.assertEqual(fecha, date(2026, 11, 25))
            self.assertEqual(filas[0]["nivel"], "AVISO")

    def test_sin_carpetas_devuelve_none(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(tendencia.leer_anterior(Path(t), FECHA))
        self.assertIsNone(tendencia.leer_anterior(Path("/no/existe/jamas"), FECHA))


def contexto(nombre):
    d = visuales.falso(nombre)
    return salidas.construir_contexto(d["hallazgos"], d["fecha"], cfg(), d["meta"], d["historico"], d.get("anterior")), d


def html(nombre):
    d = visuales.falso(nombre)
    return salidas.generar_html(d["hallazgos"], d["fecha"], cfg(), d["meta"], d["historico"], d.get("anterior"))


class TestInsights(unittest.TestCase):
    def test_top_3_riesgos_con_porque_y_criticos_primero(self):
        ctx, _ = contexto("multiples-criticos")
        r = ctx["insights"]["riesgos"]
        self.assertEqual(len(r), 3)
        self.assertEqual(r[0]["nivel"], "CRITICO")
        self.assertTrue(all(x["porque"] and x["donde"] for x in r))
        self.assertEqual([x["n"] for x in r], [1, 2, 3])

    def test_acciones_numeradas(self):
        ctx, _ = contexto("multiples-criticos")
        a = ctx["insights"]["acciones"]
        self.assertTrue(a)
        self.assertEqual([x["n"] for x in a], list(range(1, len(a) + 1)))
        self.assertTrue(all(x["texto"] for x in a))

    def test_pronostico_dice_que_se_llena_primero_y_en_cuantos_dias(self):
        ctx, _ = contexto("tendencia")
        p = ctx["insights"]["pronostico"]
        self.assertIn("TS_LLENO", p["texto"])
        self.assertRegex(p["texto"], r"~\d+ días")

    def test_sin_historico_no_hay_pronostico_y_lo_dice(self):
        ctx, _ = contexto("limpio")
        self.assertIsNone(ctx["insights"]["pronostico"])
        self.assertIn("Sin histórico suficiente", html("limpio"))

    def test_sparklines_de_los_3_tablespaces_mas_criticos(self):
        ctx, _ = contexto("tendencia")
        sp = ctx["insights"]["sparklines"]
        self.assertEqual(len(sp), 3)
        self.assertEqual(sp[0]["nombre"], "PDB1 / TS_LLENO")
        self.assertIn("<svg", str(sp[0]["svg"]))

    def test_cambios_desde_ayer_cuenta_1_nuevo_1_resuelto_1_empeorado(self):
        ctx, _ = contexto("cambios-desde-ayer")
        d = ctx["insights"]["diff"]
        self.assertEqual((len(d["nuevos"]), len(d["resueltos"]), len(d["empeoraron"])), (1, 1, 1))
        self.assertEqual(d["fecha_anterior"], "2026-11-25")
        h = html("cambios-desde-ayer")
        for palabra in ("Nuevos", "Resueltos", "Empeoraron"):
            self.assertIn(palabra, h)

    def test_sin_dia_anterior_el_diff_lo_aclara(self):
        self.assertIn("Sin datos de ayer", html("limpio"))


class TestCapacidadEnInsights(unittest.TestCase):
    def test_fs_sobrecomprometido_aparece_en_riesgos_y_acciones(self):
        ctx, d = contexto("fs-sobrecomprometido")
        self.assertIn("filesystems", [r["chequeo"] for r in ctx["insights"]["riesgos"]])
        a = [x for x in ctx["insights"]["acciones"] if x["chequeo"] == "filesystems"][0]
        self.assertIn("MAXSIZE", a["texto"])
        self.assertIn("sobrecomprometido", html("fs-sobrecomprometido"))
        self.assertEqual(ctx["peor"], "CRITICO")

    def test_next_mayor_aparece_con_la_accion_alter_database_datafile(self):
        ctx, _ = contexto("next-mayor-que-libre")
        a = [x for x in ctx["insights"]["acciones"] if x["chequeo"] == "next_mayor"][0]
        self.assertIn("AUTOEXTEND ON NEXT", a["sql"])
        self.assertIn("no puede extenderse", html("next-mayor-que-libre"))


class TestVistas(unittest.TestCase):
    def test_hay_seis_vistas_y_nav_con_enlace_a_cada_una(self):
        h = html("muchos-hallazgos")
        for v in VISTAS:
            self.assertRegex(h, rf'<section[^>]*class="vista"[^>]*id="{v}"|<section[^>]*id="{v}"[^>]*class="vista"')
            self.assertIn(f'href="#{v}"', h)

    def test_insights_es_la_vista_por_defecto(self):
        h = html("limpio")
        # primera vista en el DOM, visible sin :target; las demás ocultas hasta que su ancla sea el destino
        self.assertLess(h.index('id="insights"'), h.index('id="espacio"'))
        self.assertRegex(h, r"\.vista\{display:none\}")
        self.assertRegex(h, r"#insights\{display:block\}")
        self.assertRegex(h, r"\.vista:target\{display:block\}")
        self.assertIn(":has(.vista:target) #insights:not(:target){display:none}", h)

    def test_insights_va_primero_en_la_navegacion(self):
        h = html("limpio")
        nav = re.search(r'<nav[^>]*aria-label="Vistas".*?</nav>', h, re.S).group(0)
        self.assertEqual(re.findall(r'href="#(\w+)"', nav), VISTAS)

    def test_sin_js_y_autocontenido(self):
        for n in ("limpio", "cambios-desde-ayer", "autoextend-disco-lleno"):
            h = html(n)
            for malo in ("<script", "http://", "https://", "<link", "@import", "src="):
                self.assertNotIn(malo, h)

    def test_imprime_todas_las_vistas(self):
        h = html("limpio")
        self.assertRegex(h, r"@media print\{[^@]*\.vista\{display:block!important\}")

    def test_detalle_se_filtra_por_nivel_con_checkboxes(self):
        h = html("muchos-hallazgos")
        for n in ("CRITICO", "AVISO", "OK", "NO_APLICA"):
            self.assertIn(f'id="f-{n}"', h)
        self.assertIn('type="checkbox"', h)
        self.assertIn("#f-OK:not(:checked)", h)

    def test_navegacion_accesible_por_teclado_enlaces_nativos(self):
        h = html("limpio")
        self.assertNotIn("tabindex=\"-1\"", h)
        self.assertIn("<nav", h)

    def test_cada_hallazgo_esta_en_una_vista_de_area_y_en_detalle(self):
        d = visuales.falso("multiples-criticos")
        h = html("multiples-criticos")
        detalle = h[h.index('id="detalle"'):]
        self.assertGreaterEqual(detalle.count("<tr"), len([x for x in d["hallazgos"]]))

    def test_unidades_legibles_en_espacio_y_pie_aclara_1024(self):
        h = html("autoextend-disco-lleno")
        self.assertRegex(h, r"\d,\d GB")
        self.assertIn("1 GB = 1024 MB", h)


class TestCorreoResumen(unittest.TestCase):
    def correo(self, n):
        d = visuales.falso(n)
        return salidas.generar_correo_html(d["hallazgos"], d["fecha"], cfg(), d["meta"], d.get("anterior"), d["historico"])

    def test_es_un_resumen_de_insights(self):
        c = self.correo("cambios-desde-ayer")
        for t in ("Desde ayer", "Principales riesgos", "Acciones prioritarias"):
            self.assertIn(t, c)
        self.assertNotIn("<svg", c)
        self.assertNotIn("<style", c)
        self.assertNotIn("<script", c)

    def test_pronostico_en_el_correo(self):
        self.assertIn("TS_LLENO", self.correo("tendencia"))


if __name__ == "__main__":
    unittest.main()
