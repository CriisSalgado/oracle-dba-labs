"""Tipos y verificación pura de los escenarios (sin base de datos)."""
from dataclasses import dataclass, field
from typing import Callable

from dba.modelos import Hallazgo


@dataclass(frozen=True)
class Esperado:
    chequeo: str
    destino: str
    objeto: str | None          # None = cualquier objeto
    nivel: str
    detalle_contiene: str = ""


@dataclass
class Fase:
    accion: Callable            # accion(ctx)
    esperado: list
    pausa: float = 0.0          # segundos a esperar tras la acción, antes de chequear
    comprobar: Callable | None = None   # comprobar(ctx, hallazgos) -> [(descripcion, obtenido, ok)] para lo que no es un hallazgo


@dataclass
class Escenario:
    id: int
    titulo: str
    fases: list
    revertir: Callable          # revertir(ctx); debe tolerar que la inyección no se haya completado
    cfg: dict = field(default_factory=dict)   # overrides de config SOLO mientras está inyectado


def verificar(hallazgos: list[Hallazgo], e: Esperado) -> tuple[bool, str]:
    """(cumple, texto obtenido). Cumple si existe un hallazgo con chequeo, destino, objeto y nivel esperados."""
    candidatos = [h for h in hallazgos if h.chequeo == e.chequeo and h.destino == e.destino
                  and (e.objeto is None or h.objeto == e.objeto)]
    if not candidatos:
        return False, "no apareció el hallazgo"
    for h in candidatos:
        if h.nivel == e.nivel and e.detalle_contiene in h.detalle:
            return True, f"{h.nivel}: {h.detalle}"
    h = candidatos[0]
    return False, f"{h.nivel}: {h.detalle}"


def conjunto_no_ok(hallazgos: list[Hallazgo]) -> set:
    return {(h.chequeo, h.destino, h.objeto, h.nivel) for h in hallazgos if h.nivel in ("AVISO", "CRITICO")}
