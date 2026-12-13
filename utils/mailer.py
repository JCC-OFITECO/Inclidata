# Procedencia: copia literal de maketator_web/utils/mailer.py (commit 48e245f, 2026-12).
# No se parchea aquí: los cambios se hacen en Maketator y se vuelve a copiar.
"""Módulo de envío de correo para el programador automático de lotes.

Módulo puro: no importa modelos SQLModel, no abre sesiones de BD y no conoce
``ScheduledTask``. Recibe datos ya resueltos desde ``core/scheduler.py``.

Variables de entorno requeridas (definir en ``.env``):
    SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_APP_PASSWORD
"""

import logging
import mimetypes
import os
import smtplib
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# ── Constantes ────────────────────────────────────────────────────────────────

LIMITE_MENSAJE_BYTES = 25 * 1024 * 1024
MAX_PARTES = 20
ASUNTO_DEFECTO = "Maketator — {lote} ({fecha})"
CUERPO_DEFECTO = (
    "Informe automático generado por Maketator Web.\n\nLote: {lote}\nFecha: {fecha}\n"
)


# ── Configuración SMTP ────────────────────────────────────────────────────────

def _config_smtp() -> Optional[dict]:
    """Lee las variables de entorno SMTP y devuelve un dict de configuración.

    Devuelve ``None`` si falta alguna de las cuatro variables o si ``SMTP_PORT``
    no es un entero válido.
    """
    host = os.getenv("SMTP_HOST")
    port_str = os.getenv("SMTP_PORT")
    user = os.getenv("SMTP_USER")
    password = os.getenv("SMTP_APP_PASSWORD")

    if not all([host, port_str, user, password]):
        return None
    try:
        port = int(port_str)
    except (ValueError, TypeError):
        return None

    return {"host": host, "port": port, "user": user, "password": password}


def smtp_configurado() -> bool:
    """Devuelve ``True`` si las cuatro variables SMTP están correctamente configuradas."""
    return _config_smtp() is not None


# ── Utilidades de texto ───────────────────────────────────────────────────────

def resolver_tokens(texto: str, lote: str, fecha: str) -> str:
    """Sustituye los tokens ``{lote}`` y ``{fecha}`` en el texto.

    Usa ``str.replace`` deliberadamente en lugar de ``str.format`` para evitar
    que llaves libres en el texto del usuario (p.ej. ``{nombre}``) provoquen
    un ``KeyError``.
    """
    return texto.replace("{lote}", lote).replace("{fecha}", fecha)


def resolver_parte(texto: str, indice: int, total: int, anexar: bool = False) -> str:
    """Sustituye o anexa el contador de parte en el texto.

    El contador solo aparece cuando hay más de una parte. Con una sola parte
    el token ``{parte}`` se elimina y el texto resultante se normaliza para
    no dejar espacios dobles.

    - Si ``{parte}`` está en el texto: se sustituye por ``(indice/total)`` o
      por cadena vacía si ``total <= 1``, normalizando espacios en ese caso.
    - Si ``{parte}`` no está y ``anexar`` es ``True`` y ``total > 1``: se
      devuelve ``f"{texto} (indice/total)"``.
    - En cualquier otro caso el texto se devuelve sin cambios.
    """
    contador = f"({indice}/{total})" if total > 1 else ""
    if "{parte}" in texto:
        resultado = texto.replace("{parte}", contador)
        if not contador:
            resultado = " ".join(resultado.split())
        return resultado
    if anexar and contador:
        return f"{texto} {contador}"
    return texto


# ── Construcción y transporte SMTP ────────────────────────────────────────────

def _construir_mensaje(
    destinatarios: list,
    asunto: str,
    cuerpo: str,
    adjuntos: Optional[list] = None,
) -> EmailMessage:
    """Construye un EmailMessage sin abrir ninguna conexión.

    Lanza ``RuntimeError`` si SMTP no está configurado (el llamador debe
    comprobarlo antes de llamar a esta función).
    """
    cfg = _config_smtp()
    if cfg is None:
        raise RuntimeError("SMTP no configurado — no se puede construir el mensaje")

    msg = EmailMessage()
    msg["From"] = cfg["user"]
    msg["To"] = ", ".join(destinatarios)
    msg["Subject"] = asunto
    msg.set_content(cuerpo)

    for adj in (adjuntos or []):
        p = Path(adj)
        tipo_mime, _ = mimetypes.guess_type(str(p))
        if tipo_mime:
            maintype, subtype = tipo_mime.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(
            p.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=p.name,
        )

    return msg


def _abrir_smtp(cfg: dict) -> Optional[smtplib.SMTP]:
    """Abre una conexión SMTP con starttls y login.

    Devuelve la conexión abierta o ``None`` si ocurre cualquier error.
    El llamador es responsable de cerrarla con ``quit()``.
    """
    try:
        conn = smtplib.SMTP(cfg["host"], cfg["port"], timeout=60)
        conn.starttls()
        conn.login(cfg["user"], cfg["password"])
        return conn
    except Exception:
        logger.exception("[MAIL] Error abriendo conexión SMTP")
        return None


# ── Envío SMTP ────────────────────────────────────────────────────────────────

def enviar(
    destinatarios: list,
    asunto: str,
    cuerpo: str,
    adjuntos: Optional[list] = None,
) -> bool:
    """Envía un correo electrónico con adjuntos opcionales.

    Devuelve ``True`` si el envío fue exitoso, ``False`` en cualquier otro caso.
    No propaga excepciones: todos los errores quedan en el log.
    """
    if not destinatarios:
        logger.warning("[MAIL] Lista de destinatarios vacía — envío omitido")
        return False

    cfg = _config_smtp()
    if cfg is None:
        logger.error("[MAIL] SMTP no configurado en .env — envío omitido")
        return False

    msg = _construir_mensaje(destinatarios, asunto, cuerpo, adjuntos)

    if len(msg.as_bytes()) > LIMITE_MENSAJE_BYTES:
        logger.error(
            "[MAIL] Mensaje supera el límite de %.1f MB — envío omitido",
            LIMITE_MENSAJE_BYTES / (1024 * 1024),
        )
        return False

    conn = _abrir_smtp(cfg)
    if conn is None:
        return False

    try:
        conn.send_message(msg)
        n_adj = len(adjuntos) if adjuntos else 0
        logger.info(
            "[MAIL] Correo enviado a %d destinatario(s) con %d adjunto(s)",
            len(destinatarios),
            n_adj,
        )
        return True
    except Exception:
        logger.exception("[MAIL] Fallo enviando correo")
        return False
    finally:
        try:
            conn.quit()
        except Exception:
            pass


# ── Orquestador de lote ───────────────────────────────────────────────────────

def enviar_lote(
    destinatarios: list,
    asunto: str,
    cuerpo: str,
    partes: list,
    ruta_aviso: str = "",
) -> tuple[int, int]:
    """Envía un lote de PDFs, uno por correo, reutilizando una sola conexión SMTP.

    Devuelve ``(enviadas, total)``. El contador de parte solo aparece en el
    asunto cuando hay más de una parte.

    Casos especiales:
    - Sin partes existentes: un correo sin adjunto con ``ruta_aviso`` en el cuerpo.
    - Más de ``MAX_PARTES`` partes: un correo sin adjunto indicando el directorio.
    """
    if not destinatarios:
        logger.warning("[MAIL] Lista de destinatarios vacía — envío omitido")
        return (0, 0)

    cfg = _config_smtp()
    if cfg is None:
        logger.error("[MAIL] SMTP no configurado en .env — envío omitido")
        return (0, 0)

    # Descartar partes que no existen en disco
    rutas: list[Path] = []
    for p in partes:
        ruta = Path(p)
        if ruta.exists():
            rutas.append(ruta)
        else:
            logger.warning("[MAIL] Parte no encontrada en disco: %s", p)

    # ── CASO A: sin partes válidas ────────────────────────────────────────────
    if not rutas:
        cuerpo_final = cuerpo
        if ruta_aviso:
            cuerpo_final += (
                "\n\nNo se pudo adjuntar el resultado. Los ficheros quedaron "
                f"disponibles en:\n{ruta_aviso}"
            )
        asunto_final = resolver_parte(asunto, 1, 1, anexar=True)
        ok = enviar(destinatarios, asunto_final, cuerpo_final)
        return (1, 1) if ok else (0, 1)

    # ── CASO B: demasiadas partes ─────────────────────────────────────────────
    if len(rutas) > MAX_PARTES:
        directorio = str(rutas[0].parent)
        n = len(rutas)
        cuerpo_final = cuerpo + (
            f"\n\nEl lote se dividio en {n} partes, demasiadas para enviarlas "
            f"por correo. Los ficheros estan en:\n{directorio}"
        )
        asunto_final = resolver_parte(asunto, 1, 1, anexar=True)
        ok = enviar(destinatarios, asunto_final, cuerpo_final)
        return (1, 1) if ok else (0, 1)

    # ── CASO C: envío multiparte ──────────────────────────────────────────────
    total = len(rutas)
    conn = _abrir_smtp(cfg)
    if conn is None:
        logger.error("[MAIL] No se pudo abrir la conexión SMTP — lote no enviado")
        return (0, total)

    enviadas = 0
    try:
        for i, ruta in enumerate(rutas, start=1):
            asunto_parte = resolver_parte(asunto, i, total, anexar=True)
            cuerpo_parte = resolver_parte(cuerpo, i, total, anexar=False)
            msg = _construir_mensaje(destinatarios, asunto_parte, cuerpo_parte, [ruta])

            # Si el mensaje supera el límite, enviar sin adjunto con la ruta en el cuerpo
            if len(msg.as_bytes()) > LIMITE_MENSAJE_BYTES:
                logger.warning(
                    "[MAIL] Parte %d/%d supera el límite de %.1f MB — se envía sin adjunto",
                    i, total, LIMITE_MENSAJE_BYTES / (1024 * 1024),
                )
                cuerpo_sin_adj = cuerpo_parte + (
                    "\n\nEsta parte supera el limite de tamano del servidor de correo "
                    f"y quedo disponible en:\n{ruta}"
                )
                msg = _construir_mensaje(destinatarios, asunto_parte, cuerpo_sin_adj)

            try:
                conn.send_message(msg)
                enviadas += 1
            except Exception:
                logger.warning(
                    "[MAIL] Fallo enviando parte %d/%d — reintentando en 5 s", i, total
                )
                time.sleep(5)
                # Cerrar conexión vieja e intentar reabrir
                try:
                    conn.quit()
                except Exception:
                    pass
                conn = _abrir_smtp(cfg)
                if conn is None:
                    logger.error(
                        "[MAIL] No se pudo reabrir la conexión SMTP — parte %d/%d no enviada",
                        i, total,
                    )
                    continue
                try:
                    conn.send_message(msg)
                    enviadas += 1
                except Exception:
                    logger.warning(
                        "[MAIL] Reintento fallido para parte %d/%d", i, total
                    )
    finally:
        try:
            conn.quit()
        except Exception:
            pass

    logger.info("[MAIL] Lote enviado: %d/%d parte(s)", enviadas, total)
    return (enviadas, total)
