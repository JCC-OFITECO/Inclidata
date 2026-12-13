"""
Gestión de conexiones a bases de datos externas (MySQL/MariaDB).

Las credenciales se almacenan en ipi_data/conexiones.json (gitignoreado junto con
el resto de ipi_data/).  Las contraseñas nunca se loguean ni se devuelven a
ningún cliente.  El módulo no importa pymysql en el nivel superior: lo hace de
forma diferida en probar_conexion y abrir_conexion para que la ausencia de pymysql
no impida arrancar la aplicación.
"""
import json
import logging
import os
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

_TIPOS_VALIDOS = {"mysql", "mariadb"}


def _ruta_conexiones() -> Path:
    """Ruta al archivo de conexiones; IPI_CONEXIONES la sobreescribe."""
    env = os.environ.get("IPI_CONEXIONES")
    if env:
        return Path(env)
    return Path(__file__).parent.parent / "ipi_data" / "conexiones.json"


def _sensores_usando_conexion(nombre_conexion: str) -> list[str]:
    """Lista los sensor_id cuyo config_importador.conexion coincide con nombre_conexion."""
    from utils import ipi_store  # import diferido; sin ciclo (ipi_store no importa ipi_conexiones)
    usando: list[str] = []
    for sensor_id in ipi_store.listar_sensores():
        try:
            info = ipi_store.info_sensor(sensor_id)
        except Exception:
            continue
        ci = info.get("config_importador")
        if isinstance(ci, dict) and ci.get("conexion") == nombre_conexion:
            usando.append(sensor_id)
    return sorted(usando)


# ---------------------------------------------------------------------------
# Lectura
# ---------------------------------------------------------------------------

def cargar_conexiones() -> dict:
    """Devuelve el dict completo (incluyendo password) o {} si el archivo no existe."""
    ruta = _ruta_conexiones()
    if not ruta.exists():
        return {}
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        logger.error("ipi_conexiones: error al cargar %s: %s", ruta, e)
        return {}


def listar_conexiones() -> list[dict]:
    """Lista de conexiones sin el campo password."""
    return [
        {
            "nombre":   nombre,
            "type":     d.get("type"),
            "host":     d.get("host"),
            "port":     d.get("port"),
            "user":     d.get("user"),
            "database": d.get("database"),
        }
        for nombre, d in cargar_conexiones().items()
    ]


# ---------------------------------------------------------------------------
# Escritura
# ---------------------------------------------------------------------------

def guardar_conexion(
    nombre: str,
    datos: dict,
    nombre_anterior: str | None = None,
) -> None:
    """
    Valida y persiste la conexión.

    Reglas:
    - nombre no puede estar vacío.
    - type ∈ {mysql, mariadb}.
    - host, user y database no pueden estar vacíos.
    - port debe ser int 1-65535.
    - driver siempre se escribe como 'pymysql'.
    - Si password llega vacía y ya existe una conexión con ese nombre (o con
      nombre_anterior si se está renombrando), se conserva la password guardada.
    - Si es una conexión nueva y la password está vacía, lanza ValueError.
    - nombre_anterior != None indica renombrado: borra la entrada antigua.
    - Escritura atómica: escribe en .tmp.json y luego os.replace.
    """
    nombre = (nombre or "").strip()
    if not nombre:
        raise ValueError("El nombre de la conexión no puede estar vacío.")

    tipo = datos.get("type", "")
    if tipo not in _TIPOS_VALIDOS:
        raise ValueError(
            f"type debe ser uno de {sorted(_TIPOS_VALIDOS)}, recibido: '{tipo}'"
        )
    if not (datos.get("host") or "").strip():
        raise ValueError("host no puede estar vacío.")
    try:
        port = int(datos.get("port") or 0)
        if not 1 <= port <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("port debe ser un entero entre 1 y 65535.")
    if not (datos.get("user") or "").strip():
        raise ValueError("user no puede estar vacío.")
    if not (datos.get("database") or "").strip():
        raise ValueError("database no puede estar vacío.")

    conx = cargar_conexiones()

    # Conservar password anterior si llega vacía
    pwd = (datos.get("password") or "").strip()
    if not pwd:
        clave_busqueda = nombre_anterior if nombre_anterior else nombre
        pwd = conx.get(clave_busqueda, {}).get("password", "")
    if not pwd:
        raise ValueError("La contraseña es obligatoria para una conexión nueva.")

    # Renombrar: bloquear si algún sensor usa la conexión
    if nombre_anterior and nombre_anterior != nombre:
        usando = _sensores_usando_conexion(nombre_anterior)
        if usando:
            raise ValueError(
                f"La conexión '{nombre_anterior}' está en uso por los sensores "
                f"{', '.join(sorted(usando))} y no se puede renombrar."
            )
        if nombre_anterior in conx:
            del conx[nombre_anterior]

    conx[nombre] = {
        "type":     tipo,
        "host":     datos["host"].strip(),
        "port":     port,
        "user":     datos["user"].strip(),
        "password": pwd,
        "database": datos["database"].strip(),
        "driver":   "pymysql",
    }

    ruta = _ruta_conexiones()
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta_tmp = ruta.with_suffix(".tmp.json")
    ruta_tmp.write_text(
        json.dumps(conx, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(ruta_tmp, ruta)
    logger.info("ipi_conexiones: conexión '%s' guardada", nombre)


def eliminar_conexion(nombre: str) -> None:
    """Elimina la conexión. Lanza ValueError si algún sensor la usa. No hace nada si no existe."""
    conx = cargar_conexiones()
    if nombre not in conx:
        return
    usando = _sensores_usando_conexion(nombre)
    if usando:
        raise ValueError(
            f"La conexión '{nombre}' está en uso por los sensores "
            f"{', '.join(sorted(usando))} y no se puede eliminar."
        )
    del conx[nombre]
    ruta = _ruta_conexiones()
    ruta_tmp = ruta.with_suffix(".tmp.json")
    ruta_tmp.write_text(
        json.dumps(conx, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    os.replace(ruta_tmp, ruta)
    logger.info("ipi_conexiones: conexión '%s' eliminada", nombre)


# ---------------------------------------------------------------------------
# Prueba de conectividad
# ---------------------------------------------------------------------------

def probar_conexion(datos: dict) -> tuple[bool, str]:
    """
    Intenta conectar con los datos proporcionados.
    pymysql se importa de forma diferida para no bloquear el arranque si no está instalado.
    La password nunca aparece en el mensaje devuelto.
    """
    try:
        import pymysql
    except ImportError:
        return False, "PyMySQL no instalado. Ejecute: pip install pymysql==1.2.3"

    host = (datos.get("host") or "").strip()
    port = datos.get("port")
    user = (datos.get("user") or "").strip()
    pwd  = datos.get("password") or ""
    db   = (datos.get("database") or "").strip()

    try:
        port_i = int(port) if port is not None else 3306
    except (TypeError, ValueError):
        return False, f"Puerto inválido: '{port}'"

    try:
        con = pymysql.connect(
            host=host,
            port=port_i,
            user=user,
            password=pwd,
            database=db,
            connect_timeout=5,
            charset="utf8mb4",
        )
        with con:
            with con.cursor() as cur:
                cur.execute("SELECT VERSION()")
                version = cur.fetchone()[0]
        return True, f"Conexión correcta. Servidor: {version}"
    except Exception as e:
        msg = str(e)
        if pwd and pwd in msg:
            msg = msg.replace(pwd, "***")
        return False, f"Error de conexión: {msg}"


# ---------------------------------------------------------------------------
# Context manager para uso en importadores (R4a+)
# ---------------------------------------------------------------------------

@contextmanager
def abrir_conexion(nombre: str):
    """
    Context manager que devuelve una conexión pymysql activa.
    Lanza KeyError si la conexión no existe.
    Lanza ImportError si pymysql no está instalado.
    """
    import pymysql

    conx = cargar_conexiones()
    if nombre not in conx:
        raise KeyError(f"Conexión '{nombre}' no encontrada en conexiones.json.")
    d = conx[nombre]
    con = pymysql.connect(
        host=d["host"],
        port=int(d["port"]),
        user=d["user"],
        password=d["password"],
        database=d["database"],
        connect_timeout=5,
        charset="utf8mb4",
    )
    try:
        yield con
    finally:
        con.close()
