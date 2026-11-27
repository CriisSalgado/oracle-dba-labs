"""Conexión falsa: devuelve filas de ejemplo según un fragmento del SQL."""
from dba import config


class FakeDB:
    def __init__(self, respuestas: dict):
        self.respuestas = respuestas
        self.consultas = []

    def filas(self, sql: str, **binds):
        self.consultas.append((sql, binds))
        for clave, valor in self.respuestas.items():
            if clave in sql:
                if isinstance(valor, Exception):
                    raise valor
                return list(valor)
        raise AssertionError(f"consulta sin respuesta falsa: {sql[:80]}")


def cfg(**overrides):
    return config.cargar(overrides=overrides)


CONTENEDORES = [(1, "CDB$ROOT"), (2, "PDB$SEED"), (3, "FREEPDB1"), (4, "PDB1")]
MB = 1024 * 1024
