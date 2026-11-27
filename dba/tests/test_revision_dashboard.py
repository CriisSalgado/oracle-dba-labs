"""Correcciones de la revisión del dashboard: singular/plural, MAXSIZE ilimitado y acción con autoextend."""
import unittest
from datetime import date

from dba import chequeos as c
from dba import salidas
from dba.modelos import Hallazgo
from dba.tests.fakes import CONTENEDORES, MB, FakeDB, cfg

ILIMITADO = 35184372064256  # maxbytes de un bigfile con autoextend sin MAXSIZE (medido en el lab)


class TestVezVeces(unittest.TestCase):
    Q = "v$diag_alert_ext"

    def test_una_vez_en_singular(self):
        hs = c.alert_log(FakeDB({self.Q: [("ORA-00600: x\n",)]}), cfg())
        self.assertIn("1 vez en el alert log", hs[0].detalle)
        self.assertNotIn("veces", hs[0].detalle)

    def test_varias_veces_en_plural(self):
        hs = c.alert_log(FakeDB({self.Q: [("ORA-01555: a\n",), ("ORA-01555: b\n",)]}), cfg())
        self.assertIn("2 veces en el alert log", hs[0].detalle)

    def test_nunca_vez_barra_veces(self):
        import inspect
        self.assertNotIn("vez/veces", inspect.getsource(c))


class TestMaxsizeIlimitado(unittest.TestCase):
    """Criterio 2026-11-27: MAXSIZE UNLIMITED NO significa 'nunca alarma'; la capacidad real la limita el disco."""
    GB = 1024 * MB

    def db(self, filas, libres):
        return FakeDB({"v$containers": CONTENEDORES, "cdb_data_files": filas, "cdb_free_space": libres, "v$asm_diskgroup": []})

    def fila(self, ts="SYSTEM", bytes_=300 * MB, maxb=ILIMITADO, big="YES"):
        return (3, ts, f"/opt/oracle/oradata/FREE/{ts.lower()}01.dbf", bytes_, maxb, "YES", 128, big, 8192, 0)

    def df(self, libre):
        def f(cmd):
            return "Filesystem 1024-blocks Used Available Capacity Mounted on\n" + \
                f"/dev/vdb 524288000 1 {libre // 1024} 1% /opt/oracle/oradata\n"
        return f

    def hallazgo(self, libre_fs=500 * GB, libre_ts=6 * MB, **kw):
        return c.tablespaces(self.db([self.fila(**kw)], [(3, kw.get("ts", "SYSTEM"), libre_ts)]), cfg(), self.df(libre_fs))[0]

    def test_unlimited_con_disco_de_sobra_no_alarma_y_dice_el_limite_real(self):
        h = self.hallazgo()
        self.assertTrue(h.ilimitado)
        self.assertEqual(h.nivel, "OK")
        self.assertIn("limitado por disco", h.detalle)
        self.assertNotIn("sin límite", h.detalle)
        self.assertNotIn("35184372064256", h.detalle)

    def test_unlimited_con_el_disco_casi_lleno_si_alarma(self):
        h = self.hallazgo(libre_fs=10 * MB, libre_ts=1 * MB)    # 299 MB usados de 310 MB posibles = 96 %
        self.assertEqual(h.nivel, "CRITICO")

    def test_porcentaje_respecto_al_tamano_actual_queda_en_pct_actual(self):
        self.assertAlmostEqual(self.hallazgo().pct_actual, 98.0, places=1)

    def test_con_maxsize_finito_sigue_igual(self):
        h = c.tablespaces(self.db([(4, "TS_AUTOEXT", "/opt/oracle/oradata/FREE/a.dbf", 10 * MB, 20 * MB, "YES", 128, "YES", 8192, 0)],
                                  [(4, "TS_AUTOEXT", int(-8.4 * MB))]), cfg(), self.df(500 * self.GB))[0]
        self.assertFalse(h.ilimitado)
        self.assertEqual(h.nivel, "AVISO")
        self.assertIn("MAXSIZE (20 MB)", h.detalle)
        self.assertTrue(h.autoextend)
        self.assertEqual(h.archivo, "/opt/oracle/oradata/FREE/a.dbf")

    def test_la_consulta_trae_bigfile_y_block_size_para_el_tope_real(self):
        self.assertIn("bigfile", c.SQL_DATAFILES.lower())
        self.assertIn("block_size", c.SQL_DATAFILES.lower())


class TestAccionAutoextend(unittest.TestCase):
    def accion(self, **kw):
        h = Hallazgo("tablespaces", "PDB1", "AVISO", "x", 90.0, "TS_X", **kw)
        return salidas._accion(h)[1]

    def test_con_autoextend_sube_el_maxsize_del_datafile_real(self):
        sql = self.accion(autoextend=True, archivo="/oradata/ts_x01.dbf")
        self.assertIn("ALTER DATABASE DATAFILE '/oradata/ts_x01.dbf' AUTOEXTEND ON", sql)
        self.assertIn("MAXSIZE", sql)
        self.assertNotIn("ADD DATAFILE", sql)

    def test_sin_nombre_de_archivo_usa_un_marcador_claro(self):
        sql = self.accion(autoextend=True)
        self.assertIn("'<archivo>'", sql)
        self.assertIn("MAXSIZE", sql)

    def test_sin_autoextend_mantiene_add_datafile(self):
        self.assertIn("ADD DATAFILE", self.accion(autoextend=False))

    def test_la_tendencia_hereda_la_accion_del_tablespace(self):
        from dba import tendencia
        origen = Hallazgo("tablespaces", "PDB1", "OK", "x", 60.0, "TS_X", archivo="/f.dbf", autoextend=True)
        hist = {("PDB1", "TS_X"): [(date(2026, 11, 24), 50.0), (date(2026, 11, 25), 55.0)]}
        t = tendencia.tendencia(cfg(), date(2026, 11, 26), [origen], hist)[0]
        self.assertIn("ALTER DATABASE DATAFILE '/f.dbf'", salidas._accion(t)[1])


class TestAccionesDeCapacidad(unittest.TestCase):
    def test_next_mayor_propone_bajar_el_next_del_datafile(self):
        h = Hallazgo("next_mayor", "PDB1", "AVISO", "x", None, "TS_X", archivo="/oradata/ts_x01.dbf")
        texto, sql = salidas._accion(h)
        self.assertIn("ALTER DATABASE DATAFILE '/oradata/ts_x01.dbf' AUTOEXTEND ON NEXT", sql)
        self.assertIn("NEXT", texto)

    def test_filesystem_sobrecomprometido_propone_ampliar_mover_o_fijar_maxsize(self):
        h = Hallazgo("filesystems", "so", "AVISO", "x", 40.0, "/opt/oracle/oradata", datos={"sobrecomprometido": True})
        texto, sql = salidas._accion(h)
        for palabra in ("ampliar", "mover", "MAXSIZE"):
            self.assertIn(palabra, texto)
        self.assertIn("cdb_data_files", sql)

    def test_next_y_filesystems_estan_en_el_area_espacio_y_tienen_impacto(self):
        espacio = dict((k, cs) for k, _, cs in salidas.AREAS)["espacio"]
        self.assertIn("next_mayor", espacio)
        self.assertIn("next_mayor", salidas.IMPACTO)
        self.assertIn("filesystems", salidas.IMPACTO)


if __name__ == "__main__":
    unittest.main()
