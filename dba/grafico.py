"""Gráfico de tendencia en SVG inline (sin JS ni red): % usado por tablespace y su proyección hasta el 100 %.

Colores por CSS (clases s1..s5 y variables --ink2, --grid, --surface de la página), así sigue el tema claro u oscuro.
Cada punto lleva <title> (tooltip nativo); la tabla de datos va fuera, en el HTML.
"""
import math
from datetime import date, timedelta
from html import escape

ANCHO, ALTO = 760, 330
IZQ, DER, ARR, ABA = 46, 150, 14, 34
MAX_HORIZONTE = 30


def _c(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


def _fmt(d: date) -> str:
    return d.strftime("%d/%m")


def horizonte(series: list[dict]) -> int:
    return max(7, min(MAX_HORIZONTE, math.ceil(max(s["dias"] for s in series))))


def fecha_llenado(fecha: date, dias: float) -> date:
    return fecha + timedelta(days=math.ceil(dias))


def _dodge(ys: list[float], sep: float, lo: float, hi: float) -> list[float]:
    orden = sorted(range(len(ys)), key=lambda i: ys[i])
    out = list(ys)
    prev = lo - sep
    for i in orden:
        out[i] = max(ys[i], prev + sep)
        prev = out[i]
    # si nos pasamos del borde inferior, empujar hacia arriba
    exceso = out[orden[-1]] - hi if orden else 0
    if exceso > 0:
        nxt = hi
        for i in reversed(orden):
            out[i] = min(out[i], nxt)
            nxt = out[i] - sep
    return out


def svg_tendencia(series: list[dict], fecha: date, aviso: float, critico: float) -> str:
    """series: salida de tendencia.series (ya ordenadas, máx. 5)."""
    h_dias = horizonte(series)
    d0 = min(s["puntos"][0][0] for s in series)
    total = (fecha - d0).days + h_dias
    ymin = max(0.0, math.floor((min(p for s in series for _, p in s["puntos"]) - 5) / 10) * 10)
    ancho_plot, alto_plot = ANCHO - IZQ - DER, ALTO - ARR - ABA

    def x(d):
        return IZQ + ((d - d0).days if isinstance(d, date) else d) / total * ancho_plot

    def y(v):
        return ARR + (100 - v) / (100 - ymin) * alto_plot

    p = [f'<svg class="grafico-tendencia" viewBox="0 0 {ANCHO} {ALTO}" role="img" aria-labelledby="tt-t tt-d" '
         f'preserveAspectRatio="xMinYMin meet">',
         '<title id="tt-t">Tendencia del uso de tablespaces</title>',
         f'<desc id="tt-d">% usado por día y proyección hasta el 100 %. '
         + escape("; ".join(f"{s['destino']}/{s['objeto']}: se llena en ~{s['dias']:.0f} días" for s in series)) + '</desc>']
    paso = 20 if (100 - ymin) > 60 else 10
    for v in range(int(math.ceil(ymin / paso) * paso), 101, paso):
        p.append(f'<line class="rejilla" x1="{IZQ}" x2="{ANCHO - DER}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
        p.append(f'<text class="eje" x="{IZQ - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{v} %</text>')
    for etiqueta, v, clase in ((f"crítico {critico:g} %", critico, "u-critico"), (f"aviso {aviso:g} %", aviso, "u-aviso"),
                               ("lleno 100 %", 100, "u-lleno")):
        if v > ymin:
            p.append(f'<line class="umbral {clase}" x1="{IZQ}" x2="{ANCHO - DER}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>')
            p.append(f'<text class="eje umbral-txt" x="{IZQ + 4}" y="{y(v) - 4:.1f}">{etiqueta}</text>')
    paso_x = max(1, math.ceil(total / 7))
    for i in range(0, total + 1, paso_x):
        d = d0 + timedelta(days=i)
        p.append(f'<text class="eje" x="{x(i):.1f}" y="{ALTO - 12}" text-anchor="middle">{_fmt(d)}</text>')
    p.append(f'<line class="hoy" x1="{x(fecha):.1f}" x2="{x(fecha):.1f}" y1="{ARR}" y2="{ARR + alto_plot}"/>')
    p.append(f'<text class="eje" x="{x(fecha):.1f}" y="{ARR + alto_plot - 6}" dx="4">hoy</text>')

    finales = []
    for i, s in enumerate(series, 1):
        cl = f"s{i}"
        pts = " ".join(f"{x(f):.1f},{y(v):.1f}" for f, v in s["puntos"])
        p.append(f'<polyline class="linea {cl}" points="{pts}"/>')
        ult_f, ult_v = s["puntos"][-1]
        dx = min(s["dias"], (d0 + timedelta(days=total) - ult_f).days)
        fin_v = min(100.0, ult_v + s["ritmo"] * dx)
        p.append(f'<polyline class="proyeccion {cl}" points="{x(ult_f):.1f},{y(ult_v):.1f} {x((ult_f - d0).days + dx):.1f},{y(fin_v):.1f}"/>')
        for f, v in s["puntos"]:
            p.append(f'<circle class="punto {cl}" cx="{x(f):.1f}" cy="{y(v):.1f}" r="4"><title>{escape(s["destino"])} / {escape(s["objeto"])}, '
                     f'{_fmt(f)}: {_c(v)} %</title></circle>')
        if s["dias"] <= total - (ult_f - d0).days:
            p.append(f'<circle class="llenado {cl}" cx="{x((ult_f - d0).days + dx):.1f}" cy="{y(100):.1f}" r="5"><title>{escape(s["objeto"])}: '
                     f'lleno hacia el {_fmt(fecha_llenado(fecha, s["dias"]))}</title></circle>')
        finales.append(y(fin_v))
    for i, (s, yy) in enumerate(zip(series, _dodge(finales, 15, ARR + 8, ARR + alto_plot - 2)), 1):
        p.append(f'<line class="linea s{i}" x1="{ANCHO - DER + 8}" x2="{ANCHO - DER + 22}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        etq = f"{s['objeto']} ~{s['dias']:.0f} d"
        p.append(f'<text class="etq" x="{ANCHO - DER + 27}" y="{yy + 4:.1f}">{escape(etq)}</text>')
    p.append("</svg>")
    return "".join(p)


def svg_spark(puntos: list[tuple[date, float]], etiqueta: str, ancho: int = 132, alto: int = 30) -> str:
    """Mini gráfico de línea del % usado (histórico + hoy). Vacío si hay menos de 2 puntos. Color por CSS (clase spark)."""
    if len(puntos) < 2:
        return ""
    puntos = sorted(puntos)
    d0 = puntos[0][0]
    total = max(1, (puntos[-1][0] - d0).days)
    lo, hi = min(p for _, p in puntos), max(p for _, p in puntos)
    rango = (hi - lo) or 1.0
    pad = 4

    def xy(f, v):
        return (pad + (f - d0).days / total * (ancho - 2 * pad), pad + (hi - v) / rango * (alto - 2 * pad))

    pts = [xy(f, v) for f, v in puntos]
    linea = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    ux, uy = pts[-1]
    return (f'<svg class="spark" viewBox="0 0 {ancho} {alto}" role="img" aria-label="{escape(etiqueta)}: de {_c(puntos[0][1])} % a '
            f'{_c(puntos[-1][1])} % en {total} días"><polyline points="{linea}"/><circle cx="{ux:.1f}" cy="{uy:.1f}" r="3"/></svg>')
