import tempfile
import unittest
from datetime import date
from pathlib import Path

from dba import chequeo
from dba.tests.fakes import CONTENEDORES, FakeDB, cfg

DF = "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/vdc 1000 100 900 10% /\n"


def db_ok():
    return FakeDB({
        "v$containers": CONTENEDORES, "cdb_data_files": [], "cdb_users": [], "cdb_scheduler_job_run_details": [],
        "cdb_unified_audit_trail": [], "cdb_services": [], "v$rman_backup_job_details": [],
        "v$recovery_file_dest": [], "v$recovery_area_usage": [], "v$diag_alert_ext": [],
        "blocking_session": [], "cdb_objects": [], "v$resource_limit": [], "v$asm_diskgroup": [],
        "gv$instance": [(1,)], "v$dataguard_config": [], "v$database": [("PRIMARY", "MAX")],
    })


class TestOrquestacion(unittest.TestCase):
    def test_todo_ok_devuelve_cero_y_cubre_los_chequeos(self):
        with tempfile.TemporaryDirectory() as d:
            hs = chequeo.ejecutar_todo(cfg(), db_ok(), lambda s: None, lambda cmd: DF, Path(d), date(2026, 11, 26))
        nombres = {h.chequeo for h in hs}
        self.assertEqual(nombres, {"particiones", "asm", "tablespaces", "passwords", "cuentas", "jobs", "logins_fallidos",
                                   "servicios", "backups", "fra", "alert_log", "bloqueos", "invalidos", "limites",
                                   "rac", "data_guard", "tendencia"})
        from dba.modelos import codigo_salida
        self.assertEqual(codigo_salida(hs), 0)

    def test_sin_conexion_al_cdb_omite_sql_y_es_critico(self):
        def conectar(servicio):
            raise RuntimeError("ORA-12541: TNS:no listener")
        with tempfile.TemporaryDirectory() as d:
            hs = chequeo.ejecutar_todo(cfg(), None, conectar, lambda cmd: DF, Path(d), date(2026, 11, 26))
        criticos = [h for h in hs if h.nivel == "CRITICO"]
        self.assertTrue(any("ORA-12541" in h.detalle for h in criticos))
        self.assertTrue(any(h.chequeo == "chequeos_sql" for h in criticos))
        self.assertTrue(any(h.chequeo == "particiones" and h.nivel == "OK" for h in hs))  # el SO sigue chequeándose

    def test_un_chequeo_que_explota_no_tumba_a_los_demas(self):
        db = db_ok()
        db.respuestas["cdb_unified_audit_trail"] = RuntimeError("ORA-00942: table or view does not exist")
        with tempfile.TemporaryDirectory() as d:
            hs = chequeo.ejecutar_todo(cfg(), db, lambda s: None, lambda cmd: DF, Path(d), date(2026, 11, 26))
        malos = [h for h in hs if h.chequeo == "logins_fallidos"]
        self.assertEqual(malos[0].nivel, "AVISO")
        self.assertIn("ORA-00942", malos[0].detalle)
        self.assertTrue(any(h.chequeo == "jobs" for h in hs))

    def test_args(self):
        a = chequeo.parsear_args(["--sin-correo", "--fecha", "2026-11-01", "--set", "umbrales.ventana_segundos=60"])
        self.assertTrue(a.sin_correo)
        self.assertEqual(a.fecha, date(2026, 11, 1))
        self.assertEqual(a.set, ["umbrales.ventana_segundos=60"])


if __name__ == "__main__":
    unittest.main()
