import unittest

from dba.escenarios import definiciones
from dba.escenarios.modelo import Esperado, conjunto_no_ok, verificar
from dba.modelos import Hallazgo


def h(nivel="AVISO", chequeo="tablespaces", destino="PDB1", objeto="TS_X", detalle="90 % usado"):
    return Hallazgo(chequeo, destino, nivel, detalle, None, objeto)


class TestVerificar(unittest.TestCase):
    def test_coincide(self):
        ok, obtenido = verificar([h()], Esperado("tablespaces", "PDB1", "TS_X", "AVISO"))
        self.assertTrue(ok)
        self.assertIn("90 % usado", obtenido)

    def test_nivel_distinto_falla_y_lo_dice(self):
        ok, obtenido = verificar([h("OK")], Esperado("tablespaces", "PDB1", "TS_X", "AVISO"))
        self.assertFalse(ok)
        self.assertIn("OK", obtenido)

    def test_no_aparece(self):
        ok, obtenido = verificar([h(objeto="OTRO")], Esperado("tablespaces", "PDB1", "TS_X", "AVISO"))
        self.assertFalse(ok)
        self.assertIn("no apareció", obtenido)

    def test_objeto_comodin(self):
        ok, _ = verificar([h(objeto="sid 55")], Esperado("tablespaces", "PDB1", None, "AVISO"))
        self.assertTrue(ok)

    def test_detalle_contiene(self):
        e = Esperado("tablespaces", "PDB1", "TS_X", "AVISO", detalle_contiene="127.0.0.1")
        self.assertFalse(verificar([h()], e)[0])
        self.assertTrue(verificar([h(detalle="IP 127.0.0.1")], e)[0])

    def test_ok_esperado_exige_presencia(self):
        self.assertTrue(verificar([h("OK")], Esperado("tablespaces", "PDB1", "TS_X", "OK"))[0])
        self.assertFalse(verificar([], Esperado("tablespaces", "PDB1", "TS_X", "OK"))[0])

    def test_conjunto_no_ok(self):
        hs = [h("OK"), h("AVISO"), h("NO_APLICA", objeto="Z"), h("CRITICO", objeto="Y")]
        self.assertEqual(conjunto_no_ok(hs), {("tablespaces", "PDB1", "TS_X", "AVISO"), ("tablespaces", "PDB1", "Y", "CRITICO")})


class TestDefiniciones(unittest.TestCase):
    def test_hay_19_escenarios_con_ids_unicos_y_estructura_completa(self):
        esc = definiciones.ESCENARIOS
        self.assertEqual([e.id for e in esc], list(range(1, 20)))
        for e in esc:
            self.assertTrue(e.fases, e.id)
            self.assertTrue(callable(e.revertir), e.id)
            for f in e.fases:
                self.assertTrue(callable(f.accion), e.id)
                self.assertTrue(f.esperado, e.id)

    def test_el_escenario_1_tiene_dos_fases_aviso_y_critico(self):
        e = definiciones.ESCENARIOS[0]
        self.assertEqual([f.esperado[0].nivel for f in e.fases], ["AVISO", "CRITICO"])


DF = ("Filesystem 1024-blocks Used Available Capacity Mounted on\n"
      "/dev/vdb 1000000 1 999999 1% /opt/oracle/oradata\n")


class TestSimulaciones(unittest.TestCase):
    def test_df_con_libre_cambia_solo_el_disponible_de_las_rutas_pedidas(self):
        falso = definiciones.df_con_libre(lambda cmd: DF, 5 * 1024 * 1024)
        self.assertIn(" 5120 ", falso(["container", "exec", "oracle-free", "df", "-P", "/opt/oracle/oradata/FREE"]).splitlines()[1])
        self.assertEqual(falso(["container", "exec", "oracle-free", "df", "-P"]), DF)       # df sin rutas (particiones) no se toca

    def test_db_asm_simulado_agrega_diskgroup_y_datafile_sin_tocar_lo_real(self):
        from dba import chequeos
        from dba.tests.fakes import FakeDB
        real = FakeDB({"v$containers": [(5, "PDB2")]})
        real.respuestas[chequeos.SQL_DATAFILES] = [(5, "SYSTEM", "/x/system01.dbf", 1, 1, "NO", 0, "NO", 8192, 0)]
        real.respuestas[chequeos.SQL_LIBRE] = [(5, "SYSTEM", 0)]
        sim = definiciones.DBConASMSimulado(real)
        nombres = [f[2] for f in sim.filas(chequeos.SQL_DATAFILES)]
        self.assertEqual(nombres, ["/x/system01.dbf", "+DATA/FREE/DATAFILE/ts_asm_sim.259.1"])
        self.assertEqual(sim.filas(chequeos.SQL_ASM_USABLE), [("DATA", 1200, 300)])
        self.assertEqual(sim.filas(chequeos.SQL_LIBRE)[-1][:2], (5, "TS_ASM_SIM"))

    def test_los_escenarios_nuevos_estan_en_la_lista(self):
        titulos = " ".join(e.titulo for e in definiciones.ESCENARIOS[13:])
        for t in ("disco", "Smallfile", "SIMULADO", "ayer", "sobrecomprometido", "NEXT"):
            self.assertIn(t, titulos)


if __name__ == "__main__":
    unittest.main()
