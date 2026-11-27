"""Chequeo diario de DBA. Uso: uv run python -m dba.chequeo [--sin-correo] [--fecha AAAA-MM-DD] [--set seccion.clave=valor]

Exit code: 0 todo OK, 1 hay AVISO, 2 hay CRITICO.
"""
import argparse
import sys
import time
from datetime import date
from pathlib import Path

from dba import chequeos, config, conexion, salidas, tendencia
from dba.modelos import Hallazgo, codigo_salida, peor_nivel

CHEQUEOS_SQL = [
    chequeos.asm, chequeos.passwords, chequeos.cuentas, chequeos.jobs,
    chequeos.logins_fallidos, chequeos.servicios_definidos, chequeos.backups, chequeos.fra,
    chequeos.alert_log, chequeos.bloqueos, chequeos.invalidos, chequeos.limites, chequeos.rac,
    chequeos.data_guard,
]


def _seguro(nombre: str, fn, *args) -> list[Hallazgo]:
    try:
        return fn(*args)
    except Exception as e:
        return [Hallazgo(nombre, "-", "AVISO", f"no se pudo ejecutar el chequeo: {str(e).splitlines()[0][:200]}")]


def ejecutar_todo(cfg, db, conectar, ejecutar_so, raiz_salidas: Path, fecha: date) -> list[Hallazgo]:
    """db puede ser None si no hubo conexión al CDB (se omiten los chequeos SQL)."""
    hs = _seguro("particiones", chequeos.particiones, cfg, ejecutar_so)
    hs += _seguro("servicios", chequeos.conexion_servicios, cfg, conectar)
    if db is None:
        hs.append(Hallazgo("chequeos_sql", "CDB", "CRITICO", "chequeos SQL omitidos: sin conexión al CDB"))
    else:
        hs += _seguro("tablespaces", chequeos.tablespaces, db, cfg, ejecutar_so)
        for fn in CHEQUEOS_SQL:
            hs += _seguro(fn.__name__, fn, db, cfg)
    historico = tendencia.leer_historico(raiz_salidas, fecha, cfg["umbrales"]["tendencia_dias"])
    hs += _seguro("tendencia", tendencia.tendencia, cfg, fecha, hs, historico)
    return hs


def parsear_args(argv=None):
    p = argparse.ArgumentParser(prog="dba.chequeo", description="Chequeo diario de DBA (lab)")
    p.add_argument("--sin-correo", action="store_true", help="no enviar el correo SMTP")
    p.add_argument("--fecha", type=date.fromisoformat, default=None, help="AAAA-MM-DD (carpeta de salida; por defecto hoy)")
    p.add_argument("--set", action="append", default=[], help="override seccion.clave=valor (repetible)")
    p.add_argument("--salidas", type=Path, default=config.RAIZ / "salidas", help="carpeta raíz de salidas")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parsear_args(argv)
    t0 = time.monotonic()
    fecha = args.fecha or date.today()
    overrides: dict = {}
    for s in args.set:
        config._mezclar(overrides, config.parsear_set(s))
    cfg = config.cargar(overrides=overrides)
    pwd = config.cargar_env().get("ORACLE_PWD")
    if not pwd:
        print("Falta ORACLE_PWD en .env", file=sys.stderr)
        return 2

    def conectar(servicio):
        conexion.abrir(cfg, pwd, servicio).cerrar()

    try:
        db = conexion.abrir(cfg, pwd, cfg["destino"]["cdb"])
    except Exception:
        db = None
    try:
        hs = ejecutar_todo(cfg, db, conectar, chequeos.ejecutar_comando, args.salidas, fecha)
    finally:
        if db:
            db.cerrar()

    destino = args.salidas / fecha.isoformat()
    destino.mkdir(parents=True, exist_ok=True)
    salidas.escribir_csv(destino / "metricas.csv", fecha, hs)
    meta = {"duracion_seg": time.monotonic() - t0}
    historico = tendencia.leer_historico(args.salidas, fecha, cfg["umbrales"]["tendencia_dias"])
    anterior = tendencia.leer_anterior(args.salidas, fecha)
    html = salidas.generar_html(hs, fecha, cfg, meta, historico, anterior)
    correo_html = salidas.generar_correo_html(hs, fecha, cfg, meta, anterior, historico)
    (destino / "dashboard.html").write_text(html)
    (destino / "correo.html").write_text(correo_html)

    for h in sorted(hs, key=lambda h: ("CRITICO", "AVISO", "OK", "NO_APLICA").index(h.nivel)):
        if h.nivel != "OK":
            print(f"{h.nivel:<9} {h.chequeo:<16} {h.destino:<9} {h.objeto:<28} {h.detalle}")
    print(f"-- {len(hs)} hallazgos, estado {peor_nivel(hs)}; salidas en {destino}")

    if not args.sin_correo:
        try:
            salidas.enviar_correo(salidas.construir_correo(correo_html, hs, fecha, cfg, adjunto=("dashboard.html", html)), cfg)
            print(f"-- correo enviado a {cfg['correo']['host']}:{cfg['correo']['puerto']}")
        except OSError as e:
            print(f"-- correo NO enviado: {e}", file=sys.stderr)
    return codigo_salida(hs)


if __name__ == "__main__":
    sys.exit(main())
