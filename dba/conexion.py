"""Conexión real a Oracle (python-oracledb, modo thin). La contraseña sale de .env, nunca del toml."""
import oracledb


class Conexion:
    def __init__(self, con):
        self.con = con

    def filas(self, sql: str, **binds) -> list[tuple]:
        cur = self.con.cursor()
        try:
            cur.execute(sql, binds)
            return cur.fetchall()
        finally:
            cur.close()

    def cerrar(self):
        self.con.close()


def abrir(cfg: dict, password: str, servicio: str) -> Conexion:
    d = cfg["destino"]
    con = oracledb.connect(user=d["usuario"], password=password, dsn=f"{d['host']}:{d['puerto']}/{servicio}",
                           tcp_connect_timeout=d["timeout_conexion"])
    con.call_timeout = 30000
    return Conexion(con)
