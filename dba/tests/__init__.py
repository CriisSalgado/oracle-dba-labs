"""Tests unitarios. Aíslan el entorno: una variable DBA_EXEC_PREFIJO del usuario no debe cambiar los resultados."""
import os

os.environ.pop("DBA_EXEC_PREFIJO", None)
