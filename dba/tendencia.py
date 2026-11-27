"""Tendencia: días hasta llenarse por tablespace, a partir de los CSV de días anteriores."""
import csv
from datetime import date, timedelta
from pathlib import Path

from dba.modelos import Hallazgo


def dias_hasta_llenarse(puntos: list[tuple[date, float]]) -> float | None:
    """Regresión lineal (mínimos cuadrados) de % usado contra días; None si no hay crecimiento medible."""
    if len(puntos) < 2:
        return None
    puntos = sorted(puntos)
    x0 = puntos[0][0]
    xs = [(f - x0).days for f, _ in puntos]
    ys = [p for _, p in puntos]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    varx = sum((x - mx) ** 2 for x in xs)
    if varx == 0:
        return None
    pendiente = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / varx
    if pendiente <= 0:
        return None
    return (100.0 - ys[-1]) / pendiente


def leer_historico(raiz: Path, fecha: date, dias: int) -> dict:
    """{(destino, objeto): [(fecha, pct), ...]} con las carpetas AAAA-MM-DD de [fecha-dias, fecha)."""
    historico: dict = {}
    if not raiz.is_dir():
        return historico
    desde = fecha - timedelta(days=dias)
    for carpeta in sorted(raiz.iterdir()):
        try:
            f = date.fromisoformat(carpeta.name)
        except ValueError:
            continue
        ruta = carpeta / "metricas.csv"
        if not (desde <= f < fecha) or not ruta.is_file():
            continue
        with open(ruta, newline="") as fh:
            for fila in csv.DictReader(fh):
                if fila["chequeo"] == "tablespaces" and fila["valor"]:
                    historico.setdefault((fila["destino"], fila["objeto"]), []).append((f, float(fila["valor"])))
    return historico


def leer_anterior(raiz: Path, fecha: date):
    """(fecha, filas) del metricas.csv más reciente anterior a `fecha`, o None. filas = dicts del csv (chequeo, destino, objeto, nivel...)."""
    if not raiz.is_dir():
        return None
    previas = []
    for carpeta in raiz.iterdir():
        try:
            f = date.fromisoformat(carpeta.name)
        except ValueError:
            continue
        if f < fecha and (carpeta / "metricas.csv").is_file():
            previas.append((f, carpeta))
    if not previas:
        return None
    f, carpeta = max(previas)
    with open(carpeta / "metricas.csv", newline="") as fh:
        return f, list(csv.DictReader(fh))


def tendencia(cfg, fecha: date, hallazgos_hoy: list[Hallazgo], historico: dict) -> list[Hallazgo]:
    u, hs = cfg["umbrales"], []
    for h in hallazgos_hoy:
        if h.chequeo != "tablespaces" or h.valor is None:
            continue
        puntos = [*historico.get((h.destino, h.objeto), []), (fecha, h.valor)]
        if len(puntos) < 2:
            continue
        dias = dias_hasta_llenarse(puntos)
        if dias is None:
            hs.append(Hallazgo("tendencia", h.destino, "OK", f"sin crecimiento en {len(puntos)} puntos", None, h.objeto))
            continue
        nivel = "CRITICO" if dias <= u["tendencia_critico_dias"] else "AVISO" if dias <= u["tendencia_aviso_dias"] else "OK"
        hs.append(Hallazgo("tendencia", h.destino, nivel,
                           f"se llena en ~{dias:.0f} días (ritmo medido con {len(puntos)} puntos)", round(dias, 1), h.objeto,
                           archivo=h.archivo, autoextend=h.autoextend))
    return hs or [Hallazgo("tendencia", "-", "NO_APLICA", "sin histórico suficiente (hacen falta 2 días con datos)")]


def series(fecha: date, hallazgos_hoy: list[Hallazgo], historico: dict, maximo: int = 5) -> list[dict]:
    """Series para el gráfico de tendencia: tablespaces con crecimiento medible, ordenadas por días hasta llenarse.

    Cada serie: destino, objeto, puntos [(fecha, %)] (histórico + hoy), dias (hasta el 100 %) y ritmo (% por día).
    """
    salida = []
    for h in hallazgos_hoy:
        if h.chequeo != "tablespaces" or h.valor is None:
            continue
        puntos = sorted([*historico.get((h.destino, h.objeto), []), (fecha, h.valor)])
        dias = dias_hasta_llenarse(puntos)
        if len(puntos) < 2 or dias is None:
            continue
        ritmo = (100.0 - puntos[-1][1]) / dias if dias else 0.0
        salida.append({"destino": h.destino, "objeto": h.objeto, "puntos": puntos, "dias": dias, "ritmo": ritmo})
    return sorted(salida, key=lambda s: s["dias"])[:maximo]
