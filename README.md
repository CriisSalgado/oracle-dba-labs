# oracle-dba-labs

Chequeo diario de un DBA de Oracle, escrito desde cero para practicar en un laboratorio: lee el sistema operativo y la base, calcula la **capacidad real** de cada tablespace, y genera un dashboard HTML con una vista de **Insights** (qué requiere acción hoy), un CSV y un correo resumen.

> **Es una versión de laboratorio reescrita, sin nada de un entorno real.** No contiene código, datos, nombres de servidores ni configuración de ninguna empresa. Los nombres (PDB1, LAB_EXPIRA, TS_LLENO...) y las direcciones (127.0.0.1 y rangos de documentación) son de prueba. Úsalo solo contra el contenedor del laboratorio que se describe abajo; no lo apuntes a una base de producción sin revisarlo antes.

![Vista Insights del dashboard (datos falsos)](docs/dashboard-insights-claro.png)

## Qué revisa
- **Sistema operativo:** particiones (`df -P`) y, para cada datafile, el filesystem donde vive.
- **Base de datos (todas las PDB desde la CDB):** tablespaces (temporales incluidos), contraseñas por vencer, cuentas bloqueadas o expiradas, jobs fallidos, logins fallidos (ORA-01017, con IP y equipo enmascarado), conexión a cada servicio y servicios definidos no activos, backups RMAN, FRA, alert log (ORA-), sesiones bloqueadas, objetos inválidos, límites de procesos y sesiones, ASM, RAC y Data Guard.
- **Tendencia:** días hasta llenarse por tablespace, por regresión lineal sobre los `metricas.csv` de días anteriores.
- **Capacidad real (lo central):** un autoextend `UNLIMITED` no significa "nunca se llena". La capacidad es `bytes actuales + Σ por filesystem min(Σ(tope efectivo - bytes), libre)`, donde el tope efectivo es el tamaño actual (sin autoextend), el `MAXSIZE` (con autoextend) y nunca más que el tope físico del tipo (smallfile ≈ 32 GB por datafile con bloque de 8K, bigfile ≈ 32 TB); el libre sale de `df -P <directorio del datafile>` o de `usable_file_mb` de ASM, y es **compartido** por los datafiles del mismo filesystem. Hallazgos propios: `datafile_tope` (datafile en su tope físico), `maxsize` (MAXSIZE inalcanzable por el disco), `next_mayor` (el NEXT, que `increment_by` da en bloques, es mayor que el libre: el datafile no puede extenderse) y `filesystems` (sobrecompromiso: lo que pueden pedir los datafiles con MAXSIZE finito frente al libre; los UNLIMITED no suman, para no generar alertas permanentes).
- **Insights** (primera vista del dashboard): principales riesgos con "por qué importa", acciones numeradas por severidad (consultas de solo lectura o ejemplos), cambios desde ayer (nuevos, resueltos, empeoraron), pronóstico de llenado y mini gráficos de los tablespaces más llenos.

Todas las cifras de bytes salen en MB, GB o TB (base 1024) y los números usan coma decimal.

## Arquitectura
```text
dba/chequeo.py      orquesta: conecta, ejecuta los chequeos, escribe salidas/AAAA-MM-DD/ y envía el correo
dba/chequeos.py     un chequeo por función; cada uno devuelve Hallazgo(chequeo, destino, nivel, detalle, valor, objeto)
dba/capacidad.py    lógica pura de capacidad real (sin base de datos)
dba/insights.py     diff desde ayer y pronóstico;  dba/tendencia.py  histórico y regresión
dba/salidas.py      CSV, dashboard.html (jinja2, sin JS, vistas con :target + :has()), correo.html y SMTP
dba/escenarios/     inyecta problemas en la base del lab, comprueba que el chequeo los ve y los revierte
dba/tests/          tests unitarios con una conexión falsa (no necesitan Oracle)
oracle/init/        SQL de semilla: PDB1-PDB3 y datos de prueba (idempotentes)
```
Exit code del chequeo: 0 todo OK, 1 hay AVISO, 2 hay CRITICO.

## Requisitos
- [uv](https://github.com/astral-sh/uv) (instala Python 3.12 y las dependencias: oracledb en modo thin, jinja2, aiosmtpd).
- Un runtime de contenedores: [`container`](https://github.com/apple/container) de Apple (macOS en Apple Silicon) o Docker o podman. Unos 3 GB de RAM para Oracle.

## Levantar Oracle Free en un contenedor (solo en 127.0.0.1)
Imagen Oracle Database 26ai Free, variante lite, **fijada por digest** (el tag `latest-lite` es móvil; el digest corresponde a Oracle AI Database 26ai Free 23.26.4.0.0, comprobado con `select banner_full from v$version` el 2026-11-27): `container-registry.oracle.com/database/free@sha256:0d714311690f0481b49819ff6f35f756441ca165ad3d757c90a8e351fbf567da`

```sh
container system start   # solo con Apple container, si el servicio está detenido
cp .env.example .env    # pon una clave en ORACLE_PWD (por ejemplo: python3 -c "import secrets;print(secrets.token_urlsafe(18))")
container volume create oradata
# El volumen nuevo es de root y el usuario oracle (uid 54321) necesita escribir (una sola vez):
container run --rm --user 0 --entrypoint /bin/bash -v oradata:/opt/oracle/oradata \
  container-registry.oracle.com/database/free@sha256:0d714311690f0481b49819ff6f35f756441ca165ad3d757c90a8e351fbf567da -c 'chown 54321:54321 /opt/oracle/oradata; chmod 770 /opt/oracle/oradata'
container run -d --name oracle-free -m 3G -p 127.0.0.1:1521:1521 --env-file .env \
  -v oradata:/opt/oracle/oradata container-registry.oracle.com/database/free@sha256:0d714311690f0481b49819ff6f35f756441ca165ad3d757c90a8e351fbf567da
container logs oracle-free | grep "DATABASE IS READY"      # tarda del orden de un minuto la primera vez
```
La primera vez \`run\` descarga la imagen. Con Docker o podman, el mismo comando sustituyendo `container` por `docker` o `podman` (el `-p 127.0.0.1:1521:1521` publica el puerto solo en loopback; no lo abras a la red). El nombre `oracle-free` del contenedor debe coincidir con `so.exec_prefijo` de `dba/config.toml`.

Datos de prueba (cada script es idempotente; se ejecutan dentro del contenedor, sin instalar nada en tu máquina):
```sh
for f in oracle/init/01-pdbs.sql oracle/init/02-datos-prueba.sql oracle/init/03-verificacion.sql; do
  container exec -i oracle-free bash -c 'sqlplus -s "sys/$ORACLE_PWD@localhost:1521/FREE as sysdba"' < "$f"
done
```
Quedan PDB1-PDB3 (FREEPDB1 viene por defecto), `TS_LLENO` y `TS_AUTOEXT` al ~90 %, `LAB_EXPIRA` con la contraseña por vencer y un job que falla a propósito. Para borrar todo: `container rm -f oracle-free && container volume rm oradata`.

### Otros nombres, otro runtime u otro puerto
El chequeo habla con Oracle por el puerto publicado (\`[destino] puerto\` en \`dba/config.toml\`, 1521 por defecto) y lee \`df\` ejecutando un comando dentro del contenedor (\`[so] exec_prefijo\`). Si usas otro nombre de contenedor, otro runtime u otro puerto:
\`\`\`sh
export DBA_EXEC_PREFIJO="docker exec mi-oracle"     # vale para el chequeo y para los escenarios
uv run python -m dba.chequeo --set destino.puerto=1522 --set "so.exec_prefijo=docker exec mi-oracle"   # o por opción (solo el chequeo)
\`\`\`
(Con otro puerto publica el contenedor con \`-p 127.0.0.1:1522:1521\`. Para los escenarios, cambia el puerto en \`dba/config.toml\`.)

## Correr el chequeo
```sh
uv sync                                           # la clave se lee de .env; o: export ORACLE_PWD='...' (tiene prioridad)
uv run python -m dba.chequeo --sin-correo         # salidas en salidas/AAAA-MM-DD/ (ignorado por git)
# Correo de prueba, solo en loopback: en otra terminal
PYTHONUNBUFFERED=1 uv run python -m aiosmtpd -n -l 127.0.0.1:8025
uv run python -m dba.chequeo                      # y esta vez envía el correo
```
Opciones: `--fecha AAAA-MM-DD`, `--salidas <carpeta>`, `--set seccion.clave=valor` (repetible; por ejemplo `--set umbrales.tablespace_aviso=80`).

## Configuración (`dba/config.toml`)
- `[destino]`: host, puerto, usuario (`SYSTEM`), servicio del CDB y lista de PDB. **La contraseña no va aquí**: sale de la variable `ORACLE_PWD` o del archivo `.env`.
- `[umbrales]`: avisos y críticos de tablespaces, particiones, ASM, FRA, procesos, contraseñas, logins fallidos, bloqueos, tendencia, ventana de 24 h.
- `[so]`: cómo se ejecuta `df`. `transporte = "exec"` usa `exec_prefijo` (`["container", "exec", "oracle-free"]`; `["docker", "exec", "oracle-free"]` con Docker). `"ssh"` está implementado pero no se probó contra un servidor.
- `[chequeos]`: `backup_requerido` (falso en el lab), errores ORA- críticos y ruido conocido del alert log que se ignora.
- `[sanitizacion]`: `ocultar_hostnames` muestra el equipo cliente de los logins fallidos como `cliente-<hash>`. La IP origen sí se muestra: revísala antes de publicar una salida real.

## Salidas
`salidas/AAAA-MM-DD/` contiene `metricas.csv`, `dashboard.html` (archivo local autocontenido: SVG inline, sin JavaScript ni red, tema claro y oscuro, imprimible; vistas Insights, Espacio, Seguridad, Disponibilidad, Rendimiento y Detalle) y `correo.html` (resumen de Insights con CSS inline). Ejemplos generados **con datos falsos** en [`docs/ejemplo/`](docs/ejemplo/): ábrelos en el navegador.

## Tests y escenarios
```sh
uv run python -m unittest discover -s dba/tests -t .    # unitarios, con conexión falsa; no necesitan Oracle
uv run python -m dba.escenarios.correr --lista           # los 19 escenarios
uv run python -m dba.escenarios.correr [ID ...]          # inyecta, comprueba, revierte y verifica la línea base
uv run python -m dba.escenarios.visuales [--real] [nombre ...]   # dashboards de ejemplo (datos falsos; --real mide el lab)
```
Los escenarios **escriben en la base del contenedor** (usuarios `LAB_ESC*`, tablespaces `TS_ESC*`, que borran al terminar) y ejecutan `lsnrctl` dentro del contenedor (escenario 11: baja y levanta el listener). Úsalos solo contra el contenedor del lab. La IP de origen de los logins fallidos depende del runtime (con Apple `container` es la puerta de enlace de su red virtual, no 127.0.0.1). Tres son simulados: el 15 (tope físico de smallfile reducido a 100 MB para no crear 32 GB), el 17 (diskgroup ASM sintético, porque Free no tiene ASM) y el 18 (la lectura de `df` se inyecta con poco libre).

## Limitaciones
- ASM, RAC y Data Guard no existen en Free: esos chequeos dan NO_APLICA (o datos sintéticos en los tests y el escenario 17). La imagen Free lite no trae el binario `rman`: con `backup_requerido = false` el chequeo de backups es NO_APLICA y con `true` y sin backups da AVISO. No se probó un backup real.
- El transporte `ssh` y la lectura de `df` con montajes superpuestos fuera de un contenedor no se han probado.
- El pronóstico de días hasta llenar un filesystem (sumando el ritmo de sus tablespaces) no está hecho; hoy solo hay pronóstico por tablespace.
- Es una herramienta de práctica, no un producto: sin garantías (ver licencia).

## Licencia
MIT, ver [LICENSE](LICENSE). © 2026 Cristian Josué Salgado.
