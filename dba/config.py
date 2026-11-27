"""Carga de config.toml (tomllib) y de .env (solo la contraseña y similares; nunca va en el toml)."""
import copy
import os
import shlex
import tomllib
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
RUTA_TOML = Path(__file__).resolve().parent / "config.toml"


def _mezclar(base: dict, extra: dict) -> dict:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _mezclar(base[k], v)
        else:
            base[k] = v
    return base


def cargar(ruta: Path | None = None, overrides: dict | None = None) -> dict:
    with open(ruta or RUTA_TOML, "rb") as f:
        cfg = tomllib.load(f)
    if os.environ.get("DBA_EXEC_PREFIJO"):     # p. ej. DBA_EXEC_PREFIJO="docker exec mi-oracle" (también lo usan los escenarios)
        cfg["so"]["exec_prefijo"] = os.environ["DBA_EXEC_PREFIJO"]
    cfg = _mezclar(cfg, copy.deepcopy(overrides or {}))
    pref = cfg.get("so", {}).get("exec_prefijo")
    if isinstance(pref, str):                 # --set so.exec_prefijo="docker exec mi-oracle"
        cfg["so"]["exec_prefijo"] = shlex.split(pref)
    return cfg


def parsear_set(texto: str) -> dict:
    """'seccion.clave=valor' -> {'seccion': {'clave': valor}} (valor: bool, int, float o texto)."""
    ruta, _, bruto = texto.partition("=")
    seccion, _, clave = ruta.partition(".")
    if not seccion or not clave or not _:
        raise ValueError(f"--set espera seccion.clave=valor, recibió {texto!r}")
    if bruto.lower() in ("true", "false"):
        valor = bruto.lower() == "true"
    else:
        try:
            valor = int(bruto)
        except ValueError:
            try:
                valor = float(bruto)
            except ValueError:
                valor = bruto
    return {seccion: {clave: valor}}


def cargar_env(ruta: Path | None = None) -> dict:
    """Credenciales del lab: archivo .env (fuera de git) y, con prioridad, la variable de entorno ORACLE_PWD."""
    env = {}
    p = ruta or (RAIZ / ".env")
    if p.exists():
        for linea in p.read_text().splitlines():
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                k, v = linea.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    if os.environ.get("ORACLE_PWD"):
        env["ORACLE_PWD"] = os.environ["ORACLE_PWD"]
    return env
