"""Capacidad real de crecimiento de un tablespace (lógica pura, sin base de datos).

Por datafile:
  tope efectivo = bytes actuales        si autoextend = NO
                  maxbytes              si autoextend = YES (con UNLIMITED, maxbytes es el tope físico del tipo)
Tope físico del tipo: smallfile 4 194 303 bloques x block_size (~32 GB con 8K; en Oracle 26ai Free un datafile smallfile con
MAXSIZE UNLIMITED muestra 4 194 302 bloques, medido 2026-11-27, por eso se compara con el 99 % del tope);
bigfile 4 294 967 293 bloques x block_size (~32 TB con 8K, medido en Oracle 26ai Free).

Espacio disponible: el libre del filesystem del directorio del datafile (df -P) o el usable_file_mb del diskgroup ASM.
Es COMPARTIDO por todos los datafiles de ese filesystem: el crecimiento de un tablespace en un mismo filesystem es
min(suma de lo que pueden crecer, libre), no la suma de los libres de cada archivo.

  capacidad real = bytes actuales + Σ por filesystem min(Σ(tope efectivo - bytes), libre)
  % usado real   = bytes usados en segmentos / capacidad real
"""
from dataclasses import dataclass, field

MB = 1024 * 1024
GB = 1024 * MB
TB = 1024 * GB
BLOQUES_SMALLFILE = 4194303       # los escenarios pueden reducirlo para simular un tope pequeño (siempre lo restauran)
BLOQUES_SMALLFILE_REAL = 4194303
BLOQUES_BIGFILE = 4294967293      # medido en el lab (maxbytes UNLIMITED de un bigfile con bloques de 8K)
TOLERANCIA_UNLIMITED = 0.99


def _coma(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def numero(x: float, decimales: int = 1) -> str:
    """Número visible con coma decimal (convención de todo el dashboard, el correo y el CSV legible)."""
    return f"{x:.{decimales}f}".replace(".", ",")


def bytes_legibles(n: float) -> str:
    """512 MB, 1,4 GB, 2,1 TB. Base 1024; MB sin decimales, GB y TB con uno; <1 MB si hay algo pero menos de 1 MB."""
    n = max(0, n)
    if 0 < n < MB:
        return "<1 MB"
    mb = round(n / MB)
    if mb < 1024:
        return f"{mb} MB"
    gb = round(n / GB, 1)
    if gb < 1024:
        return f"{_coma(gb)} GB"
    return f"{_coma(round(n / TB, 1))} TB"


def pct_legible(v: float) -> str:
    return f"{_coma(v)} %"


def kb_legibles(kb: float) -> str:
    return bytes_legibles(kb * 1024)


def tope_fisico(bigfile: bool, block_size: int) -> int:
    return (BLOQUES_BIGFILE if bigfile else BLOQUES_SMALLFILE) * block_size


@dataclass(frozen=True)
class Archivo:
    con_id: int
    ts: str
    nombre: str
    bytes: int
    maxbytes: int
    autoext: bool
    incremento: int
    bigfile: bool
    block_size: int
    temporal: bool = False


@dataclass(frozen=True)
class Espacio:
    clave: str              # identifica el filesystem o diskgroup (los archivos con la misma clave comparten el libre)
    etiqueta: str           # "/opt/oracle/oradata" o "diskgroup DATA"
    libre: int              # bytes
    tipo: str = "fs"        # "fs" | "asm"
    total: int | None = None


@dataclass
class Capacidad:
    actual: int
    capacidad: int
    usado: int
    pct: float
    causa: str              # sin_autoextend | maxsize | tope_fisico | disco | sin_dato
    limite_txt: str
    maxsize_declarado: int
    maxsize_inalcanzable: bool
    archivos: list = field(default_factory=list)
    bloqueados: list = field(default_factory=list)     # datafiles con autoextend cuyo NEXT es mayor que el libre


def tope_del_archivo(a: Archivo) -> int:
    return tope_fisico(a.bigfile, a.block_size)


def es_ilimitado(a: Archivo) -> bool:
    return a.autoext and a.maxbytes >= TOLERANCIA_UNLIMITED * tope_del_archivo(a)


def tope_efectivo(a: Archivo) -> int:
    if not a.autoext:
        return a.bytes
    return min(tope_del_archivo(a), max(a.maxbytes, a.bytes))


def next_bytes(a: Archivo) -> int:
    """NEXT en bytes: increment_by de dba_data_files viene en BLOQUES."""
    return a.incremento * a.block_size


def bloqueado_por_next(a: Archivo, e: "Espacio | None") -> bool:
    """Con autoextend, si NEXT es mayor que el libre del FS o diskgroup el datafile no puede extenderse (ORA-01653/ORA-01652)."""
    return a.autoext and e is not None and next_bytes(a) > e.libre


def crecimiento(a: Archivo, e: "Espacio | None") -> int:
    """Lo que el datafile puede crecer hasta su tope efectivo; 0 si su NEXT no cabe en el libre."""
    if bloqueado_por_next(a, e):
        return 0
    return max(0, tope_efectivo(a) - a.bytes)


def evaluar(archivos: list[Archivo], espacio_de: dict, usado: int) -> Capacidad:
    """espacio_de: nombre de archivo -> Espacio (o None si no se pudo medir el disco)."""
    actual = sum(a.bytes for a in archivos)
    grupos: dict[str, list] = {}          # clave -> [Espacio, pot_total, pot_maxsize_finito]
    pot_sin_dato = 0
    detalle = []
    for a in archivos:
        e = espacio_de.get(a.nombre)
        pot = crecimiento(a, e)
        if e is None:
            pot_sin_dato += pot
        else:
            g = grupos.setdefault(e.clave, [e, 0, 0])
            g[1] += pot
            if a.autoext and not es_ilimitado(a):
                g[2] += pot
        detalle.append({"nombre": a.nombre, "bytes": a.bytes, "tope": tope_efectivo(a), "autoext": a.autoext,
                        "ilimitado": es_ilimitado(a), "bigfile": a.bigfile, "tope_fisico": tope_del_archivo(a),
                        "espacio": e.etiqueta if e else "no medido", "libre": e.libre if e else None})
    crec = pot_sin_dato
    limitantes = []
    inalcanzable = False
    for e, pot, pot_fin in grupos.values():
        crec += min(pot, e.libre)
        if pot > e.libre:
            limitantes.append(e)
        if pot_fin > e.libre:
            inalcanzable = True
    capacidad = actual + crec
    declarado = sum(tope_efectivo(a) for a in archivos)
    if not any(a.autoext for a in archivos):
        causa, txt = "sin_autoextend", "tamaño fijo, sin autoextend"
    elif limitantes:
        causa = "disco"
        txt = "limitado por disco: " + "; ".join(f"{bytes_legibles(e.libre)} libres en {e.etiqueta}" for e in limitantes)
    elif pot_sin_dato:
        causa = "sin_dato"
        txt = f"limitado por MAXSIZE ({bytes_legibles(declarado)}); espacio en disco no medido"
    elif any(es_ilimitado(a) for a in archivos):
        causa = "tope_fisico"
        tipo = "bigfile" if all(a.bigfile for a in archivos) else "smallfile"
        txt = f"limitado por el tope físico del datafile ({tipo}: {bytes_legibles(max(tope_del_archivo(a) for a in archivos))})"
    else:
        causa, txt = "maxsize", f"limitado por MAXSIZE ({bytes_legibles(declarado)})"
    bloq = [a for a in archivos if bloqueado_por_next(a, espacio_de.get(a.nombre))]
    if bloq:
        mayor = max(bloq, key=next_bytes)
        libre = espacio_de[mayor.nombre].libre
        aviso = f"NEXT de {bytes_legibles(next_bytes(mayor))} mayor que los {bytes_legibles(libre)} libres: no puede extenderse"
        if all(bloqueado_por_next(a, espacio_de.get(a.nombre)) for a in archivos if a.autoext):
            causa, txt = "next_mayor", aviso
        else:
            txt += "; " + aviso
    return Capacidad(actual, capacidad, usado, usado / capacidad * 100 if capacidad else 0.0, causa, txt, declarado,
                     inalcanzable, detalle, bloq)
