"""Chequeos del DBA diario. Cada función devuelve una lista de Hallazgo y nunca lanza por datos raros.

`db` es cualquier objeto con `filas(sql, **binds) -> list[tuple]` (conexión real o falsa).
Las consultas siguen la skill oracle-db (monitoring/space-management, alert-log-analysis, rman, data-guard)
y las vistas cdb_* / v$ de Oracle 26ai Free.
"""
import hashlib
import posixpath
import re
import shlex
import subprocess
from pathlib import Path

from dba import capacidad as cap
from dba.modelos import Hallazgo, nivel_por_umbral

MB = 1024 * 1024


def _ventana_seg(cfg) -> int:
    u = cfg["umbrales"]
    return int(u["ventana_segundos"]) if "ventana_segundos" in u else int(u["ventana_horas"]) * 3600


def _contenedores(db) -> dict:
    return {int(cid): nombre for cid, nombre in db.filas("select con_id, name from v$containers")}


def _destino(nombres: dict, con_id) -> str:
    return nombres.get(int(con_id), f"con_id {con_id}")


def _ok(chequeo, detalle, destino="-"):
    return [Hallazgo(chequeo, destino, "OK", detalle)]


# 1. Particiones del sistema operativo -------------------------------------------------------------
def comando_df(cfg, rutas=()) -> list[str]:
    """`df -P` del sistema operativo; con `rutas`, el df de cada directorio (una línea por ruta, en ese orden).

    df sin argumentos oculta los montajes repetidos del mismo dispositivo (en un contenedor, el de oradata puede salir como /etc/hosts);
    con la ruta, df informa el filesystem real donde vive el archivo.
    """
    so = cfg["so"]
    if so["transporte"] == "ssh":
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                f"{so['ssh_usuario']}@{so['ssh_host']}", " ".join(["df -P", *map(shlex.quote, rutas)])]
    return [*so["exec_prefijo"], "df", "-P", *rutas]


def ejecutar_comando(cmd: list[str]) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} salió con {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


def particiones(cfg, ejecutar=ejecutar_comando) -> list[Hallazgo]:
    try:
        salida = ejecutar(comando_df(cfg))
    except Exception as e:
        return [Hallazgo("particiones", "so", "CRITICO", f"no se pudo ejecutar df: {e}")]
    so, u = cfg["so"], cfg["umbrales"]
    hs = []
    for linea in salida.splitlines()[1:]:
        p = linea.split()
        if len(p) < 6 or not p[4].endswith("%"):
            continue
        fs, pct, montaje = p[0], float(p[4][:-1]), p[5]
        if fs in so["df_ignorar_tipos"] or montaje in so["df_ignorar_montajes"]:
            continue
        nivel = nivel_por_umbral(pct, u["particion_aviso"], u["particion_critico"])
        hs.append(Hallazgo("particiones", "so", nivel,
                           f"{montaje} ({fs}) al {cap.numero(pct, 0)} % de {cap.kb_legibles(int(p[1]))}", pct, montaje))
    return hs or [Hallazgo("particiones", "so", "NO_APLICA", "df no devolvió particiones")]


# 2. ASM -------------------------------------------------------------------------------------------
def asm(db, cfg) -> list[Hallazgo]:
    try:
        filas = db.filas("select name, total_mb, free_mb, state from v$asm_diskgroup")
    except Exception:
        filas = []
    if not filas:
        return [Hallazgo("asm", "-", "NO_APLICA", "sin diskgroups ASM (instancia con sistema de archivos)")]
    u, hs = cfg["umbrales"], []
    for nombre, total, libre, estado in filas:
        pct = (total - libre) / total * 100 if total else 0
        nivel = nivel_por_umbral(pct, u["asm_aviso"], u["asm_critico"])
        hs.append(Hallazgo("asm", "-", nivel, f"{nombre} al {cap.numero(pct)} % ({cap.bytes_legibles(libre * MB)} libres, {estado})", pct, nombre))
    return hs


# 3. Tablespaces: capacidad REAL (todas las PDB desde la CDB) ------------------------------------------------
# La capacidad de un tablespace no es su MAXSIZE: es min(tope efectivo del datafile, espacio libre del filesystem o del
# diskgroup ASM donde vive), y los datafiles de un mismo filesystem comparten ese libre (ver dba/capacidad.py).
# NO_RESULT_CACHE: cdb_free_space se sirve desde la result cache y un chequeo repetido en pocos minutos ve datos viejos.
SQL_DATAFILES = """
select /*+ NO_RESULT_CACHE */ f.con_id, f.tablespace_name, f.file_name, f.bytes, f.maxbytes, f.autoextensible,
       f.increment_by, t.bigfile, t.block_size, f.temporal
  from (select con_id, tablespace_name, file_name, bytes, maxbytes, autoextensible, increment_by, 0 temporal from cdb_data_files
        union all
        select con_id, tablespace_name, file_name, bytes, maxbytes, autoextensible, increment_by, 1 from cdb_temp_files) f
  join cdb_tablespaces t on t.con_id = f.con_id and t.tablespace_name = f.tablespace_name
 order by f.con_id, f.tablespace_name, f.file_name"""
SQL_LIBRE = """
select /*+ NO_RESULT_CACHE */ con_id, tablespace_name, sum(bytes)
  from (select con_id, tablespace_name, bytes from cdb_free_space
        union all
        select con_id, tablespace_name, free_space from cdb_temp_free_space)
 group by con_id, tablespace_name"""
SQL_ASM_USABLE = "select name, free_mb, usable_file_mb from v$asm_diskgroup"


def _espacios(db, cfg, archivos, ejecutar_so) -> dict:
    """nombre de datafile -> cap.Espacio (None si no se pudo medir). Filesystem: df -P del directorio; ASM: usable_file_mb."""
    resultado: dict = {}
    dirs = []
    for a in archivos:
        if not a.nombre.startswith("+"):
            d = posixpath.dirname(a.nombre)
            if d not in dirs:
                dirs.append(d)
    por_dir: dict = {}
    if dirs:
        try:
            lineas = [ln.split() for ln in ejecutar_so(comando_df(cfg, dirs)).splitlines()[1:] if ln.strip()]
            if len(lineas) == len(dirs):
                for d, p in zip(dirs, lineas):
                    if len(p) >= 6 and p[3].isdigit():
                        por_dir[d] = cap.Espacio(p[5], p[5], int(p[3]) * 1024, "fs", int(p[1]) * 1024)
        except Exception:
            por_dir = {}
    asm: dict = {}
    if any(a.nombre.startswith("+") for a in archivos):
        try:
            for nombre, _libre, usable in db.filas(SQL_ASM_USABLE):
                asm[str(nombre).upper()] = cap.Espacio("+" + str(nombre), f"diskgroup {nombre}", max(0, int(usable or 0)) * MB, "asm")
        except Exception:
            asm = {}
    for a in archivos:
        if a.nombre.startswith("+"):
            resultado[a.nombre] = asm.get(a.nombre[1:].split("/")[0].upper())
        else:
            resultado[a.nombre] = por_dir.get(posixpath.dirname(a.nombre))
    return resultado


def tablespaces(db, cfg, ejecutar_so=None) -> list[Hallazgo]:
    ejecutar_so = ejecutar_so or ejecutar_comando
    nombres, u = _contenedores(db), cfg["umbrales"]
    archivos = [cap.Archivo(int(con), ts, nombre, int(b or 0), int(mx or 0), auto == "YES", int(inc or 0), big == "YES", int(bs),
                            bool(temp))
                for con, ts, nombre, b, mx, auto, inc, big, bs, temp in db.filas(SQL_DATAFILES)
                if _destino(nombres, con) != "PDB$SEED"]
    if not archivos:
        return [Hallazgo("tablespaces", "-", "NO_APLICA", "sin tablespaces que medir")]
    libres = {(int(c), ts): int(b or 0) for c, ts, b in db.filas(SQL_LIBRE)}
    espacio_de = _espacios(db, cfg, archivos, ejecutar_so)
    por_ts: dict = {}
    for a in archivos:
        por_ts.setdefault((a.con_id, a.ts), []).append(a)
    hs, usados_fs = [], {}
    for (con, ts), fs in por_ts.items():
        destino = _destino(nombres, con)
        actual = sum(a.bytes for a in fs)
        usado = max(0, actual - libres.get((con, ts), 0))
        r = cap.evaluar(fs, espacio_de, usado)
        pct = round(r.pct, 2)
        nivel = nivel_por_umbral(r.pct, u["tablespace_aviso"], u["tablespace_critico"])
        pct_actual = round(usado / actual * 100, 1) if actual else 0.0
        if r.causa == "sin_autoextend":
            detalle = (f"{cap.pct_legible(round(r.pct, 1))} usado de {cap.bytes_legibles(r.capacidad)}; "
                       f"libre {cap.bytes_legibles(r.capacidad - usado)}; {r.limite_txt}")
        else:
            detalle = (f"{cap.pct_legible(round(r.pct, 1))} de la capacidad real ({cap.bytes_legibles(r.capacidad)}); "
                       f"{cap.bytes_legibles(usado)} usados de {cap.bytes_legibles(actual)} asignados; {r.limite_txt}")
        datos = {"capacidad": r.capacidad, "usado": usado, "actual": actual, "causa": r.causa, "limite": r.limite_txt,
                 "maxsize_declarado": r.maxsize_declarado, "archivos": r.archivos, "temporal": fs[0].temporal}
        hs.append(Hallazgo("tablespaces", destino, nivel, detalle, pct, ts, archivo=fs[0].nombre,
                           autoextend=any(a.autoext for a in fs), ilimitado=any(cap.es_ilimitado(a) for a in fs),
                           pct_actual=pct_actual, datos=datos))
        # Datafile pegado a su tope físico (smallfile ~32 GB con bloque de 8K): ya no puede crecer aunque haya disco.
        topados = [(a.bytes / cap.tope_del_archivo(a) * 100, a) for a in fs if cap.es_ilimitado(a)]
        if topados:
            p_tope, a = max(topados, key=lambda x: x[0])
            if p_tope >= u["tablespace_aviso"]:
                tipo = "bigfile" if a.bigfile else "smallfile"
                hs.append(Hallazgo(
                    "datafile_tope", destino, nivel_por_umbral(p_tope, u["tablespace_aviso"], u["tablespace_critico"]),
                    f"{posixpath.basename(a.nombre)} mide {cap.bytes_legibles(a.bytes)} de {cap.bytes_legibles(cap.tope_del_archivo(a))} "
                    f"máximos de un {tipo} con bloque de {a.block_size // 1024}K ({cap.pct_legible(round(p_tope, 1))} del tope físico)",
                    round(p_tope, 2), ts, archivo=a.nombre,
                    datos={"bytes": a.bytes, "tope": cap.tope_del_archivo(a), "bigfile": a.bigfile, "block_size": a.block_size}))
        if r.maxsize_inalcanzable:
            hs.append(Hallazgo("maxsize", destino, "AVISO",
                               f"MAXSIZE declarado ({cap.bytes_legibles(r.maxsize_declarado)}) mayor que lo que el disco permite "
                               f"({cap.bytes_legibles(r.capacidad)} de capacidad real): el tope nunca se alcanzará",
                               None, ts, archivo=fs[0].nombre, datos={"declarado": r.maxsize_declarado, "capacidad": r.capacidad}))
        if r.bloqueados:
            a = max(r.bloqueados, key=cap.next_bytes)
            libre = espacio_de[a.nombre].libre
            hs.append(Hallazgo(
                "next_mayor", destino, "AVISO",
                f"el NEXT de {posixpath.basename(a.nombre)} ({cap.bytes_legibles(cap.next_bytes(a))}) es mayor que los "
                f"{cap.bytes_legibles(libre)} libres de {espacio_de[a.nombre].etiqueta}: no puede extenderse aunque quede espacio "
                f"(ORA-01653 o ORA-01652)", None, ts, archivo=a.nombre, autoextend=True,
                datos={"next": cap.next_bytes(a), "libre": libre, "etiqueta": espacio_de[a.nombre].etiqueta,
                       "block_size": a.block_size, "archivos": len(r.bloqueados)}))
        for a in fs:
            e = espacio_de.get(a.nombre)
            if e is not None:
                g = usados_fs.setdefault(e.clave, {"e": e, "datafiles": 0, "ts": set(), "comprometido": 0, "ilimitados": 0})
                g["datafiles"] += 1
                g["ts"].add((con, ts))
                if cap.es_ilimitado(a):
                    g["ilimitados"] += 1          # no es una promesa: lo frena el disco, no suma al sobrecompromiso
                else:
                    g["comprometido"] += cap.crecimiento(a, e)
    for g in usados_fs.values():
        e, comprometido = g["e"], g["comprometido"]
        tipo = "diskgroup ASM" if e.tipo == "asm" else "filesystem"
        pct_uso = (e.total - e.libre) / e.total * 100 if e.total else None
        sobre = comprometido > e.libre
        base = f"{g['datafiles']} datafile(s) de {len(g['ts'])} tablespace(s)"
        if sobre:
            nivel = "CRITICO" if pct_uso is not None and pct_uso >= u["particion_aviso"] else "AVISO"
            detalle = (f"{tipo} {e.etiqueta} sobrecomprometido: los datafiles con MAXSIZE finito pueden pedir {cap.bytes_legibles(comprometido)} "
                       f"y hay {cap.bytes_legibles(e.libre)} libres ({base})")
            if nivel == "CRITICO":
                detalle += f"; el {tipo} ya está al {cap.numero(pct_uso, 0)} % de uso"
        else:
            nivel = "OK"
            detalle = (f"{tipo} {e.etiqueta}: {cap.bytes_legibles(e.libre)} libres compartidos por {base}; crecimiento comprometido "
                       f"por MAXSIZE finito {cap.bytes_legibles(comprometido)}")
            if g["ilimitados"]:
                detalle += (f"; {g['ilimitados']} datafiles UNLIMITED compiten por {cap.bytes_legibles(e.libre)} libres; "
                            f"el límite real es el disco")
        hs.append(Hallazgo("filesystems", "so", nivel, detalle, None if pct_uso is None else round(pct_uso, 1), e.etiqueta,
                           datos={"datafiles": g["datafiles"], "tablespaces": len(g["ts"]), "libre": e.libre, "total": e.total,
                                  "tipo": e.tipo, "comprometido": comprometido, "sobrecomprometido": sobre, "ilimitados": g["ilimitados"],
                                  "pct_uso": pct_uso}))
    return hs


# 4. Contraseñas por vencer -------------------------------------------------------------------------
def passwords(db, cfg) -> list[Hallazgo]:
    nombres, u, hs = _contenedores(db), cfg["umbrales"], []
    filas = db.filas("""select con_id, username, expiry_date - sysdate from cdb_users
                         where oracle_maintained = 'N' and expiry_date is not null
                           and account_status in ('OPEN', 'EXPIRED(GRACE)')""")
    for con_id, usuario, dias in filas:
        if dias > u["password_dias_aviso"]:
            continue
        nivel = "CRITICO" if dias <= u["password_dias_critico"] else "AVISO"
        hs.append(Hallazgo("passwords", _destino(nombres, con_id), nivel,
                           f"la contraseña vence en {cap.numero(dias)} días", round(dias, 2), usuario))
    return hs or _ok("passwords", f"ninguna contraseña vence en {u['password_dias_aviso']} días")


# 5. Cuentas bloqueadas o expiradas -------------------------------------------------------------------
def cuentas(db, cfg) -> list[Hallazgo]:
    nombres = _contenedores(db)
    filas = db.filas("""select con_id, username, account_status from cdb_users
                         where oracle_maintained = 'N' and account_status not in ('OPEN', 'EXPIRED(GRACE)')""")
    hs = [Hallazgo("cuentas", _destino(nombres, con_id), "AVISO", f"cuenta {estado}", None, usuario)
          for con_id, usuario, estado in filas]
    return hs or _ok("cuentas", "ninguna cuenta de usuario bloqueada ni expirada")


# 6. Jobs fallidos ------------------------------------------------------------------------------------
def jobs(db, cfg) -> list[Hallazgo]:
    nombres = _contenedores(db)
    filas = db.filas("""select con_id, owner, job_name, status, error#
                          from cdb_scheduler_job_run_details
                         where status <> 'SUCCEEDED'
                           and log_date > systimestamp - numtodsinterval(:seg, 'SECOND')
                         order by log_date""", seg=_ventana_seg(cfg))
    hs = [Hallazgo("jobs", _destino(nombres, con_id), "AVISO", f"ejecución {estado}, error {err}", None, f"{dueno}.{job}")
          for con_id, dueno, job, estado, err in filas]
    return hs or _ok("jobs", "sin jobs fallidos en la ventana")


# 7. Logins fallidos ----------------------------------------------------------------------------------
def enmascarar_host(host) -> str:
    """Nombre estable y no reversible a simple vista del equipo cliente: cliente-<6 hex del SHA-256>."""
    return "cliente-" + hashlib.sha256(str(host).encode()).hexdigest()[:6]


def logins_fallidos(db, cfg) -> list[Hallazgo]:
    nombres, u, hs = _contenedores(db), cfg["umbrales"], []
    ocultar = cfg.get("sanitizacion", {}).get("ocultar_hostnames", True)
    filas = db.filas("""select con_id, dbusername,
                               nvl(regexp_substr(authentication_type, 'HOST=([^)]+)', 1, 1, null, 1), '?') ip,
                               userhost, count(*) n
                          from cdb_unified_audit_trail
                         where return_code = 1017
                           and event_timestamp_utc > sys_extract_utc(systimestamp) - numtodsinterval(:seg, 'SECOND')
                         group by con_id, dbusername, regexp_substr(authentication_type, 'HOST=([^)]+)', 1, 1, null, 1), userhost
                         order by n desc""", seg=_ventana_seg(cfg))
    for con_id, usuario, ip, host, n in filas:
        nivel = nivel_por_umbral(n, u["logins_fallidos_aviso"], u["logins_fallidos_critico"])
        equipo = enmascarar_host(host) if ocultar else host
        hs.append(Hallazgo("logins_fallidos", _destino(nombres, con_id), nivel,
                           f"{n} logins fallidos (ORA-01017) desde IP {ip} (equipo {equipo})", n, usuario))
    return hs or _ok("logins_fallidos", "sin logins fallidos en la ventana")


# 8. Servicios y listener ----------------------------------------------------------------------------
def conexion_servicios(cfg, conectar) -> list[Hallazgo]:
    """`conectar(servicio)` abre y cierra una conexión; si falla, lanza. Un fallo es CRITICO con el error."""
    d, hs = cfg["destino"], []
    for servicio in [d["cdb"], *d["pdbs"]]:
        try:
            conectar(servicio)
            hs.append(Hallazgo("servicios", servicio, "OK", "conexión correcta"))
        except Exception as e:
            hs.append(Hallazgo("servicios", servicio, "CRITICO", f"no conecta: {' '.join(str(e).split())[:220]}"))
    return hs


def servicios_definidos(db, cfg) -> list[Hallazgo]:
    nombres = _contenedores(db)
    filas = db.filas("""select d.con_id, d.name from cdb_services d
                         where d.name not like 'SYS$%'
                           and not exists (select 1 from v$active_services s
                                            where s.con_id = d.con_id and upper(s.name) = upper(d.name))""")
    hs = [Hallazgo("servicios", _destino(nombres, con_id), "AVISO", "servicio definido pero no activo", None, nombre)
          for con_id, nombre in filas]
    return hs or _ok("servicios", "todos los servicios definidos están activos")


# 9. Backups RMAN ------------------------------------------------------------------------------------
def backups(db, cfg) -> list[Hallazgo]:
    if not cfg["chequeos"]["backup_requerido"]:
        return [Hallazgo("backups", "-", "NO_APLICA", "backup RMAN no requerido en este entorno (lab sin RMAN)")]
    filas = db.filas("""select status, input_type, round((sysdate - end_time) * 24, 1)
                          from v$rman_backup_job_details where end_time is not null
                         order by end_time desc""")
    limite = cfg["umbrales"]["backup_horas"]
    if not filas:
        return [Hallazgo("backups", "-", "AVISO", "sin backups RMAN registrados")]
    ultimo = filas[0]
    if not ultimo[0].startswith("COMPLETED"):
        return [Hallazgo("backups", "-", "CRITICO", f"el último backup ({ultimo[1]}) terminó {ultimo[0]} hace {ultimo[2]} h", ultimo[2])]
    if ultimo[2] > limite:
        return [Hallazgo("backups", "-", "AVISO", f"último backup correcto hace {ultimo[2]} h (límite {limite} h)", ultimo[2])]
    return [Hallazgo("backups", "-", "OK", f"último backup correcto hace {ultimo[2]} h", ultimo[2])]


# 10. FRA ---------------------------------------------------------------------------------------------
def fra(db, cfg) -> list[Hallazgo]:
    filas = db.filas("select name, space_limit, space_used, space_reclaimable from v$recovery_file_dest")
    if not filas or not filas[0][1]:
        return [Hallazgo("fra", "-", "NO_APLICA", "FRA no configurada (db_recovery_file_dest vacío)")]
    nombre, limite, usado, recuperable = filas[0]
    pct = (usado - (recuperable or 0)) / limite * 100
    u = cfg["umbrales"]
    por_tipo = [f"{t} {cap.numero(p)} %" for t, p, _r in
                db.filas("select file_type, percent_space_used, percent_space_reclaimable from v$recovery_area_usage")
                if p and p > 0]
    detalle = f"{nombre}: {cap.numero(pct)} % usado (descontando recuperable)" + (f"; {', '.join(por_tipo)}" if por_tipo else "")
    return [Hallazgo("fra", "-", nivel_por_umbral(pct, u["fra_aviso"], u["fra_critico"]), detalle, round(pct, 2))]


# 11. Alert log ---------------------------------------------------------------------------------------
_ORA = re.compile(r"ORA-\d{5}")


def alert_log(db, cfg) -> list[Hallazgo]:
    ch = cfg["chequeos"]
    filas = db.filas("""select message_text from v$diag_alert_ext
                         where originating_timestamp > systimestamp - numtodsinterval(:seg, 'SECOND')
                           and message_text like '%ORA-%'
                         order by originating_timestamp""", seg=_ventana_seg(cfg))
    cuentas_ora: dict[str, int] = {}
    for (texto,) in filas:
        if any(p in texto for p in ch["alert_ignorar"]):
            continue
        m = _ORA.search(texto)
        if m:
            cuentas_ora[m.group()] = cuentas_ora.get(m.group(), 0) + 1
    hs = [Hallazgo("alert_log", "CDB", "CRITICO" if codigo in ch["alert_criticos"] else "AVISO",
                   f"{codigo} aparece {n} {'vez' if n == 1 else 'veces'} en el alert log", n, codigo)
          for codigo, n in sorted(cuentas_ora.items())]
    return hs or _ok("alert_log", "sin errores ORA- relevantes en la ventana", "CDB")


# 12. Sesiones bloqueadas ----------------------------------------------------------------------------
def bloqueos(db, cfg) -> list[Hallazgo]:
    nombres, u, hs = _contenedores(db), cfg["umbrales"], []
    filas = db.filas("""select s.con_id, s.sid, s.username, s.blocking_session, b.username, s.seconds_in_wait, s.event
                          from v$session s left join v$session b on b.sid = s.blocking_session
                         where s.blocking_session is not null""")
    for con_id, sid, usuario, bsid, busuario, seg, evento in filas:
        nivel = nivel_por_umbral(seg, u["bloqueo_aviso_seg"], u["bloqueo_critico_seg"])
        hs.append(Hallazgo("bloqueos", _destino(nombres, con_id), nivel,
                           f"{usuario} espera {seg} s a sid {bsid} ({busuario}) por {evento}", seg, f"sid {sid}"))
    return hs or _ok("bloqueos", "sin sesiones bloqueadas")


# 13. Objetos inválidos ------------------------------------------------------------------------------
def invalidos(db, cfg) -> list[Hallazgo]:
    nombres = _contenedores(db)
    filas = db.filas("""select con_id, owner, count(*) from cdb_objects
                         where status = 'INVALID' and oracle_maintained = 'N'
                         group by con_id, owner""")
    minimo = cfg["umbrales"]["invalidos_aviso"]
    hs = [Hallazgo("invalidos", _destino(nombres, con_id), "AVISO", f"{n} objeto(s) inválido(s)", n, dueno)
          for con_id, dueno, n in filas if n >= minimo]
    return hs or _ok("invalidos", "sin objetos inválidos de usuario")


# 14. Límites de procesos y sesiones -----------------------------------------------------------------
def limites(db, cfg) -> list[Hallazgo]:
    u, hs = cfg["umbrales"], []
    for nombre, actual, limite in db.filas(
            "select resource_name, current_utilization, limit_value from v$resource_limit "
            "where resource_name in ('processes', 'sessions')"):
        limite = str(limite).strip()
        if not limite.isdigit() or int(limite) == 0:
            continue
        pct = actual / int(limite) * 100
        hs.append(Hallazgo("limites", "CDB", nivel_por_umbral(pct, u["procesos_aviso"], u["procesos_critico"]),
                           f"{actual} de {limite} ({cap.numero(pct, 0)} %)", round(pct, 1), nombre))
    return hs or [Hallazgo("limites", "CDB", "NO_APLICA", "límites ilimitados o no disponibles")]


# 15. RAC y Data Guard -------------------------------------------------------------------------------
def rac(db, cfg) -> list[Hallazgo]:
    try:
        n = db.filas("select count(*) from gv$instance")[0][0]
    except Exception:
        n = 1
    if n > 1:
        return [Hallazgo("rac", "-", "OK", f"RAC con {n} instancias")]
    return [Hallazgo("rac", "-", "NO_APLICA", "instancia única (sin RAC)")]


def data_guard(db, cfg) -> list[Hallazgo]:
    try:
        miembros = [f[0] for f in db.filas("select db_unique_name from v$dataguard_config")]
        rol, modo = db.filas("select database_role, protection_mode from v$database")[0]
    except Exception:
        return [Hallazgo("data_guard", "-", "NO_APLICA", "Data Guard no disponible")]
    if not miembros and rol == "PRIMARY":
        return [Hallazgo("data_guard", "-", "NO_APLICA", "sin configuración de Data Guard")]
    return [Hallazgo("data_guard", "-", "OK", f"rol {rol}, modo {modo}, miembros: {', '.join(miembros)}")]
