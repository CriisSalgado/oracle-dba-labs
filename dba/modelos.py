"""Modelo de resultados del chequeo."""
from dataclasses import dataclass, field

NIVELES = ("OK", "AVISO", "CRITICO", "NO_APLICA")
_ORDEN = {"NO_APLICA": 0, "OK": 1, "AVISO": 2, "CRITICO": 3}


@dataclass(frozen=True)
class Hallazgo:
    chequeo: str
    destino: str
    nivel: str
    detalle: str
    valor: float | None = None
    objeto: str = ""
    # Opcionales para la presentación (no van al CSV): datafile, autoextend, MAXSIZE ilimitado y % del tamaño actual.
    archivo: str = ""
    autoextend: bool | None = None
    ilimitado: bool = False
    pct_actual: float | None = None
    # Datos numéricos para insights y vistas (bytes, causa del límite...). No van al CSV ni cuentan en la igualdad.
    datos: dict = field(default_factory=dict, compare=False, hash=False, repr=False)

    def __post_init__(self):
        if self.nivel not in NIVELES:
            raise ValueError(f"nivel inválido: {self.nivel!r}")


def peor_nivel(hallazgos) -> str:
    peor = "OK"
    for h in hallazgos:
        if _ORDEN[h.nivel] > _ORDEN[peor]:
            peor = h.nivel
    return peor


def codigo_salida(hallazgos) -> int:
    return {"OK": 0, "AVISO": 1, "CRITICO": 2}[peor_nivel(hallazgos)]


def nivel_por_umbral(valor: float, aviso: float, critico: float) -> str:
    if valor >= critico:
        return "CRITICO"
    if valor >= aviso:
        return "AVISO"
    return "OK"
