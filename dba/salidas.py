"""Salidas del chequeo: metricas.csv, dashboard.html (jinja2, SVG inline, sin JS ni red), correo.html y correo SMTP.

dashboard.html es el informe completo (archivo local autocontenido, vistas con :target + :has(), sin JS); la primera vista es
Insights (qué requiere acción hoy). correo.html es el resumen de Insights: tablas y CSS inline, sin JS ni SVG ni <style>.
El SMTP envía correo.html como cuerpo y dashboard.html como adjunto.
"""
import csv
import posixpath
import smtplib
from datetime import date
from email.message import EmailMessage
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from dba import capacidad, config, grafico, insights, tendencia
from dba.modelos import NIVELES, Hallazgo, peor_nivel

VERSION = "dba-chequeo 3.0 (insights y capacidad real)"
_ORDEN = {"CRITICO": 0, "AVISO": 1, "OK": 2, "NO_APLICA": 3}
CABECERA = ["fecha", "chequeo", "destino", "objeto", "nivel", "valor", "detalle"]
NIVEL_TXT = {"CRITICO": "CRÍTICO", "AVISO": "AVISO", "OK": "OK", "NO_APLICA": "NO APLICA"}
NIVEL_CLASE = {"CRITICO": "crit", "AVISO": "aviso", "OK": "ok", "NO_APLICA": "na"}

VISTAS = [("insights", "Insights"), ("espacio", "Espacio"), ("seguridad", "Seguridad"), ("disponibilidad", "Disponibilidad"),
          ("rendimiento", "Rendimiento"), ("detalle", "Detalle")]
AREAS = [
    ("espacio", "Espacio", ("particiones", "asm", "tablespaces", "datafile_tope", "maxsize", "filesystems", "next_mayor", "tendencia")),
    ("seguridad", "Seguridad", ("passwords", "cuentas", "logins_fallidos")),
    ("disponibilidad", "Disponibilidad y backups",
     ("servicios", "servicios_definidos", "chequeos_sql", "rac", "data_guard", "backups", "fra")),
    ("rendimiento", "Rendimiento", ("bloqueos", "limites", "invalidos", "alert_log", "jobs")),
]
_AREA_DE = {c: (k, n) for k, n, cs in AREAS for c in cs}
IMPACTO = {
    "tablespaces": "Al llenarse, los INSERT y UPDATE de esa PDB fallan (ORA-01653 o ORA-01652).",
    "datafile_tope": "Ese datafile ya no puede crecer aunque haya disco libre: hay que añadir otro datafile.",
    "next_mayor": "Ese datafile no puede extenderse aunque quede espacio: las escrituras fallan con ORA-01653 o ORA-01652.",
    "filesystems": "Si varios tablespaces crecen a la vez se pelean el mismo espacio y el filesystem o diskgroup se llena.",
    "maxsize": "El MAXSIZE declarado no se alcanzará nunca: el disco se llena antes y el autoextend falla.",
    "particiones": "Un filesystem lleno detiene el autoextend, el archivado y los logs.",
    "asm": "Un diskgroup ASM sin espacio impide crecer a todos los datafiles que viven en él.",
    "tendencia": "A este ritmo el tablespace se llena pronto y las escrituras empezarán a fallar.",
    "passwords": "Al vencer, la cuenta deja de conectar (aplicaciones incluidas).",
    "cuentas": "Una cuenta bloqueada o expirada impide el acceso del usuario o de la aplicación.",
    "jobs": "Un job que falla deja sin hacer su tarea (carga, limpieza, estadísticas).",
    "logins_fallidos": "Puede ser una aplicación mal configurada o un intento de acceso no autorizado.",
    "servicios": "Los clientes que usan ese servicio no pueden conectar.",
    "servicios_definidos": "Un servicio definido pero inactivo no acepta conexiones.",
    "chequeos_sql": "Sin conexión al CDB no se puede evaluar nada de la base: un OK no significa que esté sana.",
    "alert_log": "Los errores internos (ORA-00600, ORA-07445) suelen requerir un caso de soporte.",
    "bloqueos": "Las sesiones que esperan no avanzan: la aplicación se queda colgada.",
    "invalidos": "Los objetos inválidos fallan al usarse hasta que se recompilan.",
    "limites": "Al llegar al límite de procesos o sesiones, las conexiones nuevas se rechazan.",
    "backups": "Sin un backup reciente no hay recuperación posible ante una pérdida.",
    "fra": "Una FRA llena detiene el archivado y los backups.",
}
MAX_MEDIDORES = 8
MAX_FILAS_CORREO = 25
MAX_ACCIONES = 8


def escribir_csv(ruta: Path, fecha: date, hallazgos: list[Hallazgo]) -> None:
    with open(ruta, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(CABECERA)
        for h in hallazgos:
            w.writerow([fecha.isoformat(), h.chequeo, h.destino, h.objeto, h.nivel,
                        "" if h.valor is None else h.valor, h.detalle])


# --- presentación de un hallazgo -----------------------------------------------------------------------------
def _donde(h: Hallazgo) -> str:
    destino = "" if h.destino in ("-", "") else h.destino
    return f"{destino} / {h.objeto}" if destino and h.objeto else destino or h.objeto or "-"


def _valor(h: Hallazgo) -> str:
    if h.chequeo == "filesystems":
        return capacidad.bytes_legibles(h.datos.get("libre", 0)) + " libres"
    if h.chequeo == "next_mayor":
        return capacidad.bytes_legibles(h.datos.get("next", 0)) + " de NEXT"
    if h.valor is None:
        return "-"
    v = h.valor
    pct = capacidad.pct_legible
    return {"tablespaces": pct(v), "datafile_tope": pct(v), "particiones": pct(v), "asm": pct(v), "fra": pct(v),
            "limites": pct(v), "passwords": f"{capacidad.numero(v)} días", "tendencia": f"{v:.0f} días",
            "logins_fallidos": f"{int(v)} intentos", "bloqueos": f"{int(v)} s", "alert_log": f"{int(v)} vez" if int(v) == 1 else f"{int(v)} veces",
            "invalidos": f"{int(v)} objetos", "backups": f"{capacidad.numero(v)} h"}.get(h.chequeo, capacidad.numero(v, 1 if v != int(v) else 0))


def _umbral(h: Hallazgo, u: dict, ch: dict) -> str:
    c = h.chequeo
    pares = {"tablespaces": ("tablespace", "%", "≥"), "datafile_tope": ("tablespace", "%", "≥"), "particiones": ("particion", "%", "≥"), "asm": ("asm", "%", "≥"),
             "fra": ("fra", "%", "≥"), "limites": ("procesos", "%", "≥"), "logins_fallidos": ("logins_fallidos", "", "≥"),
             "bloqueos": ("bloqueo", "s", "≥")}
    if c in pares:
        base, un, op = pares[c]
        ka, kc = {"bloqueo": ("bloqueo_aviso_seg", "bloqueo_critico_seg")}.get(base, (f"{base}_aviso", f"{base}_critico"))
        g = lambda x: capacidad.numero(x, 1 if x != int(x) else 0)
        return f"aviso {op} {g(u[ka])} {un}, crítico {op} {g(u[kc])} {un}".replace("  ", " ").replace(" ,", ",").strip()
    if c == "filesystems":
        return f"aviso: comprometido > libre; crítico: además uso ≥ {u['particion_aviso']:g} %"
    if c == "next_mayor":
        return "aviso: NEXT del datafile > libre del filesystem o diskgroup"
    if c == "passwords":
        return f"aviso ≤ {u['password_dias_aviso']} d, crítico ≤ {u['password_dias_critico']} d"
    if c == "tendencia":
        return f"aviso ≤ {u['tendencia_aviso_dias']} d, crítico ≤ {u['tendencia_critico_dias']} d"
    if c == "backups":
        return f"máximo {u['backup_horas']} h sin backup"
    if c == "invalidos":
        return f"aviso ≥ {u['invalidos_aviso']} objeto"
    if c == "alert_log":
        return "crítico: ORA- de la lista de críticos; el resto, aviso"
    if c in ("servicios", "chequeos_sql"):
        return "debe conectar"
    return "-"


def _accion(h: Hallazgo) -> tuple[str, str]:
    """(texto corto, SQL o comando de consulta/ejemplo). Solo lecturas o ejemplos explícitos; nada se ejecuta."""
    o, d = h.objeto, h.destino
    contenedor = f"ALTER SESSION SET CONTAINER = {d};\n" if d not in ("CDB$ROOT", "-", "", "CDB") else ""
    if h.autoextend:
        # Con autoextend el tablespace crece hasta MAXSIZE: lo adecuado es subir ese tope, no añadir otro datafile.
        ts_sql = (f"{contenedor}ALTER DATABASE DATAFILE '{h.archivo or '<archivo>'}' AUTOEXTEND ON NEXT 10M MAXSIZE <nuevo, p. ej. 2G>;"
                  "  -- ejemplo: ajustar tamaños")
    else:
        ts_sql = (f"{contenedor}ALTER TABLESPACE {o} ADD DATAFILE SIZE 100M AUTOEXTEND ON NEXT 10M MAXSIZE 2G;"
                  "  -- ejemplo: ajustar tamaños")
    c = h.chequeo
    causa = h.datos.get("causa")
    if c == "tablespaces" and causa == "disco":
        if h.archivo.startswith("+"):
            return ("Liberar espacio o añadir discos al diskgroup ASM: el MAXSIZE no es el límite, lo es el diskgroup.",
                    "SELECT name, total_mb, free_mb, usable_file_mb FROM v$asm_diskgroup;")
        return ("Liberar espacio o ampliar el filesystem donde viven los datafiles: el MAXSIZE no es el límite, lo es el disco.",
                f"df -P {posixpath.dirname(h.archivo) or '<directorio de los datafiles>'}")
    if c == "tablespaces" and causa == "tope_fisico":
        return ("El datafile está cerca de su tope físico: añadir otro datafile (o usar bigfile) antes de que deje de crecer.",
                f"{contenedor}ALTER TABLESPACE {o} ADD DATAFILE SIZE 1G AUTOEXTEND ON NEXT 100M MAXSIZE UNLIMITED;"
                "  -- ejemplo: ajustar tamaños")
    if c == "datafile_tope":
        return ("Este datafile no puede crecer más: añadir otro datafile al tablespace (o migrar a bigfile).",
                f"{contenedor}ALTER TABLESPACE {o} ADD DATAFILE SIZE 1G AUTOEXTEND ON NEXT 100M MAXSIZE UNLIMITED;"
                "  -- ejemplo: ajustar tamaños")
    if c == "maxsize":
        return ("Bajar el MAXSIZE a un valor alcanzable o ampliar el disco; hoy la capacidad real la fija el espacio libre.",
                f"SELECT file_name, bytes, maxbytes FROM dba_data_files WHERE tablespace_name = '{o}';")
    if c == "next_mayor":
        return ("El NEXT es mayor que el libre: bajar el NEXT del datafile (o liberar espacio) para que pueda extenderse.",
                f"ALTER DATABASE DATAFILE '{h.archivo or '<archivo>'}' AUTOEXTEND ON NEXT <menor que el libre, p. ej. 10M>;"
                "  -- ejemplo: ajustar tamaños")
    if c == "filesystems" and h.nivel != "OK":
        return ("Sobrecomprometido: ampliar el filesystem o diskgroup, mover datafiles a otro volumen, o fijar un MAXSIZE realista "
                "a los datafiles con autoextend.",
                "SELECT con_id, file_name, bytes, maxbytes, increment_by FROM cdb_data_files WHERE autoextensible = 'YES' ORDER BY con_id, file_name;")
    if c == "filesystems":
        return "Vigilar el espacio libre: varios datafiles lo comparten y el autoextend de todos compite por él.", f"df -P {o}"
    if c == "tablespaces":
        texto = ("Subir el MAXSIZE del datafile o liberar espacio; confirmar el crecimiento esperado." if h.autoextend
                 else "Ampliar el tablespace o liberar espacio; confirmar el crecimiento esperado.")
        return texto, ts_sql
    if c == "tendencia":
        return "Planificar la ampliación antes de la fecha estimada de llenado.", ts_sql
    if c == "particiones":
        return f"Liberar espacio o ampliar el volumen {o}; revisar logs y temporales.", f"df -h {o}"
    if c == "asm":
        return "Añadir discos al diskgroup o liberar espacio.", "SELECT name, total_mb, free_mb FROM v$asm_diskgroup;"
    if c == "fra":
        return "Ver qué ocupa la FRA y revisar la retención de backups y archivelogs.", "SELECT * FROM v$recovery_area_usage;"
    if c == "passwords":
        return "Renovar la contraseña o ajustar el perfil antes de que venza.", \
            f"SELECT username, expiry_date, profile FROM dba_users WHERE username = '{o}';"
    if c == "cuentas":
        return "Confirmar la causa antes de desbloquear.", \
            f"SELECT username, account_status, lock_date FROM dba_users WHERE username = '{o}';"
    if c == "jobs":
        job = o.split(".")[-1]
        return "Revisar el error del job y corregir su causa.", \
            f"SELECT log_date, status, additional_info FROM dba_scheduler_job_run_details WHERE job_name = '{job}' ORDER BY log_date DESC FETCH FIRST 5 ROWS ONLY;"
    if c == "logins_fallidos":
        return "Revisar el origen (IP y equipo): ¿error de configuración o intento de acceso? No desbloquear sin confirmar.", \
            f"SELECT event_timestamp, userhost, os_username FROM unified_audit_trail WHERE return_code = 1017 AND dbusername = '{o}' ORDER BY event_timestamp DESC FETCH FIRST 20 ROWS ONLY;"
    if c == "servicios":
        if h.nivel == "CRITICO":
            return "Comprobar que el listener y la instancia están arriba y que el servicio se registra.", "lsnrctl status"
        return "Arrancar el servicio si debe estar activo.", f"EXEC DBMS_SERVICE.START_SERVICE('{o}');"
    if c == "servicios_definidos":
        return "Revisar los servicios activos.", "SELECT name FROM v$active_services;"
    if c == "chequeos_sql":
        return "Sin conexión al CDB: resolver primero el listener y la instancia; los chequeos SQL se omitieron.", "lsnrctl status"
    if c == "alert_log":
        return "Revisar el contexto en el alert log y el incidente en ADRCI; con ORA-00600/07445, abrir un caso de soporte.", \
            f"SELECT originating_timestamp, message_text FROM v$diag_alert_ext WHERE message_text LIKE '%{o}%' ORDER BY originating_timestamp DESC FETCH FIRST 10 ROWS ONLY;"
    if c == "bloqueos":
        return "Identificar la sesión que bloquea y avisar a su dueño; terminar la sesión solo con su confirmación.", \
            "SELECT sid, serial#, username, blocking_session, event, seconds_in_wait FROM v$session WHERE blocking_session IS NOT NULL;"
    if c == "invalidos":
        return "Corregir las dependencias rotas y recompilar.", \
            f"SELECT object_name, object_type FROM dba_objects WHERE owner = '{o}' AND status = 'INVALID';"
    if c == "limites":
        return f"Ver qué sesiones consumen más y valorar subir el parámetro {o}.", \
            f"SELECT resource_name, current_utilization, max_utilization, limit_value FROM v$resource_limit WHERE resource_name = '{o}';"
    if c == "backups":
        return "Revisar el último trabajo de RMAN.", \
            "SELECT status, input_type, end_time FROM v$rman_backup_job_details ORDER BY end_time DESC FETCH FIRST 5 ROWS ONLY;"
    return "Revisar el detalle y repetir el chequeo.", ""


def _fila(h: Hallazgo, u: dict, ch: dict) -> dict:
    texto, sql = _accion(h)
    return {"nivel": h.nivel, "nivel_txt": NIVEL_TXT[h.nivel], "clase": NIVEL_CLASE[h.nivel], "chequeo": h.chequeo,
            "donde": _donde(h), "detalle": h.detalle, "valor": _valor(h), "umbral": _umbral(h, u, ch),
            "accion": texto, "accion_sql": sql, "objeto": h.objeto, "destino": h.destino}


def _formatear_umbrales(u: dict, ch: dict) -> list[tuple[str, str]]:
    return [(k, str(v)) for k, v in u.items()] + [("backup_requerido", str(ch.get("backup_requerido", False)).lower())]


def _destinos(cfg: dict) -> list[str]:
    d, so = cfg["destino"], cfg["so"]
    origen = f"contenedor ({' '.join(so['exec_prefijo'])})" if so["transporte"] == "exec" else f"ssh {so['ssh_host']}"
    return [f"{d['host']}:{d['puerto']} · CDB {d['cdb']} · PDB {', '.join(d['pdbs'])}", f"Sistema operativo vía {origen}"]


def _tendencia(cfg, fecha, hallazgos, historico):
    u = cfg["umbrales"]
    series = tendencia.series(fecha, hallazgos, historico or {})
    if not series:
        return None
    filas = []
    for i, s in enumerate(series, 1):
        nivel = "CRITICO" if s["dias"] <= u["tendencia_critico_dias"] else "AVISO" if s["dias"] <= u["tendencia_aviso_dias"] else "OK"
        filas.append({"serie": f"s{i}", "nombre": f"{s['destino']} / {s['objeto']}", "hoy": capacidad.pct_legible(round(s['puntos'][-1][1], 1)),
                      "ritmo": f"{capacidad.numero(s['ritmo'], 2)} % por día", "dias": f"{s['dias']:.0f}",
                      "llena": grafico.fecha_llenado(fecha, s["dias"]).isoformat(), "nivel": nivel, "nivel_txt": NIVEL_TXT[nivel],
                      "clase": NIVEL_CLASE[nivel], "puntos": len(s["puntos"])})
    svg = Markup(grafico.svg_tendencia(series, fecha, u["tablespace_aviso"], u["tablespace_critico"]))
    return {"svg": svg, "filas": filas, "horizonte": grafico.horizonte(series)}


def _riesgo_peso(h: Hallazgo) -> float:
    """Orden dentro de un mismo nivel: lo más cerca de llenarse (o más repetido) primero."""
    if h.chequeo in ("tablespaces", "datafile_tope", "particiones", "asm", "fra", "limites", "filesystems") and h.valor is not None:
        return h.valor
    if h.chequeo in ("logins_fallidos", "bloqueos", "alert_log", "invalidos") and h.valor is not None:
        return min(h.valor, 100)
    return 0.0


def _insights(hallazgos, fecha, historico, anterior, cfg, filas_por_id) -> dict:
    problemas = sorted((h for h in hallazgos if h.nivel in ("CRITICO", "AVISO")),
                       key=lambda h: (_ORDEN[h.nivel], -_riesgo_peso(h), h.chequeo, h.objeto))
    riesgos = []
    for n, h in enumerate(problemas[:3], 1):
        f = filas_por_id[id(h)]
        riesgos.append({"n": n, "nivel": h.nivel, "nivel_txt": f["nivel_txt"], "clase": f["clase"], "chequeo": h.chequeo,
                        "donde": f["donde"], "detalle": h.detalle, "porque": IMPACTO.get(h.chequeo, "Requiere revisión."),
                        "valor": f["valor"]})
    acciones, vistas = [], set()
    for h in problemas:
        f = filas_por_id[id(h)]
        clave = (h.chequeo, f["accion"], f["donde"])
        if clave in vistas:
            continue
        vistas.add(clave)
        acciones.append({"n": len(acciones) + 1, "nivel": h.nivel, "nivel_txt": f["nivel_txt"], "clase": f["clase"],
                         "texto": f["accion"], "sql": f["accion_sql"], "donde": f["donde"], "chequeo": h.chequeo})
    resto = max(0, len(acciones) - MAX_ACCIONES)
    ts = sorted((h for h in hallazgos if h.chequeo == "tablespaces" and h.valor is not None),
                key=lambda h: (-h.valor, h.destino, h.objeto))[:3]
    sparks = []
    for h in ts:
        puntos = [*(historico or {}).get((h.destino, h.objeto), []), (fecha, h.valor)]
        nombre = f"{h.destino} / {h.objeto}"
        sparks.append({"nombre": nombre, "hoy": capacidad.pct_legible(round(h.valor, 1)), "puntos": len(puntos),
                       "svg": Markup(grafico.svg_spark(puntos, nombre))})
    d = insights.diff_desde_ayer(hallazgos, anterior[1]) if anterior else None
    if d is not None:
        d["fecha_anterior"] = anterior[0].isoformat()
    return {"riesgos": riesgos, "acciones": acciones[:MAX_ACCIONES], "acciones_resto": resto,
            "pronostico": insights.pronostico(fecha, hallazgos, historico), "sparklines": sparks, "diff": d}


def _medidor(h: Hallazgo, f: dict) -> dict:
    datos = h.datos
    detalle = ""
    if datos:
        detalle = (f"{capacidad.bytes_legibles(datos['usado'])} usados de {capacidad.bytes_legibles(datos['capacidad'])} "
                   f"de capacidad real · {datos['limite']}")
    return {"nombre": h.objeto, "pdb": h.destino, "pct": min(100.0, h.valor), "txt": capacidad.pct_legible(round(h.valor, 1)),
            "nivel_txt": f["nivel_txt"], "clase": f["clase"], "detalle": detalle or h.detalle,
            "causa": datos.get("causa", ""), "temporal": datos.get("temporal", False)}


def construir_contexto(hallazgos: list[Hallazgo], fecha: date, cfg: dict | None = None, meta: dict | None = None,
                       historico: dict | None = None, anterior=None) -> dict:
    """anterior = (fecha, filas del metricas.csv del día anterior) o None (ver tendencia.leer_anterior)."""
    cfg = cfg or config.cargar()
    u, ch, meta = cfg["umbrales"], cfg["chequeos"], meta or {}
    peor = peor_nivel(hallazgos)
    cuentas = {n: sum(1 for h in hallazgos if h.nivel == n) for n in NIVELES}
    ordenados = sorted(hallazgos, key=lambda h: _ORDEN[h.nivel])
    pares = [(h, _fila(h, u, ch)) for h in ordenados]
    filas = [f for _, f in pares]
    filas_por_id = {id(h): f for h, f in pares}
    atencion = [f for f in filas if f["nivel"] in ("CRITICO", "AVISO")]
    areas = []
    for clave, nombre, _ in [*AREAS, ("otros", "Otros", ())]:
        fs = [f for f in filas if f["nivel"] != "NO_APLICA" and _AREA_DE.get(f["chequeo"], ("otros", ""))[0] == clave]
        if fs:
            areas.append({"clave": clave, "nombre": nombre, "filas": fs, "criticos": sum(f["nivel"] == "CRITICO" for f in fs),
                          "avisos": sum(f["nivel"] == "AVISO" for f in fs), "acotada": len(fs) > 20})
    ts = sorted((h for h in hallazgos if h.chequeo == "tablespaces" and h.valor is not None), key=lambda h: -h.valor)
    medidores = [_medidor(h, filas_por_id[id(h)]) for h in ts]
    sistemas = [{"nombre": h.objeto, "tipo": "diskgroup ASM" if h.datos.get("tipo") == "asm" else "filesystem",
                 "libre": capacidad.bytes_legibles(h.datos.get("libre", 0)),
                 "total": capacidad.bytes_legibles(h.datos["total"]) if h.datos.get("total") else "-",
                 "datafiles": h.datos.get("datafiles", 0), "tablespaces": h.datos.get("tablespaces", 0)}
                for h in hallazgos if h.chequeo == "filesystems"]
    sin_datos = None
    if any(h.chequeo == "chequeos_sql" and h.nivel == "CRITICO" for h in hallazgos):
        cdb = cfg["destino"]["cdb"]
        motivo = next((h.detalle for h in hallazgos if h.chequeo == "servicios" and h.nivel == "CRITICO" and h.destino == cdb),
                      next((h.detalle for h in hallazgos if h.chequeo == "chequeos_sql"), ""))
        sin_datos = {"motivo": motivo}
    if cuentas["CRITICO"] or cuentas["AVISO"]:
        partes = [f"{cuentas['CRITICO']} crítico(s)" if cuentas["CRITICO"] else "", f"{cuentas['AVISO']} aviso(s)" if cuentas["AVISO"] else ""]
        resumen = " y ".join(p for p in partes if p) + " requieren atención"
    else:
        resumen = "Sin hallazgos: todo en orden"
    dur = meta.get("duracion_seg")
    return {
        "fecha": fecha.isoformat(), "peor": peor, "peor_txt": NIVEL_TXT[peor], "peor_clase": NIVEL_CLASE[peor],
        "resumen": resumen, "total": len(hallazgos), "cuentas": cuentas, "niveles": ("CRITICO", "AVISO", "OK", "NO_APLICA"),
        "nivel_txt": NIVEL_TXT, "nivel_clase": NIVEL_CLASE, "atencion": atencion, "areas": areas, "todas": filas,
        "vistas": VISTAS, "insights": _insights(hallazgos, fecha, historico, anterior, cfg, filas_por_id),
        "no_aplica": [f for f in filas if f["nivel"] == "NO_APLICA"], "medidores": medidores,
        "medidores_visibles": medidores[:MAX_MEDIDORES], "medidores_resto": medidores[MAX_MEDIDORES:], "sistemas": sistemas,
        "aviso_pct": u["tablespace_aviso"], "critico_pct": u["tablespace_critico"],
        "tendencia": _tendencia(cfg, fecha, hallazgos, historico), "sin_datos": sin_datos,
        "simulado": meta.get("simulado"),
        "version": VERSION, "duracion": "no medida" if dur is None else f"{capacidad.numero(dur)} s",
        "destinos": _destinos(cfg), "umbrales": _formatear_umbrales(u, ch),
        "ocultar_hostnames": cfg.get("sanitizacion", {}).get("ocultar_hostnames", True),
        "max_correo": MAX_FILAS_CORREO,
    }


def _env() -> Environment:
    return Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=select_autoescape(["j2", "html"]),
                       trim_blocks=True, lstrip_blocks=True)


def generar_html(hallazgos: list[Hallazgo], fecha: date, cfg: dict | None = None, meta: dict | None = None,
                 historico: dict | None = None, anterior=None) -> str:
    """dashboard.html completo (vistas: Insights primero)."""
    return _env().get_template("dashboard.html.j2").render(**construir_contexto(hallazgos, fecha, cfg, meta, historico, anterior))


def generar_correo_html(hallazgos: list[Hallazgo], fecha: date, cfg: dict | None = None, meta: dict | None = None,
                        anterior=None, historico: dict | None = None) -> str:
    """correo.html: resumen de Insights con tablas y CSS inline, sin JS, SVG ni <style>."""
    return _env().get_template("correo.html.j2").render(**construir_contexto(hallazgos, fecha, cfg, meta, historico, anterior))


def construir_correo(html: str, hallazgos: list[Hallazgo], fecha: date, cfg, adjunto: tuple[str, str] | None = None) -> EmailMessage:
    """`html` es el cuerpo (correo.html); `adjunto` = (nombre, contenido) para el dashboard.html completo."""
    c = cfg["correo"]
    peor = peor_nivel(hallazgos)
    malos = [h for h in hallazgos if h.nivel in ("CRITICO", "AVISO")]
    msg = EmailMessage()
    msg["Subject"] = f"[{peor}] Chequeo diario de DBA {fecha.isoformat()}"
    msg["From"], msg["To"] = c["remitente"], c["destinatario"]
    texto = f"Chequeo diario de DBA {fecha.isoformat()}: {peor}.\n" + "\n".join(
        f"- {h.nivel} {h.chequeo} {h.destino} {h.objeto}: {h.detalle}" for h in malos) + \
        "\n(Detalle completo en dashboard.html, adjunto.)\n"
    msg.set_content(texto)
    msg.add_alternative(html, subtype="html")
    if adjunto:
        nombre, contenido = adjunto
        msg.add_attachment(contenido.encode("utf-8"), maintype="text", subtype="html", filename=nombre)
    return msg


def enviar_correo(msg: EmailMessage, cfg) -> None:
    c = cfg["correo"]
    with smtplib.SMTP(c["host"], c["puerto"], timeout=10) as s:
        s.send_message(msg)
