import unittest
from pathlib import Path
import tempfile

from dba import config
from dba.modelos import Hallazgo, codigo_salida, peor_nivel


class TestModelos(unittest.TestCase):
    def h(self, nivel):
        return Hallazgo("x", "d", nivel, "detalle")

    def test_exit_0_si_todo_ok_o_no_aplica(self):
        self.assertEqual(codigo_salida([self.h("OK"), self.h("NO_APLICA")]), 0)

    def test_exit_1_con_aviso(self):
        self.assertEqual(codigo_salida([self.h("OK"), self.h("AVISO")]), 1)

    def test_exit_2_con_critico(self):
        self.assertEqual(codigo_salida([self.h("AVISO"), self.h("CRITICO")]), 2)

    def test_peor_nivel_vacio_es_ok(self):
        self.assertEqual(peor_nivel([]), "OK")

    def test_nivel_invalido_falla(self):
        with self.assertRaises(ValueError):
            Hallazgo("x", "d", "MEDIO", "detalle")


class TestConfig(unittest.TestCase):
    def test_carga_toml_y_umbrales(self):
        c = config.cargar()
        self.assertEqual(c["umbrales"]["tablespace_aviso"], 85)
        self.assertEqual(c["umbrales"]["tablespace_critico"], 95)
        self.assertIn("PDB1", c["destino"]["pdbs"])

    def test_overrides_se_mezclan_en_profundidad(self):
        c = config.cargar(overrides={"umbrales": {"tablespace_aviso": 50}})
        self.assertEqual(c["umbrales"]["tablespace_aviso"], 50)
        self.assertEqual(c["umbrales"]["tablespace_critico"], 95)

    def test_parsear_set(self):
        self.assertEqual(config.parsear_set("umbrales.ventana_segundos=60"), {"umbrales": {"ventana_segundos": 60}})
        self.assertEqual(config.parsear_set("chequeos.backup_requerido=true"), {"chequeos": {"backup_requerido": True}})

    def test_env_lee_password_sin_comillas(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text('# c\nORACLE_PWD="abc"\nORACLE_PDB=X\n')
            self.assertEqual(config.cargar_env(p)["ORACLE_PWD"], "abc")

    def test_toml_no_tiene_claves_de_contrasena(self):
        prohibidas = {"password", "pwd", "clave", "contrasena", "secret", "token"}
        c = config.cargar()
        claves = {k.lower() for sec in c.values() for k in sec}
        self.assertFalse(claves & prohibidas)


class TestPrefijoExecComoTexto(unittest.TestCase):
    def test_set_acepta_el_prefijo_como_texto_y_lo_parte_en_palabras(self):
        ov = config.parsear_set("so.exec_prefijo=docker exec mi-oracle")
        self.assertEqual(config.cargar(overrides=ov)["so"]["exec_prefijo"], ["docker", "exec", "mi-oracle"])

    def test_la_lista_del_toml_queda_igual(self):
        self.assertEqual(config.cargar()["so"]["exec_prefijo"], ["container", "exec", "oracle-free"])


class TestPrefijoPorEntorno(unittest.TestCase):
    def test_dba_exec_prefijo_cambia_el_contenedor_para_todos_los_comandos(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"DBA_EXEC_PREFIJO": "docker exec otro"}):
            self.assertEqual(config.cargar()["so"]["exec_prefijo"], ["docker", "exec", "otro"])

    def test_set_explicito_gana_a_la_variable(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"DBA_EXEC_PREFIJO": "docker exec otro"}):
            ov = config.parsear_set("so.exec_prefijo=podman exec uno")
            self.assertEqual(config.cargar(overrides=ov)["so"]["exec_prefijo"], ["podman", "exec", "uno"])


class TestCredencialesPorEntorno(unittest.TestCase):
    def test_oracle_pwd_de_la_variable_de_entorno_gana_al_archivo(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("ORACLE_PWD=del-archivo\n")
            with mock.patch.dict(os.environ, {"ORACLE_PWD": "del-entorno"}):
                self.assertEqual(config.cargar_env(env)["ORACLE_PWD"], "del-entorno")
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(config.cargar_env(env)["ORACLE_PWD"], "del-archivo")

    def test_sin_archivo_ni_variable_no_hay_clave(self):
        import os
        from pathlib import Path
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(config.cargar_env(Path("/no/existe/.env")), {})


if __name__ == "__main__":
    unittest.main()
