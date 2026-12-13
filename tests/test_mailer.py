# Procedencia: copia literal de maketator_web/tests/test_mailer.py (commit 48e245f, 2026-12).
"""Tests de utils/mailer.py — sin acceso a red ni a la BD."""

import smtplib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from utils import mailer


# ── Helpers ───────────────────────────────────────────────────────────────────

def _smtp_env(monkeypatch):
    """Configura variables SMTP válidas en el entorno."""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "user@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "s3cr3t")


def _fake_smtp_clase(instancias: list):
    """Devuelve una clase FakeSMTP que registra llamadas y almacena mensajes enviados."""
    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            self.llamadas: list = []
            self.mensajes: list = []
            instancias.append(self)

        def starttls(self):
            self.llamadas.append("starttls")

        def login(self, *args):
            self.llamadas.append("login")

        def send_message(self, msg):
            self.llamadas.append("send_message")
            self.mensajes.append(msg)

        def quit(self):
            self.llamadas.append("quit")

    return FakeSMTP


# ── _config_smtp ──────────────────────────────────────────────────────────────

def test_config_smtp_devuelve_none_si_faltan_variables(monkeypatch):
    """Sin variables de entorno SMTP → None."""
    for var in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_APP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    assert mailer._config_smtp() is None


def test_config_smtp_devuelve_dict_completo(monkeypatch):
    """Con las cuatro variables bien formadas → dict con port como int."""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "user@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "s3cr3t")
    cfg = mailer._config_smtp()
    assert cfg is not None
    assert cfg["host"] == "smtp.example.com"
    assert cfg["port"] == 587
    assert isinstance(cfg["port"], int)
    assert cfg["user"] == "user@example.com"
    assert cfg["password"] == "s3cr3t"


def test_config_smtp_devuelve_none_si_port_no_es_entero(monkeypatch):
    """SMTP_PORT no numérico → None."""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "no-un-numero")
    monkeypatch.setenv("SMTP_USER", "u@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "p")
    assert mailer._config_smtp() is None


# ── resolver_tokens ───────────────────────────────────────────────────────────

def test_resolver_tokens_sustituye_lote_y_fecha():
    """Reemplaza {lote} y {fecha}; deja intactas otras llaves incluyendo {parte}."""
    resultado = mailer.resolver_tokens(
        "Lote {lote} del {fecha} — {otro_campo} parte {parte}", "MiLote", "2026-07-30"
    )
    assert resultado == "Lote MiLote del 2026-07-30 — {otro_campo} parte {parte}"
    assert "{parte}" in resultado


# ── resolver_parte ────────────────────────────────────────────────────────────

def test_resolver_parte_token_presente_con_varias_partes():
    """{parte} en el texto → sustituido por (2/3) cuando total=3."""
    resultado = mailer.resolver_parte("Informe {parte} listo", 2, 3)
    assert resultado == "Informe (2/3) listo"


def test_resolver_parte_token_presente_total_uno():
    """{parte} en el texto con total=1 → token borrado sin espacios dobles."""
    resultado = mailer.resolver_parte("Informe {parte} listo", 1, 1)
    assert resultado == "Informe listo"
    assert "  " not in resultado


def test_resolver_parte_sin_token_anexar_true():
    """Sin {parte} y anexar=True con total=2 → contador añadido al final."""
    resultado = mailer.resolver_parte("Informe mensual", 1, 2, anexar=True)
    assert resultado == "Informe mensual (1/2)"


def test_resolver_parte_sin_token_anexar_false():
    """Sin {parte} y anexar=False → texto devuelto sin cambios."""
    resultado = mailer.resolver_parte("Informe mensual", 1, 2, anexar=False)
    assert resultado == "Informe mensual"


# ── _construir_mensaje ────────────────────────────────────────────────────────

def test_construir_mensaje_subject_correcto(monkeypatch):
    """_construir_mensaje devuelve EmailMessage con Subject y To correctos."""
    _smtp_env(monkeypatch)
    msg = mailer._construir_mensaje(["dest@example.com"], "Asunto prueba", "Cuerpo")
    assert msg["Subject"] == "Asunto prueba"
    assert msg["To"] == "dest@example.com"


def test_construir_mensaje_adjunto_pdf(monkeypatch, tmp_path):
    """Con un PDF de prueba, el adjunto tiene filename correcto y content-type application/pdf."""
    _smtp_env(monkeypatch)
    pdf = tmp_path / "informe.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake content")
    msg = mailer._construir_mensaje(["dest@example.com"], "A", "B", [pdf])
    adjuntos = [p for p in msg.walk() if p.get_content_disposition() == "attachment"]
    assert len(adjuntos) == 1
    assert adjuntos[0].get_filename() == "informe.pdf"
    assert adjuntos[0].get_content_type() == "application/pdf"


# ── enviar ────────────────────────────────────────────────────────────────────

def test_enviar_devuelve_false_sin_smtp_configurado(monkeypatch):
    """Sin variables SMTP → False, sin lanzar excepción."""
    for var in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_APP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    result = mailer.enviar(["dest@example.com"], "Asunto", "Cuerpo")
    assert result is False


def test_enviar_con_smtp_mock_devuelve_true(monkeypatch):
    """Con SMTP mockeado → devuelve True y se invocaron starttls, login y send_message."""
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USER", "user@example.com")
    monkeypatch.setenv("SMTP_APP_PASSWORD", "s3cr3t")

    instancias: list = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            self.llamadas: list = []
            instancias.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self):
            self.llamadas.append("starttls")

        def login(self, *args):
            self.llamadas.append("login")

        def send_message(self, *args):
            self.llamadas.append("send_message")

        def quit(self):
            self.llamadas.append("quit")

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    result = mailer.enviar(["dest@example.com"], "Asunto", "Cuerpo")

    assert result is True
    assert len(instancias) == 1
    smtp = instancias[0]
    assert "starttls" in smtp.llamadas
    assert "login" in smtp.llamadas
    assert "send_message" in smtp.llamadas


# ── enviar_lote ───────────────────────────────────────────────────────────────

def test_enviar_lote_tres_partes(monkeypatch, tmp_path):
    """3 partes → (3, 3), una sola instancia SMTP, un login, tres send_message."""
    _smtp_env(monkeypatch)
    instancias: list = []
    monkeypatch.setattr(smtplib, "SMTP", _fake_smtp_clase(instancias))

    pdfs = [tmp_path / f"parte_{i}.pdf" for i in range(3)]
    for p in pdfs:
        p.write_bytes(b"%PDF-1.4 " + b"x" * 100)

    enviadas, total = mailer.enviar_lote(
        ["dest@example.com"], "Asunto {parte}", "Cuerpo", [str(p) for p in pdfs]
    )

    assert (enviadas, total) == (3, 3)
    assert len(instancias) == 1
    smtp = instancias[0]
    assert smtp.llamadas.count("login") == 1
    assert smtp.llamadas.count("send_message") == 3


def test_enviar_lote_parte_supera_limite(monkeypatch, tmp_path):
    """Parte que supera el límite se envía sin adjunto; cuerpo contiene la ruta."""
    _smtp_env(monkeypatch)
    instancias: list = []
    monkeypatch.setattr(smtplib, "SMTP", _fake_smtp_clase(instancias))

    # PDF de 5 KB para que el mensaje con adjunto supere el límite artificialmente bajo
    pdf = tmp_path / "grande.pdf"
    pdf.write_bytes(b"%PDF-1.4 " + b"x" * 5000)

    # Límite entre el mensaje sin adjunto (~500 bytes) y el mensaje con adjunto (~7 KB)
    monkeypatch.setattr(mailer, "LIMITE_MENSAJE_BYTES", 2000)

    enviadas, total = mailer.enviar_lote(
        ["dest@example.com"], "Asunto", "Cuerpo", [str(pdf)]
    )

    assert total == 1
    assert enviadas == 1
    smtp = instancias[0]
    assert smtp.llamadas.count("send_message") == 1
    cuerpo_recibido = smtp.mensajes[0].get_body(preferencelist=("plain",)).get_content()
    assert str(pdf) in cuerpo_recibido


def test_enviar_lote_sin_partes_con_ruta_aviso(monkeypatch):
    """Sin partes válidas → (1, 1) y ruta_aviso aparece en el cuerpo del correo."""
    _smtp_env(monkeypatch)
    instancias: list = []
    monkeypatch.setattr(smtplib, "SMTP", _fake_smtp_clase(instancias))

    enviadas, total = mailer.enviar_lote(
        ["dest@example.com"],
        "Asunto",
        "Cuerpo",
        [],
        ruta_aviso="/output/lote/",
    )

    assert (enviadas, total) == (1, 1)
    smtp = instancias[0]
    assert smtp.llamadas.count("send_message") == 1
    cuerpo_recibido = smtp.mensajes[0].get_body(preferencelist=("plain",)).get_content()
    assert "/output/lote/" in cuerpo_recibido


def test_enviar_lote_demasiadas_partes(monkeypatch, tmp_path):
    """MAX_PARTES+1 partes → (1, 1), un solo correo sin adjunto con el directorio."""
    _smtp_env(monkeypatch)
    monkeypatch.setattr(mailer, "MAX_PARTES", 2)
    instancias: list = []
    monkeypatch.setattr(smtplib, "SMTP", _fake_smtp_clase(instancias))

    pdfs = [tmp_path / f"p{i}.pdf" for i in range(3)]
    for p in pdfs:
        p.write_bytes(b"%PDF-1.4 x")

    enviadas, total = mailer.enviar_lote(
        ["dest@example.com"], "Asunto", "Cuerpo", [str(p) for p in pdfs]
    )

    assert (enviadas, total) == (1, 1)
    smtp = instancias[0]
    assert smtp.llamadas.count("send_message") == 1
    cuerpo_recibido = smtp.mensajes[0].get_body(preferencelist=("plain",)).get_content()
    assert str(tmp_path) in cuerpo_recibido


def test_enviar_lote_reintento_exitoso(monkeypatch, tmp_path):
    """Primer send_message falla; reintento con nueva conexión tiene éxito → (1, 1)."""
    _smtp_env(monkeypatch)
    monkeypatch.setattr(mailer.time, "sleep", lambda x: None)

    envios: list = []

    class FakeSMTPConFallo:
        instancias: list = []

        def __init__(self, *args, **kwargs):
            self.llamadas: list = []
            FakeSMTPConFallo.instancias.append(self)

        def starttls(self):
            self.llamadas.append("starttls")

        def login(self, *args):
            self.llamadas.append("login")

        def send_message(self, msg):
            envios.append(len(envios))
            if len(envios) == 1:
                raise smtplib.SMTPException("fallo simulado")
            self.llamadas.append("send_message")

        def quit(self):
            self.llamadas.append("quit")

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTPConFallo)

    pdf = tmp_path / "parte.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")

    enviadas, total = mailer.enviar_lote(
        ["dest@example.com"], "Asunto", "Cuerpo", [str(pdf)]
    )

    assert (enviadas, total) == (1, 1)
    assert len(FakeSMTPConFallo.instancias) == 2


def test_enviar_lote_asunto_sin_token_dos_partes(monkeypatch, tmp_path):
    """Asunto sin {parte} y 2 partes → subjects terminan en '(1/2)' y '(2/2)'."""
    _smtp_env(monkeypatch)
    instancias: list = []
    monkeypatch.setattr(smtplib, "SMTP", _fake_smtp_clase(instancias))

    pdfs = [tmp_path / f"p{i}.pdf" for i in range(2)]
    for p in pdfs:
        p.write_bytes(b"%PDF-1.4 x")

    mailer.enviar_lote(
        ["dest@example.com"], "Informe mensual", "Cuerpo", [str(p) for p in pdfs]
    )

    smtp = instancias[0]
    assert len(smtp.mensajes) == 2
    assert smtp.mensajes[0]["Subject"].endswith("(1/2)")
    assert smtp.mensajes[1]["Subject"].endswith("(2/2)")
