"""Los 13 escenarios. Cada uno inyecta un problema en la base del lab y sabe revertirlo.

Todo se crea con prefijos LAB_ESC / TS_ESC en PDB2 (PDB1 solo para el servicio del escenario 10), de modo que
los datos sembrados (TS_LLENO, TS_AUTOEXT, LAB_EXPIRA, JOB_FALLA) no se tocan.
Las acciones son SQL ejecutado como SYS (oracledb, SYSDBA) o comandos sh dentro del contenedor (so.exec_prefijo).
"""
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

import oracledb

from dba import capacidad, chequeos, insights, salidas, tendencia
from dba.escenarios.modelo import Escenario, Esperado, Fase
from dba.modelos import Hallazgo

PDB = "PDB2"


class Ctx:
    """Estado compartido de una corrida: contraseña, config base, conexiones y recursos temporales."""

    def __init__(self, cfg: dict, pwd: str):
        self.cfg, self.pwd = cfg, pwd
        self.raiz_salidas: Path | None = None
        self.fecha: date | None = None
        self.recursos: dict = {}

    def sys(self, pdb: str | None = None):
        d = self.cfg["destino"]
        con = oracledb.connect(user="SYS", password=self.pwd, dsn=f"{d['host']}:{d['puerto']}/{d['cdb']}",
                               mode=oracledb.AUTH_MODE_SYSDBA, tcp_connect_timeout=d["timeout_conexion"])
        if pdb:
            con.cursor().execute(f"alter session set container = {pdb}")
        return con

    def sql(self, pdb: str | None, *sentencias: str):
        con = self.sys(pdb)
        try:
            cur = con.cursor()
            for s in sentencias:
                cur.execute(s)
        finally:
            con.close()

    def limpiar(self, pdb: str | None, *sentencias: str):
        """Como sql(), pero cada sentencia tolera fallar (objeto que no existe)."""
        try:
            con = self.sys(pdb)
        except Exception:
            return
        try:
            cur = con.cursor()
            for s in sentencias:
                try:
                    cur.execute(s)
                except Exception:
                    pass
        finally:
            con.close()

    def conectar_usuario(self, usuario: str, clave: str, pdb: str = PDB):
        d = self.cfg["destino"]
        return oracledb.connect(user=usuario, password=clave, dsn=f"{d['host']}:{d['puerto']}/{pdb}",
                                tcp_connect_timeout=d["timeout_conexion"])

    def en_contenedor(self, *args: str) -> subprocess.CompletedProcess:
        """Ejecuta un comando dentro del contenedor de Oracle (so.exec_prefijo, p. ej. `container exec oracle-free`)."""
        return subprocess.run([*self.cfg["so"]["exec_prefijo"], *args], capture_output=True, text=True, timeout=120)


def clave_aleatoria() -> str:
    return f"Lab#{secrets.token_hex(8)}"


def crear_usuario(ctx: Ctx, usuario: str, extra: str = "", clave: str | None = None) -> str:
    clave = clave or clave_aleatoria()
    ctx.sql(PDB, f'create user {usuario} identified by "{clave}" {extra}', f"grant create session to {usuario}")
    return clave


def borrar_usuario(ctx: Ctx, usuario: str):
    ctx.limpiar(PDB, f"drop user {usuario} cascade")


def llenar(ctx: Ctx, tabla: str, ts: str, objetivo_pct: float):
    """Inserta lotes de 20 filas (~40 KB) hasta que el % usado (contra MAXSIZE si hay autoextend) llegue al objetivo."""
    ctx.sql(PDB, f"""
declare usado number; base number;
begin
  for i in 1..5000 loop
    select sum(case when autoextensible = 'YES' then greatest(maxbytes, bytes) else bytes end), sum(bytes)
      into base, usado from dba_data_files where tablespace_name = '{ts}';
    select usado - nvl(sum(bytes), 0) into usado from dba_free_space where tablespace_name = '{ts}';
    exit when usado / base * 100 >= {objetivo_pct};
    begin
      insert into {tabla} select 'x' from dual connect by level <= 20;
      commit;
    exception when others then exit;
    end;
  end loop;
end;""")


# 1. Tablespace al 90 % -> AVISO; >95 % -> CRITICO ---------------------------------------------------
def _e1_crear(ctx):
    ctx.sql(PDB, "create tablespace ts_esc1 datafile size 10M autoextend off extent management local uniform size 64k",
            "create user lab_esc1 no authentication quota unlimited on ts_esc1",
            "create table lab_esc1.t (c char(2000)) tablespace ts_esc1 pctfree 0")
    llenar(ctx, "lab_esc1.t", "TS_ESC1", 90.5)


def _e1_critico(ctx):
    llenar(ctx, "lab_esc1.t", "TS_ESC1", 96.5)


def _e1_revertir(ctx):
    ctx.limpiar(PDB, "drop user lab_esc1 cascade", "drop tablespace ts_esc1 including contents and datafiles")


# 2. Autoextend cerca de MAXSIZE -> AVISO; SYSTEM sin falso positivo -----------------------------------
def _e2(ctx):
    ctx.sql(PDB, "create tablespace ts_esc2 datafile size 10M autoextend on next 1M maxsize 20M extent management local uniform size 64k",
            "create user lab_esc2 no authentication quota unlimited on ts_esc2",
            "create table lab_esc2.t (c char(2000)) tablespace ts_esc2 pctfree 0")
    llenar(ctx, "lab_esc2.t", "TS_ESC2", 92)


def _e2_revertir(ctx):
    ctx.limpiar(PDB, "drop user lab_esc2 cascade", "drop tablespace ts_esc2 including contents and datafiles")


# 3. Contraseña por vencer ----------------------------------------------------------------------------
def _e3(ctx):
    ctx.sql(PDB, "create profile lab_esc3_perfil limit password_life_time 2 password_grace_time 7")
    crear_usuario(ctx, "lab_esc3", "profile lab_esc3_perfil")


def _e3_revertir(ctx):
    borrar_usuario(ctx, "lab_esc3")
    ctx.limpiar(PDB, "drop profile lab_esc3_perfil cascade")


# 4. Tres logins fallidos -> AVISO con IP y esquema ----------------------------------------------------
def _e4(ctx):
    crear_usuario(ctx, "lab_esc4")
    for _ in range(3):
        try:
            ctx.conectar_usuario("LAB_ESC4", "clave-incorrecta")
        except oracledb.DatabaseError:
            pass  # ORA-01017: es lo que queremos


# 5. Job fallido ---------------------------------------------------------------------------------------
def _e5(ctx):
    ctx.sql(PDB, "create user lab_esc5 no authentication")
    ctx.sql(PDB, """
begin
  dbms_scheduler.create_job(job_name => 'LAB_ESC5.J_FALLA', job_type => 'PLSQL_BLOCK',
    job_action => 'begin raise_application_error(-20001, ''falla de prueba del escenario 5''); end;',
    enabled => false, auto_drop => false);
  begin
    dbms_scheduler.run_job('LAB_ESC5.J_FALLA', use_current_session => true);
  exception when others then null;   -- el error es el objetivo
  end;
end;""")


def _e5_revertir(ctx):
    ctx.limpiar(PDB, "begin dbms_scheduler.purge_log(log_history => 0, which_log => 'JOB_LOG', job_name => 'LAB_ESC5.J_FALLA'); end;",
                "begin dbms_scheduler.drop_job('LAB_ESC5.J_FALLA', force => true); end;")
    borrar_usuario(ctx, "lab_esc5")


# 6. Cuenta bloqueada ------------------------------------------------------------------------------------
def _e6(ctx):
    crear_usuario(ctx, "lab_esc6")
    ctx.sql(PDB, "alter user lab_esc6 account lock")


# 7. Objeto inválido (vista sobre una tabla borrada) ---------------------------------------------------
def _e7(ctx):
    ctx.sql(PDB, "create user lab_esc7 no authentication quota unlimited on sysaux",
            "create table lab_esc7.t (a number) tablespace sysaux",
            "create view lab_esc7.v as select a from lab_esc7.t",
            "drop table lab_esc7.t purge")


# 8. ORA-00600 en el alert log ---------------------------------------------------------------------------
def _e8(ctx):
    ctx.sql(None, "begin sys.dbms_system.ksdwrt(2, 'ORA-00600: prueba de laboratorio (escenario 8)'); end;")


def _e8_revertir(ctx):
    pass  # el alert log no se puede limpiar; la verificación posterior usa una ventana que empieza después


# 9. Sesión bloqueada (dos conexiones sobre la misma fila) ----------------------------------------------
def _e9(ctx):
    clave = crear_usuario(ctx, "lab_esc9", "quota unlimited on sysaux")
    ctx.sql(PDB, "create table lab_esc9.t (id number, v number) tablespace sysaux", "insert into lab_esc9.t values (1, 0)", "commit")
    a = ctx.conectar_usuario("LAB_ESC9", clave)
    a.cursor().execute("update t set v = v + 1 where id = 1")   # A retiene el bloqueo de fila (sin commit)
    b = ctx.conectar_usuario("LAB_ESC9", clave)

    def esperar_bloqueada():
        try:
            b.cursor().execute("update t set v = v + 10 where id = 1")   # B espera a A
            b.rollback()
        except Exception:
            pass

    hilo = threading.Thread(target=esperar_bloqueada, daemon=True)
    hilo.start()
    ctx.recursos["e9"] = (a, b, hilo)


def _e9_revertir(ctx):
    a, b, hilo = ctx.recursos.pop("e9", (None, None, None))
    if a:
        try:
            a.rollback()   # libera a B
        except Exception:
            pass
    if hilo:
        hilo.join(timeout=20)
    for con in (a, b):
        try:
            con and con.close()
        except Exception:
            pass
    borrar_usuario(ctx, "lab_esc9")


# 10. Servicio detenido (dbms_service) ------------------------------------------------------------------
def _e10(ctx):
    ctx.sql("PDB1", "begin dbms_service.create_service('LAB_SVC_ESC', 'LAB_SVC_ESC'); end;",
            "begin dbms_service.start_service('LAB_SVC_ESC'); end;",
            "begin dbms_service.stop_service('LAB_SVC_ESC'); end;")


def _e10_revertir(ctx):
    ctx.limpiar("PDB1", "begin dbms_service.stop_service('LAB_SVC_ESC'); end;",
                "begin dbms_service.delete_service('LAB_SVC_ESC'); end;")


# 11. Listener caído (lsnrctl stop en el contenedor) ---------------------------------------------------------------
def _e11(ctx):
    r = ctx.en_contenedor("lsnrctl", "stop")
    if r.returncode != 0:
        raise RuntimeError(f"lsnrctl stop falló: {r.stdout[-200:]} {r.stderr[-200:]}")


def _e11_revertir(ctx):
    ctx.en_contenedor("lsnrctl", "start")
    ctx.en_contenedor("sh", "-c", "echo 'alter system register;' | sqlplus -s / as sysdba")
    limite = time.time() + 120
    while time.time() < limite:
        try:
            ctx.sys().close()
            return
        except Exception:
            time.sleep(4)
    raise RuntimeError("el listener no volvió a aceptar conexiones en 120 s")


# 12. Sin backup RMAN ---------------------------------------------------------------------------------------
def _e12(ctx):
    pass  # no hay nada que inyectar: el lab no tiene backups; el cambio es exigirlos (cfg backup_requerido=true)


# 13. Tendencia con 3 CSV históricos sintéticos -----------------------------------------------------------
def _e13(ctx):
    raiz = Path(tempfile.mkdtemp(prefix="dba-tendencia-"))
    for f, pct in [("2026-11-01", 84.0), ("2026-11-02", 86.0), ("2026-11-03", 88.0)]:
        (raiz / f).mkdir()
        salidas.escribir_csv(raiz / f / "metricas.csv", date.fromisoformat(f),
                             [Hallazgo("tablespaces", "PDB1", "AVISO", "sintético", pct, "TS_LLENO")])
    ctx.raiz_salidas, ctx.fecha = raiz, date(2026, 11, 4)


def _e13_revertir(ctx):
    if ctx.raiz_salidas:
        shutil.rmtree(ctx.raiz_salidas, ignore_errors=True)
    ctx.raiz_salidas = ctx.fecha = None


# Escenarios 14 a 17 (2026-11-27): capacidad real. Ver "Chequeo diario de DBA" en el README.
MB = 1024 * 1024
GB = 1024 * MB


def llenar_bytes(ctx: Ctx, tabla: str, ts: str, objetivo: int):
    """Inserta lotes de ~1 MB hasta que lo usado (bytes del datafile - libre) llegue a `objetivo` bytes."""
    ctx.sql(PDB, f"""
declare usado number;
begin
  for i in 1..20000 loop
    select (select sum(bytes) from dba_data_files where tablespace_name = '{ts}')
         - nvl((select sum(bytes) from dba_free_space where tablespace_name = '{ts}'), 0) into usado from dual;
    exit when usado >= {objetivo};
    begin
      insert into {tabla} select 'x' from dual connect by level <= 500;
      commit;
    exception when others then exit;
    end;
  end loop;
end;""")


def medir(ctx: Ctx, ts: str) -> tuple[int, int]:
    """(bytes del datafile, bytes usados) del tablespace, con la misma fórmula del chequeo."""
    con = ctx.sys(PDB)
    try:
        cur = con.cursor()
        cur.execute("select (select sum(bytes) from dba_data_files where tablespace_name = :t), "
                    "nvl((select sum(bytes) from dba_free_space where tablespace_name = :t), 0) from dual", t=ts)
        total, libre = cur.fetchone()
        return int(total), int(total - libre)
    finally:
        con.close()


def df_con_libre(ejecutar, libre: int):
    """Envuelve la ejecución de df: con rutas (df -P <dir>) reemplaza el disponible por `libre` bytes; sin rutas, no toca nada."""
    def f(cmd):
        salida = ejecutar(cmd)
        if cmd[-1] == "-P" or cmd[-2:] == ["df", "-P"]:
            return salida
        lineas = salida.splitlines()
        for i, ln in enumerate(lineas[1:], 1):
            p = ln.split()
            if len(p) >= 6:
                p[3] = str(int(libre) // 1024)
                lineas[i] = " ".join(p)
        return "\n".join(lineas) + "\n"
    return f


def _ajustar_datafile(ctx: Ctx, ts: str, holgura: int):
    """RESIZE del datafile a lo usado + holgura (el autoextend deja mucho espacio libre al final tras una carga)."""
    total, usado = medir(ctx, ts)
    con = ctx.sys(PDB)
    try:
        cur = con.cursor()
        cur.execute("select file_name from dba_data_files where tablespace_name = :t", t=ts)
        archivo = cur.fetchone()[0]
        cur.execute(f"alter database datafile '{archivo}' resize {-(-(usado + holgura) // MB)}M")
    finally:
        con.close()


def _df_libre_para(ctx: Ctx, ts: str, fraccion: float):
    """Deja el libre del filesystem tal que lo usado de `ts` sea `fraccion` de su capacidad real (bytes del datafile + libre)."""
    total, usado = medir(ctx, ts)
    libre = max(0, int(usado / fraccion - total))
    ctx.recursos["so"] = df_con_libre(chequeos.ejecutar_comando, libre)


def _quitar_df(ctx: Ctx):
    ctx.recursos.pop("so", None)


# 14. Autoextend UNLIMITED con el filesystem casi lleno: la capacidad real la fija el disco ----------------------
def _e14_crear(ctx):
    ctx.sql(PDB, "create tablespace ts_esc14 datafile size 20M autoextend on next 1M maxsize unlimited extent management local uniform size 64k",
            "create user lab_esc14 no authentication quota unlimited on ts_esc14",
            "create table lab_esc14.t (c char(2000)) tablespace ts_esc14 pctfree 0")
    llenar_bytes(ctx, "lab_esc14.t", "TS_ESC14", 60 * MB)
    _ajustar_datafile(ctx, "TS_ESC14", 2 * MB)       # el autoextend sobre-crece al llenar: se recorta para que el % sea medible
    _df_libre_para(ctx, "TS_ESC14", 0.90)


def _e14_critico(ctx):
    _df_libre_para(ctx, "TS_ESC14", 0.97)


def _e14_revertir(ctx):
    _quitar_df(ctx)
    ctx.limpiar(PDB, "drop user lab_esc14 cascade", "drop tablespace ts_esc14 including contents and datafiles")


# 15. Smallfile en su tope físico (tope reducido a ~100 MB para no crear 32 GB) ----------------------------------
BLOQUES_TOPE_SIMULADO = 12800          # 100 MB con bloque de 8K


def _e15(ctx):
    capacidad.BLOQUES_SMALLFILE = BLOQUES_TOPE_SIMULADO
    ctx.sql(PDB, "create smallfile tablespace ts_esc15 datafile size 98M autoextend on next 1M maxsize unlimited extent management local uniform size 64k",
            "create user lab_esc15 no authentication quota unlimited on ts_esc15",
            "create table lab_esc15.t (c char(2000)) tablespace ts_esc15 pctfree 0")
    llenar_bytes(ctx, "lab_esc15.t", "TS_ESC15", 96 * MB)


def _e15_revertir(ctx):
    capacidad.BLOQUES_SMALLFILE = capacidad.BLOQUES_SMALLFILE_REAL
    ctx.limpiar(PDB, "drop user lab_esc15 cascade", "drop tablespace ts_esc15 including contents and datafiles")


# 16. Cambios desde ayer: un CSV de "ayer" construido con la línea base real + 1 resuelto + 1 que empeora ---------
def _e16(ctx):
    from dba.escenarios.correr import correr_chequeo
    base = correr_chequeo(ctx, {}, 0)
    ctx.sql(PDB, "create tablespace ts_esc16 datafile size 10M autoextend off extent management local uniform size 64k",
            "create user lab_esc16 no authentication quota unlimited on ts_esc16",
            "create table lab_esc16.t (c char(2000)) tablespace ts_esc16 pctfree 0")
    llenar_bytes(ctx, "lab_esc16.t", "TS_ESC16", int(9.65 * MB))        # hoy: CRITICO (96,5 %)
    ctx.sql(PDB, "alter user lab_esc16 account lock")               # hoy: cuenta bloqueada nueva
    raiz = Path(tempfile.mkdtemp(prefix="dba-ayer-"))
    ctx.raiz_salidas, ctx.fecha = raiz, date.today()
    ayer = ctx.fecha.fromordinal(ctx.fecha.toordinal() - 1)
    (raiz / ayer.isoformat()).mkdir()
    salidas.escribir_csv(raiz / ayer.isoformat() / "metricas.csv", ayer, [
        *base,
        Hallazgo("tablespaces", PDB, "AVISO", "ayer al 90 %", 90.0, "TS_ESC16"),                       # hoy CRITICO: empeoró
        Hallazgo("jobs", PDB, "AVISO", "ejecución FAILED, error 20001", None, "LAB_FANTASMA.JOB")])    # hoy no aparece: resuelto


def _e16_comprobar(ctx, hs):
    f, filas = tendencia.leer_anterior(ctx.raiz_salidas, ctx.fecha)
    d = insights.diff_desde_ayer(hs, filas)

    def en(lista, chequeo, objeto):
        return [x for x in lista if x["chequeo"] == chequeo and x["objeto"] == objeto]
    res = []
    for etiqueta, lista, chequeo, objeto in (("nuevo", d["nuevos"], "cuentas", "LAB_ESC16"),
                                             ("resuelto", d["resueltos"], "jobs", "LAB_FANTASMA.JOB"),
                                             ("empeoró", d["empeoraron"], "tablespaces", "TS_ESC16")):
        x = en(lista, chequeo, objeto)
        res.append((f"diff vs {f}: {etiqueta} {chequeo}/{objeto}", f"{x[0]['antes']} -> {x[0]['ahora']}" if x else "no aparece", bool(x)))
    return res


def _e16_revertir(ctx):
    if ctx.raiz_salidas:
        shutil.rmtree(ctx.raiz_salidas, ignore_errors=True)
    ctx.raiz_salidas = ctx.fecha = None
    ctx.limpiar(PDB, "drop user lab_esc16 cascade", "drop tablespace ts_esc16 including contents and datafiles")


# 17. SIMULADO: diskgroup ASM casi lleno (el lab no tiene ASM; se añade un datafile y un diskgroup sintéticos a la lectura real)
class DBConASMSimulado:
    """Envuelve la conexión real: añade a las consultas de tablespaces un datafile ASM sintético y el diskgroup DATA."""

    def __init__(self, db):
        self.db = db

    def filas(self, sql, **binds):
        if sql == chequeos.SQL_ASM_USABLE:
            return [("DATA", 1200, 300)]
        filas = self.db.filas(sql, **binds)
        if sql not in (chequeos.SQL_DATAFILES, chequeos.SQL_LIBRE):
            return filas
        con = next((c for c, n in self.db.filas("select con_id, name from v$containers") if n == PDB), 5)
        if sql == chequeos.SQL_DATAFILES:
            return [*filas, (con, "TS_ASM_SIM", "+DATA/FREE/DATAFILE/ts_asm_sim.259.1", 6 * GB, 4294967293 * 8192, "YES", 128, "YES", 8192, 0)]
        return [*filas, (con, "TS_ASM_SIM", int(0.2 * GB))]


def _e17(ctx):
    ctx.recursos["db_envoltura"] = DBConASMSimulado


def _e17_revertir(ctx):
    ctx.recursos.pop("db_envoltura", None)


# 18. SIMULADO (df inyectado): FS sobrecomprometido por MAXSIZE finito. Tres tablespaces con MAXSIZE de 3 GB prometen ~9 GB;
#     con el libre reducido a 5 GB (~1 % de 500 GB) el filesystem pasa a CRITICO. Los UNLIMITED del lab no cuentan. ----------
def _e18(ctx):
    for n in "abc":
        ctx.sql(PDB, f"create tablespace ts_esc18{n} datafile size 10M autoextend on next 1M maxsize 3G")
    ctx.recursos["so"] = df_con_libre(chequeos.ejecutar_comando, 5 * GB)


def _e18_revertir(ctx):
    _quitar_df(ctx)
    ctx.limpiar(PDB, *[f"drop tablespace ts_esc18{n} including contents and datafiles" for n in "abc"])


# 19. NEXT mayor que el libre (df inyectado con 20 MB libres): el datafile no puede extenderse ----------------------------
def _e19(ctx):
    ctx.sql(PDB, "create tablespace ts_esc19 datafile size 10M autoextend on next 64M maxsize 1G extent management local uniform size 64k")
    ctx.recursos["so"] = df_con_libre(chequeos.ejecutar_comando, 20 * MB)


def _e19_revertir(ctx):
    _quitar_df(ctx)
    ctx.limpiar(PDB, "drop tablespace ts_esc19 including contents and datafiles")


def E(chequeo, destino, objeto, nivel, detalle=""):
    return Esperado(chequeo, destino, objeto, nivel, detalle)


ESCENARIOS = [
    Escenario(1, "Tablespace al 90 % y luego >95 %",
              [Fase(_e1_crear, [E("tablespaces", PDB, "TS_ESC1", "AVISO")]),
               Fase(_e1_critico, [E("tablespaces", PDB, "TS_ESC1", "CRITICO")])], _e1_revertir),
    Escenario(2, "Autoextend cerca de MAXSIZE; SYSTEM sin falso positivo",
              [Fase(_e2, [E("tablespaces", PDB, "TS_ESC2", "AVISO", "MAXSIZE (20 MB)"),
                          E("tablespaces", PDB, "SYSTEM", "OK"), E("tablespaces", PDB, "SYSAUX", "OK")])], _e2_revertir),
    Escenario(3, "Contraseña por vencer (LAB_ESC3)",
              [Fase(_e3, [E("passwords", PDB, "LAB_ESC3", "AVISO")])], _e3_revertir),
    Escenario(4, "3 logins fallidos con IP y esquema",
              [Fase(_e4, [E("logins_fallidos", PDB, "LAB_ESC4", "AVISO", "ORA-01017")])],
              lambda ctx: borrar_usuario(ctx, "lab_esc4")),
    Escenario(5, "Job fallido", [Fase(_e5, [E("jobs", PDB, "LAB_ESC5.J_FALLA", "AVISO", "20001")])], _e5_revertir),
    Escenario(6, "Cuenta bloqueada", [Fase(_e6, [E("cuentas", PDB, "LAB_ESC6", "AVISO", "LOCKED")])],
              lambda ctx: borrar_usuario(ctx, "lab_esc6")),
    Escenario(7, "Objeto inválido (vista sobre tabla borrada)",
              [Fase(_e7, [E("invalidos", PDB, "LAB_ESC7", "AVISO")])], lambda ctx: borrar_usuario(ctx, "lab_esc7")),
    Escenario(8, "ORA-00600 en el alert log", [Fase(_e8, [E("alert_log", "CDB", "ORA-00600", "CRITICO")])], _e8_revertir),
    Escenario(9, "Sesión bloqueada (misma fila, dos conexiones)",
              [Fase(_e9, [E("bloqueos", PDB, None, "AVISO", "LAB_ESC9")], pausa=6)], _e9_revertir,
              cfg={"umbrales": {"bloqueo_aviso_seg": 3}}),
    Escenario(10, "Servicio detenido (dbms_service)",
              [Fase(_e10, [E("servicios", "PDB1", "LAB_SVC_ESC", "AVISO")])], _e10_revertir),
    Escenario(11, "Listener caído (lsnrctl stop)",
              [Fase(_e11, [E("servicios", s, "", "CRITICO", "no conecta") for s in ("FREE", "FREEPDB1", "PDB1", "PDB2", "PDB3")]
                    + [E("chequeos_sql", "CDB", "", "CRITICO")], pausa=2)], _e11_revertir),
    Escenario(12, "Sin backup RMAN (se exige backup)",
              [Fase(_e12, [E("backups", "-", "", "AVISO", "sin backups")])], lambda ctx: None,
              cfg={"chequeos": {"backup_requerido": True}}),
    Escenario(13, "Tendencia con 3 CSV históricos sintéticos",
              [Fase(_e13, [E("tendencia", "PDB1", "TS_LLENO", "CRITICO", "días")])], _e13_revertir),
    Escenario(14, "Autoextend UNLIMITED con el filesystem casi lleno (df inyectado) -> limitado por disco",
              [Fase(_e14_crear, [E("tablespaces", PDB, "TS_ESC14", "AVISO", "limitado por disco")]),
               Fase(_e14_critico, [E("tablespaces", PDB, "TS_ESC14", "CRITICO", "libres")])], _e14_revertir),
    Escenario(15, "Smallfile en su tope físico (tope reducido a 100 MB, simulado) -> datafile_tope",
              [Fase(_e15, [E("tablespaces", PDB, "TS_ESC15", "CRITICO", "tope físico"), E("datafile_tope", PDB, "TS_ESC15", "CRITICO")])],
              _e15_revertir),
    Escenario(16, "Cambios desde ayer: 1 nuevo, 1 resuelto y 1 que empeora",
              [Fase(_e16, [E("tablespaces", PDB, "TS_ESC16", "CRITICO"), E("cuentas", PDB, "LAB_ESC16", "AVISO", "LOCKED")],
                    comprobar=_e16_comprobar)], _e16_revertir),
    Escenario(17, "SIMULADO (lab sin ASM): diskgroup DATA con 300 MB utilizables",
              [Fase(_e17, [E("tablespaces", PDB, "TS_ASM_SIM", "AVISO", "300 MB libres en diskgroup DATA")])], _e17_revertir),
    Escenario(18, "SIMULADO (df inyectado, FS con 5 GB libres): filesystem sobrecomprometido por 3 MAXSIZE finitos de 3 GB",
              [Fase(_e18, [E("filesystems", "so", "/opt/oracle/oradata", "CRITICO", "sobrecomprometido")])], _e18_revertir),
    Escenario(19, "NEXT (64 MB) mayor que el libre (df inyectado, 20 MB libres): el datafile no puede extenderse",
              [Fase(_e19, [E("next_mayor", PDB, "TS_ESC19", "AVISO", "no puede extenderse")])], _e19_revertir),
]
