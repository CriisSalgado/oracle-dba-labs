import unittest

from dba import chequeos as c
from dba.tests.fakes import CONTENEDORES, MB, FakeDB, cfg


def niveles(hs):
    return sorted({(h.objeto, h.nivel) for h in hs})


def solo(hs, nivel):
    return [h for h in hs if h.nivel == nivel]


def df_falso(libre):
    """df -P de un solo directorio con `libre` bytes disponibles en /opt/oracle/oradata."""
    def f(cmd):
        kb = libre // 1024
        return ("Filesystem 1024-blocks Used Available Capacity Mounted on\n"
                + "\n".join(f"/dev/vdb 524288000 1 {kb} 1% /opt/oracle/oradata" for _ in cmd[cmd.index("-P") + 1:]) + "\n")
    return f


class TestTablespaces(unittest.TestCase):
    """Las pruebas de capacidad real (disco, smallfile, ASM, compartido) están en test_capacidad.py."""
    GB = 1024 * MB

    def db(self, filas, libres):
        return FakeDB({"v$containers": CONTENEDORES, "cdb_data_files": filas, "cdb_free_space": libres, "v$asm_diskgroup": []})

    def fila(self, ts, con, bytes_, maxb, auto):
        # con_id, ts, archivo, bytes, maxbytes, autoextensible, incremento, bigfile, block_size, temporal
        return (con, ts, f"/opt/oracle/oradata/FREE/{ts.lower()}01.dbf", bytes_, maxb, auto, 128, "YES", 8192, 0)

    def hs(self, filas, libres, **ov):
        return c.tablespaces(self.db(filas, libres), cfg(**ov), df_falso(500 * self.GB))

    def ts(self, hs):
        return [(h.objeto, h.nivel) for h in hs if h.chequeo == "tablespaces"]

    def test_90_por_ciento_sin_autoextend_es_aviso(self):
        hs = self.hs([self.fila("TS_LLENO", 4, 10 * MB, 0, "NO")], [(4, "TS_LLENO", 1 * MB)])
        self.assertEqual(self.ts(hs), [("TS_LLENO", "AVISO")])
        self.assertEqual(hs[0].destino, "PDB1")
        self.assertAlmostEqual(hs[0].valor, 90.0)
        self.assertIn("tamaño fijo", hs[0].detalle)
        self.assertIn("libre 1 MB", hs[0].detalle)

    def test_mas_de_95_es_critico(self):
        hs = self.hs([self.fila("TS_LLENO", 4, 10 * MB, 0, "NO")], [(4, "TS_LLENO", int(0.4 * MB))])
        self.assertEqual(self.ts(hs), [("TS_LLENO", "CRITICO")])

    def test_autoextend_se_mide_contra_maxsize(self):
        # 20 MB de máximo, 18,4 MB usados (92 %) aunque el datafile mida 10 MB y el disco tenga de sobra
        hs = self.hs([self.fila("TS_AUTOEXT", 4, 10 * MB, 20 * MB, "YES")], [(4, "TS_AUTOEXT", int(-8.4 * MB))])
        self.assertEqual(self.ts(hs), [("TS_AUTOEXT", "AVISO")])
        self.assertIn("MAXSIZE (20 MB)", hs[0].detalle)
        self.assertTrue(hs[0].autoextend)

    def test_ignora_pdb_seed(self):
        hs = self.hs([self.fila("SYSTEM", 2, 100 * MB, 100 * MB, "NO")], [(2, "SYSTEM", 0)])
        self.assertEqual([(h.chequeo, h.nivel) for h in hs], [("tablespaces", "NO_APLICA")])

    def test_umbral_configurable(self):
        hs = self.hs([self.fila("X", 4, 10 * MB, 0, "NO")], [(4, "X", 6 * MB)], umbrales={"tablespace_aviso": 30})
        self.assertEqual(self.ts(hs), [("X", "AVISO")])


class TestParticiones(unittest.TestCase):
    DF = (
        "Filesystem     1024-blocks     Used Available Capacity Mounted on\n"
        "overlay          528432952 10339396 518077172       2% /\n"
        "tmpfs                65536        0     65536       0% /dev\n"
        "/dev/vdb         100000     90000     10000      90% /etc/hosts\n"
        "/dev/vdc         100000     90000     10000      90% /opt/oracle/oradata\n"
        "/dev/vdd         100000     97000      3000      97% /var/log\n"
    )

    def test_parsea_y_clasifica(self):
        hs = c.particiones(cfg(), lambda cmd: self.DF)
        self.assertEqual(
            niveles(hs),
            [("/", "OK"), ("/opt/oracle/oradata", "AVISO"), ("/var/log", "CRITICO")],
        )

    def test_el_comando_exec_equivale_al_ssh(self):
        cmd = c.comando_df(cfg())
        self.assertEqual(cmd[:2], ["container", "exec"])
        self.assertEqual(cmd[-2:], ["df", "-P"])

    def test_comando_ssh(self):
        cmd = c.comando_df(cfg(so={"transporte": "ssh"}))
        self.assertEqual(cmd[0], "ssh")
        self.assertIn("BatchMode=yes", cmd)
        self.assertEqual(cmd[-1], "df -P")
        self.assertIn("oracle@db01.example.test", cmd)

    def test_fallo_del_transporte_es_critico(self):
        def roto(cmd):
            raise RuntimeError("sin acceso al contenedor")
        hs = c.particiones(cfg(), roto)
        self.assertEqual(hs[0].nivel, "CRITICO")
        self.assertIn("sin acceso al contenedor", hs[0].detalle)


class TestAsm(unittest.TestCase):
    def test_sin_diskgroups_es_no_aplica(self):
        hs = c.asm(FakeDB({"v$asm_diskgroup": []}), cfg())
        self.assertEqual(hs[0].nivel, "NO_APLICA")

    def test_vista_inexistente_es_no_aplica(self):
        hs = c.asm(FakeDB({"v$asm_diskgroup": RuntimeError("ORA-00942")}), cfg())
        self.assertEqual(hs[0].nivel, "NO_APLICA")

    def test_diskgroup_lleno(self):
        hs = c.asm(FakeDB({"v$asm_diskgroup": [("DATA", 1000, 30, "MOUNTED"), ("FRA", 1000, 600, "MOUNTED")]}), cfg())
        self.assertEqual(niveles(hs), [("DATA", "CRITICO"), ("FRA", "OK")])


class TestPasswords(unittest.TestCase):
    def test_por_vencer(self):
        hs = c.passwords(FakeDB({"v$containers": CONTENEDORES, "cdb_users": [(4, "LAB_EXPIRA", 2.0), (4, "LAB_X", 30.0)]}), cfg())
        self.assertEqual(niveles(hs), [("LAB_EXPIRA", "AVISO")])
        self.assertEqual(hs[0].destino, "PDB1")

    def test_a_menos_de_un_dia_es_critico(self):
        hs = c.passwords(FakeDB({"v$containers": CONTENEDORES, "cdb_users": [(4, "U", 0.5)]}), cfg())
        self.assertEqual(niveles(hs), [("U", "CRITICO")])

    def test_ninguna_es_ok(self):
        hs = c.passwords(FakeDB({"v$containers": CONTENEDORES, "cdb_users": []}), cfg())
        self.assertEqual(hs[0].nivel, "OK")


class TestCuentas(unittest.TestCase):
    def test_locked_y_expired(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_users": [(4, "A", "LOCKED"), (3, "B", "EXPIRED & LOCKED")]})
        hs = c.cuentas(db, cfg())
        self.assertEqual(niveles(hs), [("A", "AVISO"), ("B", "AVISO")])

    def test_sin_cuentas_es_ok(self):
        hs = c.cuentas(FakeDB({"v$containers": CONTENEDORES, "cdb_users": []}), cfg())
        self.assertEqual(hs[0].nivel, "OK")


class TestJobs(unittest.TestCase):
    def test_job_fallido(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_scheduler_job_run_details": [(4, "LAB_DATA", "JOB_FALLA", "FAILED", 20001)]})
        hs = c.jobs(db, cfg())
        self.assertEqual(niveles(hs), [("LAB_DATA.JOB_FALLA", "AVISO")])
        self.assertIn("20001", hs[0].detalle)

    def test_usa_la_ventana_en_segundos(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_scheduler_job_run_details": []})
        c.jobs(db, cfg(umbrales={"ventana_segundos": 90}))
        self.assertEqual(db.consultas[-1][1]["seg"], 90)
        c.jobs(db, cfg())
        self.assertEqual(db.consultas[-1][1]["seg"], 24 * 3600)


class TestLogins(unittest.TestCase):
    def test_tres_fallidos_es_aviso_con_ip_y_esquema(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_unified_audit_trail": [(4, "LAB_EXPIRA", "192.0.2.10", "host-a", 3)]})
        hs = c.logins_fallidos(db, cfg())
        self.assertEqual(niveles(hs), [("LAB_EXPIRA", "AVISO")])
        self.assertIn("192.0.2.10", hs[0].detalle)
        self.assertIn("3", hs[0].detalle)
        self.assertEqual(hs[0].valor, 3)

    def test_dos_fallidos_es_ok(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_unified_audit_trail": [(4, "U", "192.0.2.10", "h", 2)]})
        self.assertEqual(niveles(c.logins_fallidos(db, cfg())), [("U", "OK")])

    def test_ataque_es_critico(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_unified_audit_trail": [(4, "U", "203.0.113.5", "h", 80)]})
        self.assertEqual(niveles(c.logins_fallidos(db, cfg())), [("U", "CRITICO")])

    def test_sin_filas_es_ok(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_unified_audit_trail": []})
        self.assertEqual(c.logins_fallidos(db, cfg())[0].nivel, "OK")


class TestServicios(unittest.TestCase):
    def test_fallo_de_conexion_es_critico_con_el_error(self):
        def conectar(servicio):
            if servicio == "PDB1":
                raise RuntimeError("ORA-12541: TNS:no listener")
        hs = c.conexion_servicios(cfg(), conectar)
        malos = solo(hs, "CRITICO")
        self.assertEqual([h.destino for h in malos], ["PDB1"])
        self.assertIn("ORA-12541", malos[0].detalle)
        self.assertEqual(len(solo(hs, "OK")), 4)  # 5 destinos (CDB + 4 PDB), 1 malo

    def test_servicio_definido_no_activo(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_services": [(4, "LAB_SVC_ESC")]})
        hs = c.servicios_definidos(db, cfg())
        self.assertEqual(niveles(hs), [("LAB_SVC_ESC", "AVISO")])
        self.assertEqual(hs[0].destino, "PDB1")

    def test_todos_activos_es_ok(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_services": []})
        self.assertEqual(c.servicios_definidos(db, cfg())[0].nivel, "OK")


class TestBackups(unittest.TestCase):
    Q = "v$rman_backup_job_details"

    def test_no_requerido_es_no_aplica(self):
        self.assertEqual(c.backups(FakeDB({self.Q: []}), cfg())[0].nivel, "NO_APLICA")

    def test_sin_backup_requerido_es_aviso(self):
        hs = c.backups(FakeDB({self.Q: []}), cfg(chequeos={"backup_requerido": True}))
        self.assertEqual(hs[0].nivel, "AVISO")

    def test_backup_reciente_es_ok(self):
        hs = c.backups(FakeDB({self.Q: [("COMPLETED", "DB FULL", 3.0)]}), cfg(chequeos={"backup_requerido": True}))
        self.assertEqual(hs[0].nivel, "OK")

    def test_backup_viejo_es_aviso(self):
        hs = c.backups(FakeDB({self.Q: [("COMPLETED", "DB FULL", 30.0)]}), cfg(chequeos={"backup_requerido": True}))
        self.assertEqual(hs[0].nivel, "AVISO")

    def test_ultimo_fallido_es_critico(self):
        hs = c.backups(FakeDB({self.Q: [("FAILED", "DB FULL", 2.0), ("COMPLETED", "DB FULL", 26.0)]}), cfg(chequeos={"backup_requerido": True}))
        self.assertEqual(hs[0].nivel, "CRITICO")


class TestFra(unittest.TestCase):
    def test_sin_fra_es_no_aplica(self):
        hs = c.fra(FakeDB({"v$recovery_file_dest": [], "v$recovery_area_usage": []}), cfg())
        self.assertEqual(hs[0].nivel, "NO_APLICA")

    def test_limite_nulo_es_no_aplica(self):
        hs = c.fra(FakeDB({"v$recovery_file_dest": [(None, 0, 0, 0)], "v$recovery_area_usage": []}), cfg())
        self.assertEqual(hs[0].nivel, "NO_APLICA")

    def test_uso_sobre_umbral(self):
        db = FakeDB({
            "v$recovery_file_dest": [("/fra", 1000 * MB_, 950 * MB_, 100 * MB_)],  # (950-100)/1000 = 85 %
            "v$recovery_area_usage": [("ARCHIVED LOG", 80.0, 10.0), ("BACKUP PIECE", 5.0, 0.0), ("FLASHBACK LOG", 0.0, 0.0)],
        })
        hs = c.fra(db, cfg())
        self.assertEqual(hs[0].nivel, "AVISO")
        self.assertAlmostEqual(hs[0].valor, 85.0)
        self.assertIn("ARCHIVED LOG", hs[0].detalle)
        self.assertNotIn("FLASHBACK", hs[0].detalle)


MB_ = 1024 * 1024


class TestAlertLog(unittest.TestCase):
    Q = "v$diag_alert_ext"

    def test_ora_600_es_critico(self):
        hs = c.alert_log(FakeDB({self.Q: [("ORA-00600: prueba de laboratorio\n",)]}), cfg())
        self.assertEqual(niveles(hs), [("ORA-00600", "CRITICO")])

    def test_otro_ora_es_aviso(self):
        hs = c.alert_log(FakeDB({self.Q: [("ORA-01555: snapshot too old\n",), ("ORA-01555: otra\n",)]}), cfg())
        self.assertEqual(niveles(hs), [("ORA-01555", "AVISO")])
        self.assertEqual(hs[0].valor, 2)

    def test_ignora_ruido_configurado(self):
        filas = [('ORA-06512: at "SYS.DBMS_QOPATCH", line 908\n',), ("Errors in file x.trc\nORA-00800: soft external error\n",)]
        hs = c.alert_log(FakeDB({self.Q: filas}), cfg())
        self.assertEqual(hs[0].nivel, "OK")

    def test_ventana_en_segundos(self):
        db = FakeDB({self.Q: []})
        c.alert_log(db, cfg(umbrales={"ventana_segundos": 45}))
        self.assertEqual(db.consultas[-1][1]["seg"], 45)


class TestBloqueos(unittest.TestCase):
    Q = "blocking_session"

    def test_bloqueo_largo_es_aviso(self):
        # con_id, sid, usuario, sid_bloqueador, usuario_bloqueador, segundos, evento
        db = FakeDB({"v$containers": CONTENEDORES, self.Q: [(4, 55, "LAB_B", 12, "LAB_A", 90, "enq: TX - row lock contention")]})
        hs = c.bloqueos(db, cfg())
        self.assertEqual(niveles(hs), [("sid 55", "AVISO")])
        self.assertIn("sid 12", hs[0].detalle)

    def test_bloqueo_muy_largo_es_critico(self):
        db = FakeDB({"v$containers": CONTENEDORES, self.Q: [(4, 55, "B", 12, "A", 400, "e")]})
        self.assertEqual(c.bloqueos(db, cfg())[0].nivel, "CRITICO")

    def test_bloqueo_breve_es_ok(self):
        db = FakeDB({"v$containers": CONTENEDORES, self.Q: [(4, 55, "B", 12, "A", 5, "e")]})
        self.assertEqual(c.bloqueos(db, cfg())[0].nivel, "OK")

    def test_sin_bloqueos_es_ok(self):
        self.assertEqual(c.bloqueos(FakeDB({"v$containers": CONTENEDORES, self.Q: []}), cfg())[0].nivel, "OK")


class TestInvalidos(unittest.TestCase):
    def test_invalidos_de_usuario(self):
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_objects": [(4, "LAB_ESC_INV", 1)]})
        self.assertEqual(niveles(c.invalidos(db, cfg())), [("LAB_ESC_INV", "AVISO")])

    def test_ninguno_es_ok(self):
        self.assertEqual(c.invalidos(FakeDB({"v$containers": CONTENEDORES, "cdb_objects": []}), cfg())[0].nivel, "OK")


class TestLimites(unittest.TestCase):
    def test_limites(self):
        db = FakeDB({"v$resource_limit": [("processes", 105, "       200"), ("sessions", 310, "       322"), ("x", 1, "UNLIMITED")]})
        hs = c.limites(db, cfg())
        self.assertEqual(niveles(hs), [("processes", "OK"), ("sessions", "CRITICO")])

    def test_unlimited_se_ignora(self):
        hs = c.limites(FakeDB({"v$resource_limit": [("processes", 5, "UNLIMITED")]}), cfg())
        self.assertEqual(hs[0].nivel, "NO_APLICA")


class TestRacDataGuard(unittest.TestCase):
    def test_free_no_aplica_sin_romperse(self):
        db = FakeDB({"gv$instance": [(1,)], "v$dataguard_config": [], "v$database": [("PRIMARY", "MAXIMUM PERFORMANCE")]})
        self.assertEqual(c.rac(db, cfg())[0].nivel, "NO_APLICA")
        self.assertEqual(c.data_guard(db, cfg())[0].nivel, "NO_APLICA")

    def test_vistas_que_fallan_no_aplica(self):
        db = FakeDB({"gv$instance": RuntimeError("ORA-00942"), "v$dataguard_config": RuntimeError("ORA-00942"), "v$database": RuntimeError("x")})
        self.assertEqual(c.rac(db, cfg())[0].nivel, "NO_APLICA")
        self.assertEqual(c.data_guard(db, cfg())[0].nivel, "NO_APLICA")

    def test_rac_con_dos_instancias(self):
        hs = c.rac(FakeDB({"gv$instance": [(2,)]}), cfg())
        self.assertEqual(hs[0].nivel, "OK")
        self.assertIn("2", hs[0].detalle)

    def test_standby_se_reporta(self):
        db = FakeDB({"v$dataguard_config": [("CDB1",), ("CDB1_SB",)], "v$database": [("PRIMARY", "MAXIMUM AVAILABILITY")]})
        hs = c.data_guard(db, cfg())
        self.assertEqual(hs[0].nivel, "OK")
        self.assertIn("CDB1_SB", hs[0].detalle)


if __name__ == "__main__":
    unittest.main()
