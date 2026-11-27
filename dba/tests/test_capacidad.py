"""Capacidad real de crecimiento: unidades legibles, tope por datafile, espacio compartido del filesystem o ASM."""
import unittest

from dba import capacidad as cap
from dba import chequeos as c
from dba.tests.fakes import CONTENEDORES, MB, FakeDB, cfg

GB = 1024 * MB
TB = 1024 * GB
BS = 8192
TOPE_SMALL = 4194303 * BS          # smallfile UNLIMITED con bloque de 8K (~32 GB)
TOPE_BIG = 4294967293 * BS         # bigfile UNLIMITED medido en el lab (~32 TB)


def archivo(nombre="/u01/oradata/FREE/a01.dbf", bytes_=GB, maxbytes=TOPE_BIG, auto=True, big=True, ts="TS", temporal=False, inc=128):
    return cap.Archivo(3, ts, nombre, bytes_, maxbytes, auto, inc, big, BS, temporal)


def esp(libre, etiqueta="/u01/oradata", clave="/u01/oradata"):
    return cap.Espacio(clave, etiqueta, libre, "fs")


class TestBytesLegibles(unittest.TestCase):
    def test_mb_sin_decimales(self):
        self.assertEqual(cap.bytes_legibles(512 * MB), "512 MB")
        self.assertEqual(cap.bytes_legibles(0), "0 MB")

    def test_borde_1023_mb_y_1024_mb(self):
        self.assertEqual(cap.bytes_legibles(1023 * MB), "1023 MB")
        self.assertEqual(cap.bytes_legibles(1024 * MB), "1,0 GB")

    def test_gb_con_un_decimal_y_coma(self):
        self.assertEqual(cap.bytes_legibles(int(1.4 * GB)), "1,4 GB")

    def test_tb(self):
        self.assertEqual(cap.bytes_legibles(int(1.5 * TB)), "1,5 TB")
        self.assertEqual(cap.bytes_legibles(int(2.1 * TB)), "2,1 TB")

    def test_redondeo_que_cruza_el_borde_sube_de_unidad(self):
        self.assertEqual(cap.bytes_legibles(int(1023.6 * MB)), "1,0 GB")
        self.assertEqual(cap.bytes_legibles(int(1023.97 * GB)), "1,0 TB")

    def test_menos_de_un_mb_no_se_muestra_como_cero(self):
        self.assertEqual(cap.bytes_legibles(500 * 1024), "<1 MB")


class TestTopes(unittest.TestCase):
    def test_tope_fisico_smallfile_y_bigfile(self):
        self.assertEqual(cap.tope_fisico(False, 8192), 4194303 * 8192)
        self.assertEqual(cap.tope_fisico(False, 16384), 4194303 * 16384)
        self.assertEqual(cap.tope_fisico(True, 8192), 4294967293 * 8192)

    def test_unlimited_se_detecta_contra_el_tope_del_tipo(self):
        self.assertTrue(cap.es_ilimitado(archivo(maxbytes=TOPE_BIG)))
        self.assertTrue(cap.es_ilimitado(archivo(maxbytes=TOPE_SMALL, big=False)))
        self.assertFalse(cap.es_ilimitado(archivo(maxbytes=20 * GB)))
        self.assertFalse(cap.es_ilimitado(archivo(maxbytes=TOPE_BIG, auto=False)))

    def test_tope_efectivo_sin_autoextend_es_el_tamano(self):
        self.assertEqual(cap.tope_efectivo(archivo(bytes_=10 * MB, maxbytes=0, auto=False)), 10 * MB)

    def test_tope_efectivo_con_autoextend_es_maxsize(self):
        self.assertEqual(cap.tope_efectivo(archivo(bytes_=10 * MB, maxbytes=20 * MB)), 20 * MB)


class TestCapacidadReal(unittest.TestCase):
    def test_unlimited_smallfile_cerca_de_32gb_es_tope_fisico_no_sin_limite(self):
        a = archivo(bytes_=31 * GB, maxbytes=TOPE_SMALL, big=False)
        r = cap.evaluar([a], {a.nombre: esp(500 * GB)}, usado=int(31.2 * GB))
        self.assertEqual(r.causa, "tope_fisico")
        self.assertAlmostEqual(r.capacidad / GB, TOPE_SMALL / GB, places=3)
        self.assertGreater(r.pct, 95)
        self.assertIn("tope físico", r.limite_txt)
        self.assertNotIn("sin límite", r.limite_txt)

    def test_autoextend_con_filesystem_casi_lleno_se_limita_por_disco(self):
        a = archivo(bytes_=GB)
        r = cap.evaluar([a], {a.nombre: esp(10 * GB)}, usado=GB)
        self.assertEqual(r.causa, "disco")
        self.assertEqual(r.capacidad, 11 * GB)          # 1 GB actual + 10 GB libres
        self.assertAlmostEqual(r.pct, 100 / 11, places=2)
        self.assertEqual(r.limite_txt, "limitado por disco: 10,0 GB libres en /u01/oradata")

    def test_dos_datafiles_en_el_mismo_filesystem_comparten_el_espacio(self):
        a1 = archivo("/u01/oradata/a01.dbf", GB, 100 * GB)
        a2 = archivo("/u01/oradata/a02.dbf", GB, 100 * GB)
        e = esp(150 * GB)
        r = cap.evaluar([a1, a2], {a1.nombre: e, a2.nombre: e}, usado=GB)
        # 2 GB actuales + min(99 + 99, 150) = 152 GB; sumar los dos libres daria 200 GB
        self.assertEqual(r.capacidad, 152 * GB)
        self.assertEqual(r.causa, "disco")

    def test_datafiles_en_filesystems_distintos_no_se_comparten(self):
        a1 = archivo("/u01/a01.dbf", GB, 100 * GB)
        a2 = archivo("/u02/a02.dbf", GB, 100 * GB)
        r = cap.evaluar([a1, a2], {a1.nombre: esp(50 * GB, "/u01", "/u01"), a2.nombre: esp(500 * GB, "/u02", "/u02")}, usado=GB)
        self.assertEqual(r.capacidad, (1 + 50 + 100) * GB)   # el de /u02 llega a su MAXSIZE de 100 GB

    def test_asm_con_usable_file_mb_bajo(self):
        a = archivo("+DATA/FREE/DATAFILE/users.259.1", 2 * GB, TOPE_BIG)
        asm = cap.Espacio("+DATA", "diskgroup DATA", 300 * MB, "asm")
        r = cap.evaluar([a], {a.nombre: asm}, usado=2 * GB)
        self.assertEqual(r.capacidad, 2 * GB + 300 * MB)
        self.assertEqual(r.causa, "disco")
        self.assertEqual(r.limite_txt, "limitado por disco: 300 MB libres en diskgroup DATA")

    def test_maxsize_mayor_que_el_disco_es_inalcanzable(self):
        a = archivo(bytes_=GB, maxbytes=500 * GB)
        r = cap.evaluar([a], {a.nombre: esp(100 * GB)}, usado=GB)
        self.assertTrue(r.maxsize_inalcanzable)
        self.assertEqual(r.capacidad, 101 * GB)
        self.assertEqual(r.maxsize_declarado, 500 * GB)

    def test_unlimited_no_cuenta_como_maxsize_inalcanzable_de_usuario(self):
        a = archivo(bytes_=GB)
        r = cap.evaluar([a], {a.nombre: esp(100 * GB)}, usado=GB)
        self.assertFalse(r.maxsize_inalcanzable)

    def test_maxsize_alcanzable_limita_por_maxsize(self):
        a = archivo(bytes_=GB, maxbytes=20 * GB)
        r = cap.evaluar([a], {a.nombre: esp(100 * GB)}, usado=GB)
        self.assertEqual((r.causa, r.capacidad), ("maxsize", 20 * GB))
        self.assertIn("MAXSIZE", r.limite_txt)

    def test_sin_autoextend_es_tamano_fijo(self):
        a = archivo(bytes_=10 * MB, maxbytes=0, auto=False)
        r = cap.evaluar([a], {a.nombre: esp(100 * GB)}, usado=9 * MB)
        self.assertEqual((r.causa, r.capacidad), ("sin_autoextend", 10 * MB))
        self.assertAlmostEqual(r.pct, 90.0)

    def test_sin_dato_de_disco_se_dice_y_se_calcula_solo_con_maxsize(self):
        a = archivo(bytes_=GB, maxbytes=20 * GB)
        r = cap.evaluar([a], {a.nombre: None}, usado=GB)
        self.assertEqual(r.capacidad, 20 * GB)
        self.assertIn("disco no medido", r.limite_txt)


class TestNextMayorQueElLibre(unittest.TestCase):
    """increment_by viene en BLOQUES; en bytes = incremento x block_size. Si es mayor que el libre, el datafile no se extiende."""

    def test_next_mayor_que_el_libre_da_crecimiento_cero(self):
        a = archivo(bytes_=GB, maxbytes=100 * GB, inc=25600)           # 25600 bloques x 8K = 200 MB
        self.assertEqual(cap.next_bytes(a), 200 * MB)
        self.assertEqual(cap.crecimiento(a, esp(100 * MB)), 0)
        self.assertEqual(cap.crecimiento(a, esp(300 * MB)), 99 * GB)

    def test_evaluar_no_cuenta_el_crecimiento_de_un_datafile_bloqueado(self):
        a = archivo(bytes_=GB, maxbytes=100 * GB, inc=25600)
        r = cap.evaluar([a], {a.nombre: esp(100 * MB)}, usado=GB)
        self.assertEqual(r.capacidad, GB)
        self.assertEqual(r.causa, "next_mayor")
        self.assertIn("NEXT", r.limite_txt)
        self.assertEqual([b.nombre for b in r.bloqueados], [a.nombre])

    def test_sin_autoextend_no_es_bloqueo_por_next(self):
        a = archivo(bytes_=GB, maxbytes=0, auto=False, inc=25600)
        self.assertEqual(cap.evaluar([a], {a.nombre: esp(1 * MB)}, usado=GB).bloqueados, [])


DF_ENC = "Filesystem 1024-blocks Used Available Capacity Mounted on\n"


def so_falso(libre_por_dir: dict, mont="/opt/oracle/oradata", total_kb=500 * 1024 * 1024):
    """df -P <dirs>: una línea por directorio, en el mismo orden."""
    def f(cmd):
        dirs = cmd[cmd.index("-P") + 1:]
        lineas = []
        for d in dirs:
            libre_kb = libre_por_dir[d] // 1024
            lineas.append(f"/dev/vdb {total_kb} {total_kb - libre_kb} {libre_kb} {100 - libre_kb * 100 // total_kb}% {mont}")
        return DF_ENC + "\n".join(lineas) + "\n"
    return f


class TestChequeoTablespaces(unittest.TestCase):
    D = "/opt/oracle/oradata/FREE"

    def db(self, archivos, libres, asm=()):
        return FakeDB({"v$containers": CONTENEDORES, "cdb_data_files": archivos, "cdb_free_space": libres,
                       "v$asm_diskgroup": list(asm)})

    def fila(self, ts="SYSTEM", con=4, nombre=None, bytes_=GB, maxb=TOPE_BIG, auto="YES", big="YES", temp=0):
        return (con, ts, nombre or f"{self.D}/{ts.lower()}01.dbf", bytes_, maxb, auto, 128, big, BS, temp)

    def hs(self, db, libre_fs, **kw):
        return c.tablespaces(db, cfg(), so_falso({self.D: libre_fs}), **kw)

    def de(self, hs, chequeo):
        return [h for h in hs if h.chequeo == chequeo]

    def test_system_dice_capacidad_real_limitada_por_el_disco_no_sin_limite(self):
        hs = self.hs(self.db([self.fila(bytes_=GB)], [(4, "SYSTEM", 100 * MB)]), 400 * GB)
        h = self.de(hs, "tablespaces")[0]
        self.assertEqual(h.nivel, "OK")
        self.assertIn("limitado por disco: 400,0 GB libres en /opt/oracle/oradata", h.detalle)
        self.assertNotIn("sin límite", h.detalle)
        self.assertAlmostEqual(h.valor, (GB - 100 * MB) / (GB + 400 * GB) * 100, places=2)

    def test_disco_casi_lleno_hace_critico_al_tablespace(self):
        # 1 GB con 0,9 GB usados y solo 50 MB libres en disco: 0,9 / 1,05 = 85,7 %... sube a critico con 1,0 usado
        hs = self.hs(self.db([self.fila(bytes_=GB)], [(4, "SYSTEM", 10 * MB)]), 40 * MB)
        h = self.de(hs, "tablespaces")[0]
        self.assertEqual(h.nivel, "CRITICO")
        self.assertIn("limitado por disco", h.detalle)

    def test_smallfile_en_el_tope_fisico_da_hallazgo_de_datafile(self):
        f = self.fila("USERS", bytes_=int(31.5 * GB), maxb=TOPE_SMALL, big="NO")
        hs = self.hs(self.db([f], [(4, "USERS", 3 * GB)]), 500 * GB)
        t = self.de(hs, "datafile_tope")
        self.assertEqual([(h.objeto, h.nivel) for h in t], [("USERS", "CRITICO")])
        self.assertEqual(self.de(hs, "tablespaces")[0].nivel, "AVISO")

    def test_smallfile_lejos_del_tope_no_da_hallazgo_de_datafile(self):
        f = self.fila("USERS", bytes_=2 * GB, maxb=TOPE_SMALL, big="NO")
        hs = self.hs(self.db([f], [(4, "USERS", GB)]), 500 * GB)
        self.assertEqual(self.de(hs, "datafile_tope"), [])

    def test_maxsize_finito_mayor_que_el_disco_avisa(self):
        f = self.fila("DATOS", bytes_=GB, maxb=500 * GB)
        hs = self.hs(self.db([f], [(4, "DATOS", 500 * MB)]), 100 * GB)
        m = self.de(hs, "maxsize")
        self.assertEqual([(h.objeto, h.nivel) for h in m], [("DATOS", "AVISO")])

    def test_filesystem_compartido_se_cuenta_una_vez(self):
        f1 = self.fila("A", nombre=f"{self.D}/a01.dbf", maxb=100 * GB)
        f2 = self.fila("A", nombre=f"{self.D}/a02.dbf", maxb=100 * GB)
        hs = self.hs(self.db([f1, f2], [(4, "A", 0)]), 150 * GB)
        h = self.de(hs, "tablespaces")[0]
        self.assertAlmostEqual(h.datos["capacidad"], 152 * GB)

    def test_ignora_pdb_seed(self):
        hs = self.hs(self.db([self.fila(con=2)], [(2, "SYSTEM", 0)]), 400 * GB)
        self.assertEqual([(h.chequeo, h.nivel) for h in hs], [("tablespaces", "NO_APLICA")])

    def test_sin_autoextend_al_90_es_aviso(self):
        f = self.fila("TS_LLENO", bytes_=10 * MB, maxb=0, auto="NO")
        hs = self.hs(self.db([f], [(4, "TS_LLENO", 1 * MB)]), 400 * GB)
        h = self.de(hs, "tablespaces")[0]
        self.assertEqual(h.nivel, "AVISO")
        self.assertAlmostEqual(h.valor, 90.0)
        self.assertIn("tamaño fijo", h.detalle)

    def test_temporales_se_incluyen(self):
        f = self.fila("TEMP", bytes_=20 * MB, temp=1)
        hs = self.hs(self.db([f], [(4, "TEMP", 16 * MB)]), 400 * GB)
        self.assertEqual([h.objeto for h in self.de(hs, "tablespaces")], ["TEMP"])

    def test_si_df_falla_se_calcula_con_maxsize_y_se_dice(self):
        def roto(cmd):
            raise RuntimeError("el contenedor no responde")
        f = self.fila("DATOS", bytes_=GB, maxb=20 * GB)
        hs = c.tablespaces(self.db([f], [(4, "DATOS", 500 * MB)]), cfg(), roto)
        h = self.de(hs, "tablespaces")[0]
        self.assertIn("disco no medido", h.detalle)

    def test_diskgroup_asm_con_poco_usable(self):
        f = self.fila("USERS", nombre="+DATA/FREE/DATAFILE/users.259.1", bytes_=2 * GB)
        db = self.db([f], [(4, "USERS", 100 * MB)], asm=[("DATA", 300, 300)])   # name, free_mb, usable_file_mb
        h = self.de(c.tablespaces(db, cfg(), so_falso({})), "tablespaces")[0]
        self.assertIn("300 MB libres en diskgroup DATA", h.detalle)

    def test_hallazgo_de_filesystem_informa_compartido(self):
        f1 = self.fila("A", nombre=f"{self.D}/a01.dbf")
        f2 = self.fila("B", nombre=f"{self.D}/b01.dbf")
        hs = self.hs(self.db([f1, f2], [(4, "A", 0), (4, "B", 0)]), 400 * GB)
        fs = self.de(hs, "filesystems")
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0].objeto, "/opt/oracle/oradata")
        self.assertEqual(fs[0].datos["datafiles"], 2)


class TestSobrecompromiso(unittest.TestCase):
    D = "/opt/oracle/oradata/FREE"

    def hs(self, filas, libre_fs, total=500 * GB):
        libres = [(f[0], f[1], 0) for f in filas]
        db = FakeDB({"v$containers": CONTENEDORES, "cdb_data_files": filas, "cdb_free_space": libres, "v$asm_diskgroup": []})
        return c.tablespaces(db, cfg(), so_falso({self.D: libre_fs}, total_kb=total // 1024))

    def fila(self, ts, maxb, bytes_=GB, inc=128, con=4):
        return (con, ts, f"{self.D}/{ts.lower()}01.dbf", bytes_, maxb, "YES", inc, "YES", BS, 0)

    def fs(self, hs):
        return [h for h in hs if h.chequeo == "filesystems"][0]

    def test_unlimited_no_suma_al_sobrecompromiso_y_la_linea_dice_que_el_limite_es_el_disco(self):
        hs = self.hs([self.fila(f"T{i}", TOPE_BIG) for i in range(5)], libre_fs=10 * GB)
        f = self.fs(hs)
        self.assertEqual(f.nivel, "OK")
        self.assertEqual(f.datos["comprometido"], 0)
        self.assertEqual(f.datos["ilimitados"], 5)
        self.assertIn("5 datafiles UNLIMITED compiten por 10,0 GB libres; el límite real es el disco", f.detalle)
        self.assertNotIn("sobrecomprometido", f.detalle)

    def test_cinco_maxsize_finitos_en_un_fs_con_10gb_libres_es_critico(self):
        hs = self.hs([self.fila(f"T{i}", 50 * GB) for i in range(5)], libre_fs=10 * GB)
        f = self.fs(hs)
        self.assertEqual(f.nivel, "CRITICO")                       # sobrecomprometido y el FS al 98 % (>= umbral de particiones)
        self.assertIn("sobrecomprometido", f.detalle)
        self.assertIn("10,0 GB libres", f.detalle)
        self.assertGreater(f.datos["comprometido"], 10 * GB)

    def test_unlimited_junto_a_maxsize_finito_solo_cuenta_el_finito(self):
        filas = [self.fila("A", TOPE_BIG), self.fila("B", TOPE_BIG), self.fila("C", 11 * GB)]
        f = self.fs(self.hs(filas, libre_fs=400 * GB))
        self.assertEqual((f.nivel, f.datos["comprometido"], f.datos["ilimitados"]), ("OK", 10 * GB, 2))

    def test_sobrecomprometido_con_el_fs_holgado_es_aviso(self):
        hs = self.hs([self.fila(f"T{i}", 200 * GB) for i in range(3)], libre_fs=400 * GB)   # 3 x 199 GB = 597 GB > 400 GB, FS al 20 %
        self.assertEqual(self.fs(hs).nivel, "AVISO")

    def test_comprometido_menor_que_el_libre_es_ok(self):
        hs = self.hs([self.fila(f"T{i}", 10 * GB) for i in range(2)], libre_fs=400 * GB)
        f = self.fs(hs)
        self.assertEqual(f.nivel, "OK")
        self.assertNotIn("sobrecomprometido", f.detalle)

    def test_el_comprometido_suma_todos_los_contenedores(self):
        filas = [self.fila("A", 100 * GB, con=3), self.fila("B", 100 * GB, con=4), self.fila("C", 100 * GB, con=5)]
        self.assertEqual(self.fs(self.hs(filas, libre_fs=400 * GB)).datos["comprometido"], 3 * 99 * GB)

    def test_un_datafile_bloqueado_por_next_no_suma_al_comprometido(self):
        hs = self.hs([self.fila("A", 100 * GB, inc=25600 * 20)], libre_fs=400 * GB)    # NEXT de 4 GB... libre sobra: suma
        self.assertEqual(self.fs(hs).datos["comprometido"], 99 * GB)
        hs = self.hs([self.fila("A", 100 * GB, inc=25600 * 20)], libre_fs=3 * GB)      # NEXT 4 GB > 3 GB libres: no crece
        self.assertEqual(self.fs(hs).datos["comprometido"], 0)

    def test_next_mayor_que_el_libre_da_hallazgo_aviso_con_el_datafile(self):
        hs = self.hs([self.fila("A", 100 * GB, inc=25600)], libre_fs=100 * MB)
        n = [h for h in hs if h.chequeo == "next_mayor"]
        self.assertEqual([(h.objeto, h.nivel, h.destino) for h in n], [("A", "AVISO", "PDB1")])
        self.assertEqual(n[0].archivo, f"{self.D}/a01.dbf")
        self.assertIn("200 MB", n[0].detalle)
        self.assertIn("100 MB", n[0].detalle)
        self.assertIn("ORA-01653", n[0].detalle)

    def test_sin_bloqueo_no_hay_hallazgo_next(self):
        hs = self.hs([self.fila("A", 100 * GB)], libre_fs=400 * GB)
        self.assertEqual([h for h in hs if h.chequeo == "next_mayor"], [])


class TestComandoDf(unittest.TestCase):
    def test_exec_agrega_las_rutas_tras_el_prefijo_del_contenedor(self):
        cmd = c.comando_df(cfg(), ["/a", "/b"])
        self.assertEqual(cmd, ["container", "exec", "oracle-free", "df", "-P", "/a", "/b"])

    def test_el_prefijo_se_puede_cambiar_a_docker_o_podman(self):
        cmd = c.comando_df(cfg(so={"exec_prefijo": ["docker", "exec", "mi-oracle"]}), ["/a"])
        self.assertEqual(cmd, ["docker", "exec", "mi-oracle", "df", "-P", "/a"])

    def test_ssh_cita_las_rutas(self):
        cmd = c.comando_df(cfg(so={"transporte": "ssh"}), ["/a b"])
        self.assertEqual(cmd[-1], "df -P '/a b'")

    def test_sin_rutas_queda_como_antes(self):
        self.assertEqual(c.comando_df(cfg())[-2:], ["df", "-P"])


if __name__ == "__main__":
    unittest.main()
