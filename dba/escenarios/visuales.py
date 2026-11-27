"""Datos falsos y generador de los escenarios visuales del dashboard.html y el correo.html.

`falso(nombre)` devuelve datos sintéticos sin tocar ninguna base (los usan los tests y la corrida offline).
`python -m dba.escenarios.visuales [--real] [nombre ...]` escribe en salidas/escenarios-visuales/<nombre>/.
Los escenarios `limpio`, `multiples-criticos` y `listener-caido` con `--real` usan el lab (ver más abajo).
"""
import argparse
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from dba import capacidad as cap
from dba import chequeo, chequeos, config, salidas, tendencia
from dba.modelos import Hallazgo, nivel_por_umbral

FECHA = date(2026, 11, 26)
PDBS = ["FREEPDB1", "PDB1", "PDB2", "PDB3"]
DF = "Filesystem 1024-blocks Used Available Capacity Mounted on\noverlay 528432128 15852964 512579164 3% /\n"
NOMBRES = ["limpio", "todo-ok", "multiples-criticos", "listener-caido", "muchos-hallazgos", "tendencia",
          "autoextend-disco-lleno", "smallfile-tope-32gb", "asm-diskgroup-lleno", "cambios-desde-ayer", "fs-sobrecomprometido", "next-mayor-que-libre"]
H = Hallazgo


MB = 1024 * 1024
GB = 1024 * MB
BS = 8192
TOPE_BIG = 4294967293 * BS         # MAXSIZE UNLIMITED de un bigfile con bloque de 8K (medido en el lab)
TOPE_SMALL = 4194303 * BS          # MAXSIZE UNLIMITED de un smallfile con bloque de 8K (~32 GB)
DIR_DATOS = "/opt/oracle/oradata/FREE"
_CON = {"CDB$ROOT": 1, "PDB$SEED": 2, "FREEPDB1": 3, "PDB1": 4, "PDB2": 5, "PDB3": 6}


class _DBFalsa:
    """Responde a las consultas de chequeos.tablespaces con filas sintéticas (la lógica de capacidad es la real)."""

    def __init__(self, filas, libres, asm=()):
        self.r = {"v$containers": [(v, k) for k, v in _CON.items()], "cdb_data_files": filas, "cdb_free_space": libres,
                  "v$asm_diskgroup": list(asm)}

    def filas(self, sql, **binds):
        for clave, valor in self.r.items():
            if clave in sql:
                return list(valor)
        raise AssertionError(sql[:60])


def ts(pdb, nombre, usado, tam, maxb=TOPE_BIG, auto=True, big=True, archivo=None, temporal=False, inc=128):
    """Un tablespace de un datafile: (fila de cdb_data_files, fila de cdb_free_space)."""
    f = archivo or f"{DIR_DATOS}/{pdb}/{nombre.lower()}01.dbf"
    return ((_CON[pdb], nombre, f, int(tam), int(maxb), "YES" if auto else "NO", inc, "YES" if big else "NO", BS, int(temporal)),
            (_CON[pdb], nombre, int(tam - usado)))


def tablespaces_falsos(tablespaces, libre_fs=480 * GB, asm=()):
    """tablespaces = lista de ts(...). df falso: todo en /opt/oracle/oradata con `libre_fs` bytes libres."""
    db = _DBFalsa([a for a, _ in tablespaces], [b for _, b in tablespaces], asm)

    def df(cmd):
        n = len(cmd) - cmd.index("-P") - 1
        kb = int(libre_fs // 1024)
        return "Filesystem 1024-blocks Used Available Capacity Mounted on\n" + \
            "".join(f"/dev/vdb 524288000 1 {kb} 1% /opt/oracle/oradata\n" for _ in range(n))
    return chequeos.tablespaces(db, config.cargar(), df)


def _sistema(pdb):
    return [ts(pdb, n, u, t, big=False, maxb=TOPE_SMALL)
            for n, u, t in (("SYSAUX", 412 * MB, 430 * MB), ("SYSTEM", 301 * MB, 305 * MB), ("UNDOTBS1", 38 * MB, 100 * MB))]


def _ts_hs(extra=(), libre_fs=480 * GB, asm=()):
    """Tablespaces de sistema de todos los contenedores más los de `extra`, evaluados con la capacidad real."""
    return tablespaces_falsos([*(t for pdb in ("CDB$ROOT", *PDBS) for t in _sistema(pdb)), *extra], libre_fs, asm)


def _ts_ok():
    return _ts_hs()


def _base_ok() -> list[Hallazgo]:
    hs = [H("particiones", "so", "OK", "/ (overlay) al 3 % de 516047 MB", 3.0, "/")]
    hs += [H("servicios", s, "OK", "conexión correcta") for s in ("FREE", *PDBS)]
    hs += [H("asm", "-", "NO_APLICA", "sin diskgroups ASM (instancia con sistema de archivos)")]
    hs += _ts_ok()
    hs += [H("passwords", "-", "OK", "ninguna contraseña vence en 7 días"),
           H("cuentas", "-", "OK", "ninguna cuenta de usuario bloqueada ni expirada"),
           H("jobs", "-", "OK", "sin jobs fallidos en la ventana"),
           H("logins_fallidos", "-", "OK", "sin logins fallidos en la ventana"),
           H("servicios", "-", "OK", "todos los servicios definidos están activos"),
           H("backups", "-", "NO_APLICA", "backup RMAN no requerido en este entorno (lab sin RMAN)"),
           H("fra", "-", "NO_APLICA", "FRA no configurada (db_recovery_file_dest vacío)"),
           H("alert_log", "CDB", "OK", "sin errores ORA- relevantes en la ventana"),
           H("bloqueos", "-", "OK", "sin sesiones bloqueadas"),
           H("invalidos", "-", "OK", "sin objetos inválidos de usuario"),
           H("limites", "CDB", "OK", "95 de 200 (48 %)", 47.5, "processes"),
           H("limites", "CDB", "OK", "121 de 322 (38 %)", 37.6, "sessions"),
           H("rac", "-", "NO_APLICA", "instancia única (sin RAC)"),
           H("data_guard", "-", "NO_APLICA", "sin configuración de Data Guard"),
           H("tendencia", "-", "NO_APLICA", "sin histórico suficiente (hacen falta 2 días con datos)")]
    return hs


def _sin(hs, *chequeos):
    return [h for h in hs if h.chequeo not in chequeos]


def _sin_ts(hs):
    return [h for h in hs if h.chequeo not in ("tablespaces", "filesystems")]


def _limpio():
    hs = _sin_ts(_sin(_base_ok(), "passwords"))
    hs += _ts_hs([ts("PDB1", "TS_AUTOEXT", 18.06 * MB, 10 * MB, maxb=20 * MB, big=False),
                  ts("PDB1", "TS_LLENO", 9.06 * MB, 10 * MB, auto=False, big=False)])
    hs += [H("passwords", "PDB1", "AVISO", "la contraseña vence en 2,0 días", 1.99, "LAB_EXPIRA")]
    return hs


def _multiples_criticos():
    hs = _sin_ts(_limpio())
    hs += _ts_hs([ts("PDB1", "TS_AUTOEXT", 18.06 * MB, 10 * MB, maxb=20 * MB, big=False),
                  ts("PDB1", "TS_LLENO", 9.06 * MB, 10 * MB, auto=False, big=False),
                  ts("PDB2", "TS_ESC1", 9.65 * MB, 10 * MB, auto=False, big=False)])
    hs += [H("alert_log", "CDB", "CRITICO", "ORA-00600 aparece 1 vez en el alert log", 1, "ORA-00600"),
           H("bloqueos", "PDB2", "CRITICO", "LAB_ESC9 espera 340 s a sid 41 (LAB_ESC9) por enq: TX - row lock contention", 340, "sid 57"),
           H("logins_fallidos", "PDB1", "AVISO", "3 logins fallidos (ORA-01017) desde IP 192.0.2.10 (equipo cliente-3f9a1c)", 3, "LAB_EXPIRA")]
    return [h for h in hs if not (h.chequeo in ("alert_log", "bloqueos") and h.nivel == "OK")
            and not (h.chequeo == "logins_fallidos" and h.nivel == "OK")]


def _listener_caido():
    def conectar(servicio):
        raise RuntimeError("DPY-6005: cannot connect to database (CONNECTION_ID=x). [Errno 61] Connection refused "
                           "(ORA-12541: TNS:no listener)")
    with tempfile.TemporaryDirectory() as vacia:
        return chequeo.ejecutar_todo(config.cargar(), None, conectar, lambda cmd: DF, Path(vacia), FECHA)


def _muchos():
    hs = _sin(_base_ok(), "tendencia")
    for i in range(1, 19):
        pdb = PDBS[i % 4]
        pct = [97.2, 91.5, 88.0, 99.1, 86.3, 93.4][i % 6]
        nivel = "CRITICO" if pct >= 95 else "AVISO"
        hs.append(H("tablespaces", pdb, nivel, f"{cap.numero(pct)} % usado de {cap.bytes_legibles(100 * i * MB)}; libre {cap.bytes_legibles(100 * i * (100 - pct) / 100 * MB)}; tamaño fijo, sin autoextend",
                    pct, f"TS_DATOS_{i:02d}"))
    for i in range(1, 11):
        hs.append(H("jobs", PDBS[i % 4], "AVISO", f"ejecución FAILED, error {20000 + i}", None, f"APP_{i:02d}.JOB_NOCTURNO_{i:02d}"))
    for i in range(1, 9):
        hs.append(H("invalidos", PDBS[i % 4], "AVISO", f"{i * 3} objeto(s) inválido(s)", i * 3, f"APP_{i:02d}"))
    for i in range(1, 7):
        hs.append(H("logins_fallidos", PDBS[i % 4], "CRITICO" if i % 3 == 0 else "AVISO",
                    f"{20 * i} logins fallidos (ORA-01017) desde IP 198.51.100.{i} (equipo {chequeo_host(i)})", 20 * i, f"USUARIO_{i}"))
    for i in range(1, 6):
        hs.append(H("passwords", PDBS[i % 4], "CRITICO" if i == 1 else "AVISO", f"la contraseña vence en {cap.numero(i * 1.3)} días", round(i * 1.3, 2), f"USR_LARGO_NOMBRE_DE_PRUEBA_{i}"))
    hs.append(H("alert_log", "CDB", "CRITICO", "ORA-00600 aparece 4 veces en el alert log", 4, "ORA-00600"))
    hs.append(H("alert_log", "CDB", "AVISO", "ORA-01555 aparece 12 veces en el alert log", 12, "ORA-01555"))
    hs.append(H("bloqueos", "PDB2", "AVISO", "LAB_ESC9 espera 75 s a sid 41 (LAB_ESC9) por enq: TX - row lock contention", 75, "sid 57"))
    hs.append(H("cuentas", "PDB3", "AVISO", "cuenta LOCKED", None, "LAB_BLOQUEADO"))
    return hs


def chequeo_host(i):
    from dba.chequeos import enmascarar_host
    return enmascarar_host(f"equipo-{i}")


def historico_sintetico() -> dict:
    """7 días (2026-11-19 a 2026-11-25) de % usado con curvas hacia el lleno."""
    h: dict = {}
    for k in range(7):
        f = FECHA - timedelta(days=7 - k)
        h.setdefault(("PDB1", "TS_LLENO"), []).append((f, round(68 + 3.0 * k + 0.1 * k * k, 1)))          # acelera: ~5 días
        h.setdefault(("PDB2", "TS_DATOS_01"), []).append((f, round(40 + 4.0 * k, 1)))                         # ~11 días
        h.setdefault(("PDB3", "TS_AUDITORIA"), []).append((f, round(55 + 1.6 * k, 1)))                        # ~20 días
        h.setdefault(("FREEPDB1", "USERS"), []).append((f, round(30 + 0.7 * k, 1)))                           # ~50 días
        h.setdefault(("PDB1", "TS_ESTABLE"), []).append((f, 22.0))                                            # sin crecimiento
    return h


def escribir_historico_csv(raiz: Path, historico: dict) -> None:
    por_fecha: dict = {}
    for (destino, objeto), pts in historico.items():
        for f, pct in pts:
            por_fecha.setdefault(f, []).append(H("tablespaces", destino, "OK", "sintético", pct, objeto))
    for f, hs in por_fecha.items():
        (raiz / f.isoformat()).mkdir(parents=True, exist_ok=True)
        salidas.escribir_csv(raiz / f.isoformat() / "metricas.csv", f, hs)


def _tendencia():
    cfg = config.cargar()
    hist = historico_sintetico()
    hoy = [H("tablespaces", d, "OK", "sintético", pts[-1][1] + (3.0 if o == "TS_LLENO" else {"TS_DATOS_01": 4.0, "TS_AUDITORIA": 1.6, "USERS": 0.7, "TS_ESTABLE": 0.0}[o]), o)
           for (d, o), pts in hist.items()]
    u = cfg["umbrales"]
    hoy = [H(h.chequeo, h.destino, nivel_por_umbral(h.valor, u["tablespace_aviso"], u["tablespace_critico"]),
             f"{cap.numero(h.valor)} % usado de 100 MB; tamaño fijo, sin autoextend", round(h.valor, 1), h.objeto) for h in hoy]
    hs = _sin(_base_ok(), "tendencia") + hoy
    hs += tendencia.tendencia(cfg, FECHA, hoy, hist)
    return hs, hist


def _autoextend_disco_lleno():
    """Autoextend UNLIMITED con el filesystem casi lleno: la capacidad real la fija el disco, no el MAXSIZE."""
    hs = _sin_ts(_sin(_base_ok(), "passwords"))
    hs += [H("particiones", "so", "CRITICO", "/opt/oracle/oradata (/dev/vdb) al 98 % de 500000 MB", 98.0, "/opt/oracle/oradata")]
    hs += _ts_hs([ts("PDB1", "USERS", 3.92 * GB, 4 * GB), ts("PDB1", "APP_DATA", 1.2 * GB, 1.5 * GB)], libre_fs=100 * MB)
    return hs


def _smallfile_tope():
    """Smallfile con autoextend UNLIMITED y 31,6 GB: el tope físico (~32 GB con bloque de 8K) llega antes que el disco."""
    hs = _sin_ts(_sin(_base_ok(), "passwords"))
    hs += _ts_hs([ts("PDB1", "TS_VENTAS", 31.0 * GB, 31.6 * GB, maxb=TOPE_SMALL, big=False),
                  ts("PDB1", "TS_HISTORICO", 12 * GB, 20 * GB, maxb=TOPE_SMALL, big=False)], libre_fs=400 * GB)
    return hs


SIMULADO_ASM = ("Este escenario es simulado: el lab usa filesystem y no tiene ASM, así que el diskgroup DATA y sus datafiles "
                "son datos sintéticos (la lógica de capacidad es la misma).")


def _asm_lleno():
    hs = [h for h in _sin_ts(_sin(_base_ok(), "passwords", "asm"))]
    hs.append(H("asm", "-", "AVISO", "DATA al 91,2 % (300 MB utilizables, 1,2 GB libres, MOUNTED)", 91.2, "DATA"))
    hs += _ts_hs([ts("PDB1", "USERS", 5.8 * GB, 6 * GB, archivo="+DATA/FREE/DATAFILE/users.259.1"),
                  ts("PDB1", "TS_VENTAS", 2.5 * GB, 3 * GB, archivo="+DATA/FREE/DATAFILE/ventas.260.1")],
                 asm=[("DATA", 1200, 300)])
    return hs


def _fs_sobrecomprometido():
    """Cinco tablespaces con MAXSIZE de 50 GB en un FS con 10 GB libres: cada promesa por separado 'cabe'; juntas no."""
    hs = _sin_ts(_sin(_base_ok(), "passwords"))
    hs += _ts_hs([ts("PDB1", f"APP_{n}", 2 * GB, 2.5 * GB, maxb=50 * GB) for n in "ABCDE"], libre_fs=10 * GB)
    return hs


def _next_mayor():
    """TS_ARCHIVO con NEXT de 1 GB y solo 500 MB libres en el FS: no puede extenderse aunque quede espacio."""
    hs = _sin_ts(_sin(_base_ok(), "passwords"))
    hs += _ts_hs([ts("PDB1", "TS_ARCHIVO", 2.9 * GB, 3 * GB, maxb=100 * GB, inc=131072)], libre_fs=500 * MB)
    return hs


def _cambios_desde_ayer():
    hs = _sin_ts(_base_ok()) + _ts_hs([ts("PDB1", "TS_FACTURAS", 9.7 * MB, 10 * MB, auto=False, big=False)])
    hs.append(H("jobs", "PDB1", "AVISO", "ejecución FAILED, error 20001", None, "APP.JOB_NOCTURNO"))
    f = lambda c, d, o, n: {"chequeo": c, "destino": d, "objeto": o, "nivel": n, "valor": "", "detalle": "ayer"}
    ayer = [f("tablespaces", "PDB1", "TS_FACTURAS", "AVISO"), f("passwords", "PDB1", "LAB_EXPIRA", "AVISO"),
            f("jobs", "PDB1", "APP.JOB_NOCTURNO", "OK"), f("alert_log", "CDB", "", "OK")]
    return hs, (date(2026, 11, 25), ayer)


def falso(nombre: str) -> dict:
    """Datos sintéticos de un escenario: hallazgos, fecha, historico y meta."""
    hist: dict = {}
    extra: dict = {}
    if nombre == "limpio":
        hs = _limpio()
    elif nombre == "todo-ok":
        hs = _base_ok()
    elif nombre == "multiples-criticos":
        hs = _multiples_criticos()
    elif nombre == "listener-caido":
        hs = _listener_caido()
    elif nombre == "muchos-hallazgos":
        hs = _muchos()
    elif nombre == "tendencia":
        hs, hist = _tendencia()
    elif nombre == "autoextend-disco-lleno":
        hs = _autoextend_disco_lleno()
    elif nombre == "smallfile-tope-32gb":
        hs = _smallfile_tope()
    elif nombre == "asm-diskgroup-lleno":
        hs = _asm_lleno()
        extra["meta"] = {"simulado": SIMULADO_ASM}
    elif nombre == "fs-sobrecomprometido":
        hs = _fs_sobrecomprometido()
    elif nombre == "next-mayor-que-libre":
        hs = _next_mayor()
    elif nombre == "cambios-desde-ayer":
        hs, anterior = _cambios_desde_ayer()
        extra["anterior"] = anterior
    else:
        raise KeyError(nombre)
    return {"hallazgos": hs, "fecha": FECHA, "historico": hist, "meta": {"duracion_seg": 11.8, **extra.pop("meta", {})}, **extra}


def escribir(carpeta: Path, d: dict, cfg: dict | None = None) -> None:
    cfg = cfg or d.get("cfg") or config.cargar()
    carpeta.mkdir(parents=True, exist_ok=True)
    anterior = d.get("anterior")
    (carpeta / "dashboard.html").write_text(salidas.generar_html(d["hallazgos"], d["fecha"], cfg, d["meta"], d["historico"], anterior))
    (carpeta / "correo.html").write_text(salidas.generar_correo_html(d["hallazgos"], d["fecha"], cfg, d["meta"], anterior, d["historico"]))
    salidas.escribir_csv(carpeta / "metricas.csv", d["fecha"], d["hallazgos"])


# --- escenarios con el lab real -----------------------------------------------------------------------------
def _real_ctx():
    from dba.escenarios.definiciones import Ctx
    pwd = config.cargar_env().get("ORACLE_PWD")
    if not pwd:
        raise SystemExit("Falta ORACLE_PWD en .env")
    return Ctx(config.cargar(), pwd)


def _medido(ctx, overrides: dict, ventana: int) -> dict:
    import time
    from dba.escenarios.correr import correr_chequeo
    t0 = time.monotonic()
    hs = correr_chequeo(ctx, overrides, ventana)
    return {"hallazgos": hs, "fecha": FECHA, "historico": {}, "meta": {"duracion_seg": time.monotonic() - t0}}


def real(nombre: str) -> dict:
    """limpio: estado actual del lab. listener-caido: puerto cerrado (sin parar nada). multiples-criticos: inyecta los
    escenarios 1 (>95 %), 8 (ORA-00600) y 9 (sesión bloqueada) a la vez y los revierte siempre al terminar."""
    import time
    ctx = _real_ctx()
    if nombre == "limpio":
        return _medido(ctx, {}, 0)
    if nombre == "listener-caido":
        return _medido(ctx, {"destino": {"puerto": 1599, "timeout_conexion": 2}}, 0)
    if nombre != "multiples-criticos":
        raise KeyError(nombre)
    from dba.escenarios import definiciones as df
    t0 = time.time()
    try:
        df._e1_crear(ctx)
        df._e1_critico(ctx)
        df._e8(ctx)
        df._e9(ctx)
        time.sleep(6)
        ov = {"umbrales": {"bloqueo_aviso_seg": 2, "bloqueo_critico_seg": 4}}
        d = _medido(ctx, ov, int(time.time() - t0) + 2)
        d["cfg"] = config.cargar(overrides=ov)   # los umbrales del demo salen en el HTML, no los de producción
        return d
    finally:
        df._e9_revertir(ctx)
        df._e8_revertir(ctx)
        df._e1_revertir(ctx)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="dba.escenarios.visuales")
    p.add_argument("nombres", nargs="*", help=f"uno o más de {NOMBRES} (sin nombre: los falsos)")
    p.add_argument("--salidas", type=Path, default=config.RAIZ / "salidas" / "escenarios-visuales")
    p.add_argument("--real", action="store_true", help="limpio, multiples-criticos y listener-caido contra el lab (revierte todo)")
    a = p.parse_args(argv)
    for n in a.nombres or NOMBRES:
        d = real(n) if a.real and n in ("limpio", "multiples-criticos", "listener-caido") else falso(n)
        if n == "tendencia":
            escribir_historico_csv(a.salidas / n / "historico", d["historico"])
        escribir(a.salidas / n, d)
        print(f"{n}: {len(d['hallazgos'])} hallazgos -> {a.salidas / n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
