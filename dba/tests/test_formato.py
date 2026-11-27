"""Convención de números visibles: MB/GB/TB legibles y coma decimal en TODO (particiones, ASM, FRA, duración, días, %)."""
import re
import unittest
from datetime import date

from dba import capacidad as cap
from dba import chequeos as c
from dba import salidas
from dba.escenarios import visuales
from dba.modelos import Hallazgo
from dba.tests.fakes import FakeDB, cfg

PUNTO_DECIMAL = re.compile(r"\d\.\d")
IP = re.compile(r"\d+\.\d+\.\d+\.\d+")
MB = 1024 * 1024


def visibles(nombre):
    """Todos los textos con números que el dashboard o el correo muestran de un escenario falso."""
    d = visuales.falso(nombre)
    ctx = salidas.construir_contexto(d["hallazgos"], d["fecha"], cfg(), d["meta"], d["historico"], d.get("anterior"))
    textos = [h.detalle for h in d["hallazgos"]]
    textos += [ctx["duracion"], ctx["insights"]["pronostico"]["texto"] if ctx["insights"]["pronostico"] else ""]
    for f in ctx["todas"]:
        textos += [f["valor"], f["umbral"], f["detalle"]]
    for r in ctx["insights"]["riesgos"]:
        textos += [r["detalle"], r["valor"]]
    for m in ctx["medidores"]:
        textos += [m["txt"], m["detalle"]]
    for s in ctx["sistemas"]:
        textos += [s["libre"], s["total"]]
    if ctx["tendencia"]:
        textos += [t["hoy"] + " " + t["ritmo"] + " " + t["dias"] for t in ctx["tendencia"]["filas"]]
    textos += [s["hoy"] for s in ctx["insights"]["sparklines"]]
    return [IP.sub("IP", t) for t in textos]


class TestNumeroLegible(unittest.TestCase):
    def test_numero_usa_coma(self):
        self.assertEqual(cap.numero(11.8), "11,8")
        self.assertEqual(cap.numero(2.0, 1), "2,0")
        self.assertEqual(cap.numero(3.594, 2), "3,59")

    def test_kb_legibles(self):
        self.assertEqual(cap.kb_legibles(500000 * 1024), "488,3 GB")


class TestChequeosConUnidadesLegibles(unittest.TestCase):
    def test_particiones_dice_gb_no_mb_crudos(self):
        df = "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/vdb 512000000 501760000 10240000 98% /opt/oracle/oradata\n"
        h = c.particiones(cfg(), lambda cmd: df)[0]
        self.assertIn("al 98 % de 488,3 GB", h.detalle)
        self.assertNotIn("MB", h.detalle)

    def test_asm_en_unidades_legibles_y_coma(self):
        db = FakeDB({"v$asm_diskgroup": [("DATA", 100 * 1024, 5 * 1024, "MOUNTED")]})
        h = c.asm(db, cfg())[0]
        self.assertIn("95,0 %", h.detalle)
        self.assertIn("5,0 GB libres", h.detalle)

    def test_fra_con_coma(self):
        db = FakeDB({"v$recovery_file_dest": [("/fra", 100 * MB, 85 * MB, 0)], "v$recovery_area_usage": [("ARCHIVED LOG", 60.5, 0)]})
        h = c.fra(db, cfg())[0]
        self.assertIn("85,0 %", h.detalle)
        self.assertIn("ARCHIVED LOG 60,5 %", h.detalle)

    def test_password_dias_con_coma(self):
        from dba.tests.fakes import CONTENEDORES
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_users": [(4, "LAB_EXPIRA", 1.99)]})
        self.assertIn("vence en 2,0 días", c.passwords(db, cfg())[0].detalle)


class TestSalidasConComa(unittest.TestCase):
    def test_duracion_con_coma(self):
        ctx = salidas.construir_contexto([], date(2026, 11, 26), cfg(), {"duracion_seg": 11.8})
        self.assertEqual(ctx["duracion"], "11,8 s")

    def test_valor_de_passwords_y_backups_con_coma(self):
        v = lambda h: salidas._valor(h)
        self.assertEqual(v(Hallazgo("passwords", "PDB1", "AVISO", "x", 1.99, "U")), "2,0 días")
        self.assertEqual(v(Hallazgo("backups", "-", "OK", "x", 26.5, "")), "26,5 h")

    def test_ningun_escenario_muestra_punto_decimal(self):
        for n in visuales.NOMBRES:
            with self.subTest(n):
                malos = [t for t in visibles(n) if PUNTO_DECIMAL.search(t)]
                self.assertEqual(malos, [])


if __name__ == "__main__":
    unittest.main()
