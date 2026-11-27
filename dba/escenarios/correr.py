"""Corre los escenarios: inyecta, ejecuta el chequeo, comprueba el hallazgo, revierte y comprueba que todo vuelve a la línea base.

Uso: uv run python -m dba.escenarios.correr [--lista] [ID ...]    (sin ID: los 13)
Salida: tabla escenario | esperado | obtenido | revertido. Exit 0 si todo ✅, 1 si algo ❌.

Ventanas de 24 h (jobs, logins fallidos y alert log): como el alert log y la auditoría no se pueden limpiar,
el chequeo con el problema inyectado mira solo los últimos N segundos desde el inicio del escenario y el
chequeo posterior a la reversión mira solo desde que terminó la reversión (la línea base usa ventana 0).
"""
import argparse
import math
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

from dba import chequeos, config, conexion
from dba.chequeo import ejecutar_todo
from dba.escenarios.definiciones import ESCENARIOS, Ctx
from dba.escenarios.modelo import Escenario, conjunto_no_ok, verificar


def correr_chequeo(ctx: Ctx, overrides: dict, ventana_seg: int):
    ov = config._mezclar({"umbrales": {"ventana_segundos": ventana_seg}}, overrides)
    cfg = config.cargar(overrides=ov)

    def conectar(servicio):
        conexion.abrir(cfg, ctx.pwd, servicio).cerrar()

    try:
        db = conexion.abrir(cfg, ctx.pwd, cfg["destino"]["cdb"])
    except Exception:
        db = None
    vacia = Path(tempfile.mkdtemp(prefix="dba-sin-historico-"))
    if db is not None and "db_envoltura" in ctx.recursos:       # escenarios simulados (p. ej. ASM)
        db = ctx.recursos["db_envoltura"](db)
    try:
        return ejecutar_todo(cfg, db, conectar, ctx.recursos.get("so", chequeos.ejecutar_comando), ctx.raiz_salidas or vacia,
                             ctx.fecha or date.today())
    finally:
        if db:
            getattr(db, "db", db).cerrar()
        vacia.rmdir()


def correr_escenario(ctx: Ctx, esc: Escenario) -> dict:
    res = {"id": esc.id, "titulo": esc.titulo, "fases": [], "revertido": None, "error": None}
    base = conjunto_no_ok(correr_chequeo(ctx, {}, 0))
    t0 = time.time()
    try:
        for fase in esc.fases:
            fase.accion(ctx)
            if fase.pausa:
                time.sleep(fase.pausa)
            hs = correr_chequeo(ctx, esc.cfg, math.ceil(time.time() - t0) + 1)
            for e in fase.esperado:
                ok, obtenido = verificar(hs, e)
                res["fases"].append((f"{e.chequeo}/{e.destino}/{e.objeto or '*'} -> {e.nivel}", obtenido, ok))
            if fase.comprobar:
                res["fases"].extend(fase.comprobar(ctx, hs))
    except Exception as ex:
        res["error"] = f"{type(ex).__name__}: {str(ex)[:200]}"
    finally:
        try:
            esc.revertir(ctx)
            t1 = time.time()
            time.sleep(1)
            despues = conjunto_no_ok(correr_chequeo(ctx, {}, int(time.time() - t1)))
            res["revertido"] = (despues == base, "línea base" if despues == base else f"distinto: +{sorted(despues - base)} -{sorted(base - despues)}")
        except Exception as ex:
            res["revertido"] = (False, f"{type(ex).__name__}: {str(ex)[:200]}")
    return res


def imprimir(resultados: list[dict]) -> bool:
    todo_ok = True
    print("| # | Escenario | Esperado | Obtenido | Resultado | Revertido a línea base |")
    print("|---|---|---|---|---|---|")
    for r in resultados:
        rev_ok, rev_txt = r["revertido"] or (False, "sin revertir")
        filas = r["fases"] or [("(sin comprobar)", r["error"] or "", False)]
        for i, (esperado, obtenido, ok) in enumerate(filas):
            marca = "✅" if ok else "❌"
            ultimo = i == len(filas) - 1
            rev = (("✅" if rev_ok else "❌") + " " + rev_txt) if ultimo else ""
            print(f"| {r['id'] if i == 0 else ''} | {r['titulo'] if i == 0 else ''} | {esperado} | {obtenido.replace('|', '/').replace(chr(10), ' ')[:90]} | {marca} | {rev} |")
            todo_ok &= ok
        if r["error"]:
            print(f"|  |  | ERROR | {r['error'].replace(chr(10), ' ')} | ❌ |  |")
            todo_ok = False
        todo_ok &= rev_ok
    return todo_ok


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="dba.escenarios.correr")
    p.add_argument("ids", nargs="*", type=int)
    p.add_argument("--lista", action="store_true")
    a = p.parse_args(argv)
    if a.lista:
        for e in ESCENARIOS:
            print(f"{e.id:>2}  {e.titulo}")
        return 0
    pwd = config.cargar_env().get("ORACLE_PWD")
    if not pwd:
        print("Falta ORACLE_PWD en .env", file=sys.stderr)
        return 2
    ctx = Ctx(config.cargar(), pwd)
    elegidos = [e for e in ESCENARIOS if not a.ids or e.id in a.ids]
    inicial = conjunto_no_ok(correr_chequeo(ctx, {}, 0))
    resultados = [correr_escenario(ctx, e) for e in elegidos]
    ok = imprimir(resultados)
    final = conjunto_no_ok(correr_chequeo(ctx, {}, 0))
    print(f"\nLínea base inicial == final: {'✅' if inicial == final else '❌'}  ({len(inicial)} hallazgos AVISO/CRITICO sembrados)")
    return 0 if ok and inicial == final else 1


if __name__ == "__main__":
    sys.exit(main())
