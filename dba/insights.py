"""Insights: qué cambió desde ayer y cuándo se llena el tablespace que antes se llena (lógica pura, sin base de datos)."""
from datetime import date

from dba import capacidad, grafico, tendencia
from dba.modelos import Hallazgo

SEVERIDAD = {"NO_APLICA": 0, "OK": 0, "AVISO": 1, "CRITICO": 2}


def _clave(chequeo, destino, objeto) -> tuple:
    return (chequeo, destino, objeto)


def diff_desde_ayer(hoy: list[Hallazgo], ayer_filas: list[dict] | None) -> dict | None:
    """Compara los problemas (AVISO/CRITICO) de hoy con los del CSV anterior. None si no hay día anterior.

    nuevos: hoy es problema y ayer no existía o estaba OK. resueltos: ayer era problema y hoy está OK, NO_APLICA o ya no aparece.
    empeoraron / mejoraron: problema en ambos días con distinta severidad (AVISO <-> CRITICO).
    """
    if ayer_filas is None:
        return None
    antes = {_clave(f["chequeo"], f["destino"], f["objeto"]): f["nivel"] for f in ayer_filas}
    ahora = {_clave(h.chequeo, h.destino, h.objeto): h for h in hoy}

    def item(k, a, b, detalle=""):
        return {"chequeo": k[0], "destino": k[1], "objeto": k[2], "antes": a, "ahora": b, "detalle": detalle}

    d = {"nuevos": [], "resueltos": [], "empeoraron": [], "mejoraron": []}
    for k, h in ahora.items():
        a, b = antes.get(k, "OK"), h.nivel
        if SEVERIDAD[b] == 0:
            continue
        if SEVERIDAD[a] == 0:
            d["nuevos"].append(item(k, a, b, h.detalle))
        elif SEVERIDAD[b] > SEVERIDAD[a]:
            d["empeoraron"].append(item(k, a, b, h.detalle))
        elif SEVERIDAD[b] < SEVERIDAD[a]:
            d["mejoraron"].append(item(k, a, b, h.detalle))
    for k, a in antes.items():
        if SEVERIDAD[a] == 0:
            continue
        h = ahora.get(k)
        if h is None or SEVERIDAD[h.nivel] == 0:
            d["resueltos"].append(item(k, a, h.nivel if h else "OK"))
    return d


def pronostico(fecha: date, hallazgos: list[Hallazgo], historico: dict | None) -> dict | None:
    """El tablespace que antes se llena según el ritmo medido; None si no hay histórico suficiente."""
    series = tendencia.series(fecha, hallazgos, historico or {}, maximo=1)
    if not series:
        return None
    s = series[0]
    llena = grafico.fecha_llenado(fecha, s["dias"]).isoformat()
    return {"destino": s["destino"], "objeto": s["objeto"], "dias": s["dias"], "llena": llena,
            "texto": f"{s['destino']} / {s['objeto']} se llena primero: ~{s['dias']:.0f} días (hacia el {llena}), "
                     f"a {capacidad.numero(s['ritmo'], 2)} % por día"}
