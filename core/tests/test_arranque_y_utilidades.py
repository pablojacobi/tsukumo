"""Cobertura de arranque, dispositivos, configuración, fsutil, tls y redacción."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import runpy
import stat
import sys
from decimal import Decimal
from types import SimpleNamespace

import pytest
from cryptography import x509

from nucleo import __main__ as arranque
from nucleo import __version__
from nucleo import config as config_mod
from nucleo import gemini_live, live, tablas
from nucleo import redact
from nucleo.config import ConfigError, load_config
from nucleo.devices import (
    device_entry_for_header,
    enroll,
    load_devices,
    revoke,
    save_devices,
    token_enrolled,
)
from nucleo.fsutil import write_private
from nucleo.tlsutil import load_or_create

from test_core import start_core


def test_version_sin_configuracion(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as salida:
        arranque.main(["--version"])
    assert salida.value.code == 0
    assert capsys.readouterr() == (f"nucleo {__version__}\n", "")
    assert not list(tmp_path.iterdir())


def _hex_token(value: int) -> str:
    return f"{value:064x}"


def _digest(token: str) -> str:
    return hashlib.sha256(bytes.fromhex(token)).hexdigest()


# --- __main__.py -----------------------------------------------------------


def test_enroll_imprime_token_y_nombre(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = arranque.main(["--enroll", "tablet-sala", "--data", str(tmp_path)])
    salida = capsys.readouterr().out
    assert code == 0
    assert salida.startswith("token=")
    assert "name=tablet-sala" in salida
    guardados = load_devices(tmp_path)
    assert [d["name"] for d in guardados] == ["tablet-sala"]


def test_enroll_sin_data_falla(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert arranque.main(["--enroll", "tablet-sala"]) == 1
    assert "falta --data" in capsys.readouterr().err


def test_revoke_quita_el_dispositivo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    enroll(tmp_path, "tablet-sala")
    code = arranque.main(["--revoke", "tablet-sala", "--data", str(tmp_path)])
    assert code == 0
    assert "revoked=tablet-sala" in capsys.readouterr().out
    assert load_devices(tmp_path) == []


def test_revoke_sin_data_falla(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert arranque.main(["--revoke", "tablet-sala"]) == 1
    assert "falta --data" in capsys.readouterr().err


def test_enroll_y_revoke_por_cli_no_esquivan_el_freno_de_migracion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vieja = tmp_path / "jarvis-core"
    vieja.mkdir()
    nueva = tmp_path / "nucleo"

    assert arranque.main(["--enroll", "tablet-sala", "--data", str(nueva)]) == 1
    err = capsys.readouterr().err
    assert str(vieja) in err and str(nueva) in err
    assert not nueva.exists()

    nueva.mkdir()
    (nueva / "devices.json").write_text(
        '{"devices": [{"name": "tablet-sala", "token_sha256": "00", "role": "tablet"}]}\n',
        encoding="utf-8",
    )
    assert arranque.main(["--revoke", "tablet-sala", "--data", str(nueva)]) == 1
    err = capsys.readouterr().err
    assert str(vieja) in err and str(nueva) in err
    assert [d["name"] for d in load_devices(nueva)] == ["tablet-sala"]


def test_revoke_con_solo_la_carpeta_vieja_no_dice_no_existe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vieja = tmp_path / "jarvis-core"
    vieja.mkdir()
    (vieja / "devices.json").write_text(
        '{"devices": [{"name": "tablet-sala", "token_sha256": "00", "role": "tablet"}]}\n',
        encoding="utf-8",
    )
    nueva = tmp_path / "nucleo"

    assert arranque.main(["--revoke", "tablet-sala", "--data", str(nueva)]) == 1
    err = capsys.readouterr().err
    assert str(vieja) in err and str(nueva) in err
    assert "no existe" not in err
    assert not nueva.exists()


def test_revoke_y_enroll_con_ambas_carpetas_frenan_aunque_el_aparato_exista(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    vieja = tmp_path / "jarvis-core"
    vieja.mkdir()
    nueva = tmp_path / "nucleo"
    nueva.mkdir()
    (nueva / "devices.json").write_text(
        '{"devices": [{"name": "tablet-sala", "token_sha256": "00", "role": "tablet"}]}\n',
        encoding="utf-8",
    )

    assert arranque.main(["--revoke", "tablet-sala", "--data", str(nueva)]) == 1
    err = capsys.readouterr().err
    assert str(vieja) in err and str(nueva) in err
    assert "no existe" not in err
    assert [d["name"] for d in load_devices(nueva)] == ["tablet-sala"]

    assert arranque.main(["--enroll", "tablet-sala", "--data", str(nueva)]) == 1
    err = capsys.readouterr().err
    assert str(vieja) in err and str(nueva) in err
    assert "ya existe" not in err


def test_revoke_sin_carpeta_vieja_ni_nueva_sigue_diciendo_no_existe(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nueva = tmp_path / "nucleo"

    assert arranque.main(["--revoke", "tablet-sala", "--data", str(nueva)]) == 1
    assert "no existe tablet-sala" in capsys.readouterr().err
    assert not nueva.exists()


def test_load_or_create_no_crea_la_carpeta_nueva_junto_a_la_vieja(tmp_path: Path) -> None:
    vieja = tmp_path / "jarvis-core"
    vieja.mkdir()
    nueva = tmp_path / "nucleo"

    with pytest.raises(ValueError) as caught:
        load_or_create(nueva, "127.0.0.1")

    assert str(vieja) in str(caught.value)
    assert str(nueva) in str(caught.value)
    assert not nueva.exists()


def test_sin_config_falla(capsys: pytest.CaptureFixture[str]) -> None:
    assert arranque.main([]) == 1
    assert "falta --config" in capsys.readouterr().err


def test_host_sin_valor_falla(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _configurar(tmp_path)
    assert arranque.main(["--config", str(path), "--host"]) == 1
    assert "una sola dirección" in capsys.readouterr().err


def test_main_sirve_sin_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _configurar(tmp_path)
    capturado: dict[str, object] = {}

    async def falso_serve(config) -> None:
        capturado["config"] = config

    monkeypatch.setattr(arranque, "_serve", falso_serve)
    assert arranque.main(["--config", str(path)]) == 0
    config = capturado["config"]
    assert config.host == "127.0.0.1"
    assert config.port == 0
    assert config.heartbeat_ms == 1000


def test_main_sirve_con_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _configurar(tmp_path)
    capturado: dict[str, object] = {}

    async def falso_serve(config) -> None:
        capturado["config"] = config

    monkeypatch.setattr(arranque, "_serve", falso_serve)
    codigo = arranque.main(
        ["--config", str(path), "--host", "127.0.0.2", "--port", "8080", "--heartbeat-ms", "500"]
    )
    assert codigo == 0
    config = capturado["config"]
    assert config.host == "127.0.0.2"
    assert config.port == 8080
    assert config.heartbeat_ms == 500


def test_main_mapea_error_de_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert arranque.main(["--config", str(tmp_path / "no-existe.toml")]) == 1
    assert "configuración" in capsys.readouterr().err


def test_configure_logging_instala_un_solo_handler() -> None:
    logger = logging.getLogger("nucleo")
    nivel_previo = logger.level
    propaga_previo = logger.propagate
    handlers_previos = list(logger.handlers)
    try:
        arranque._configure_logging(["secreto-largo-1"])
        propios = [h for h in logger.handlers if getattr(h, "_nucleo", False)]
        arranque._configure_logging(["secreto-largo-1"])
        assert len(propios) == 1
        assert logger.level == logging.INFO
        assert logger.propagate is False
        assert redact._secrets == ["secreto-largo-1"]
    finally:
        logger.handlers[:] = handlers_previos
        logger.setLevel(nivel_previo)
        logger.propagate = propaga_previo


def test_config_secrets_omite_vacios() -> None:
    config = SimpleNamespace(voz=SimpleNamespace(key="uno"), ha_token="dos")
    assert arranque._config_secrets(config) == ["uno", "dos"]


async def test_serve_arranca_y_para(monkeypatch: pytest.MonkeyPatch) -> None:
    iniciados: list[object] = []
    parados: list[object] = []

    class Servidor:
        def __init__(self, config) -> None:
            self.config = config

        async def start(self) -> None:
            iniciados.append(self.config)

        async def stop(self) -> None:
            parados.append(self.config)

    class Evento:
        def set(self) -> None:
            pass

        async def wait(self) -> None:
            return

    class Bucle:
        def add_signal_handler(self, senal, callback) -> None:
            pass

    monkeypatch.setattr(arranque, "CoreServer", Servidor)
    monkeypatch.setattr(arranque, "_configure_logging", lambda secretos: None)
    monkeypatch.setattr(arranque, "_config_secrets", lambda config: [])
    monkeypatch.setattr(arranque.asyncio, "Event", lambda: Evento())
    monkeypatch.setattr(arranque.asyncio, "get_running_loop", lambda: Bucle())
    config = SimpleNamespace()
    await arranque._serve(config)
    assert iniciados == [config]
    assert parados == [config]


async def test_serve_tolera_senales_no_soportadas(monkeypatch: pytest.MonkeyPatch) -> None:
    parados: list[bool] = []

    class Servidor:
        def __init__(self, config) -> None:
            pass

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            parados.append(True)

    class Evento:
        def set(self) -> None:
            pass

        async def wait(self) -> None:
            return

    class Bucle:
        def add_signal_handler(self, senal, callback) -> None:
            raise NotImplementedError

    monkeypatch.setattr(arranque, "CoreServer", Servidor)
    monkeypatch.setattr(arranque, "_configure_logging", lambda secretos: None)
    monkeypatch.setattr(arranque, "_config_secrets", lambda config: [])
    monkeypatch.setattr(arranque.asyncio, "Event", lambda: Evento())
    monkeypatch.setattr(arranque.asyncio, "get_running_loop", lambda: Bucle())
    await arranque._serve(SimpleNamespace())
    assert parados == [True]


def test_modulo_como_script_devuelve_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["nucleo"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("nucleo", run_name="__main__")
    assert exc.value.code == 1


# --- devices.py ------------------------------------------------------------


def test_enroll_no_repite_nombre(tmp_path: Path) -> None:
    enroll(tmp_path, "sala")
    with pytest.raises(ValueError, match="ya existe"):
        enroll(tmp_path, "  sala  ")


def test_enroll_rechaza_rol_desconocido(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="rol desconocido"):
        enroll(tmp_path, "sala", role="televisor")


def test_enroll_guarda_rol_puente(tmp_path: Path) -> None:
    enroll(tmp_path, "puente", role="puente")
    assert load_devices(tmp_path)[0]["role"] == "puente"


def test_revoke_falla_si_no_existe(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no existe"):
        revoke(tmp_path, "nadie")


def test_name_rechaza_no_texto_vacio_y_saltos(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        enroll(tmp_path, 5)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        enroll(tmp_path, "   ")
    with pytest.raises(ValueError):
        enroll(tmp_path, "a\nb")


def test_load_devices_sin_archivo_es_vacio(tmp_path: Path) -> None:
    assert load_devices(tmp_path) == []


def test_load_devices_rechaza_json_sin_lista(tmp_path: Path) -> None:
    (tmp_path / "devices.json").write_text('{"devices": 5}')
    with pytest.raises(ValueError, match="inválido"):
        load_devices(tmp_path)


def test_load_devices_salta_entradas_rotas_y_normaliza_rol(tmp_path: Path) -> None:
    (tmp_path / "devices.json").write_text(
        json.dumps(
            {
                "devices": [
                    "cadena",
                    {"name": "sin-rol", "token_sha256": "aa"},
                    {"name": "rol-raro", "token_sha256": "bb", "role": 5},
                    {"token_sha256": "cc"},
                    {"name": "sin-digesto", "token_sha256": 7},
                ]
            }
        )
    )
    limpios = load_devices(tmp_path)
    assert [d["name"] for d in limpios] == ["sin-rol", "rol-raro"]
    assert limpios[0]["role"] == "tablet"
    assert limpios[1]["role"] == ""


def test_device_entry_for_header_rechaza_encabezados_invalidos() -> None:
    assert device_entry_for_header(None, []) is None
    assert device_entry_for_header("Basic abc", []) is None
    assert device_entry_for_header("Bearer " + "0" * 63, []) is None
    assert device_entry_for_header("Bearer " + "z" * 64, []) is None


def test_device_entry_for_header_ignora_digestos_rotos_y_encuentra_el_bueno() -> None:
    token = _hex_token(1)
    bueno = {"name": "sala", "token_sha256": _digest(token), "role": "tablet"}
    devices = [
        {"name": "roto", "token_sha256": "zz", "role": "tablet"},
        {"name": "corto", "token_sha256": "00" * 31, "role": "tablet"},
        bueno,
    ]
    assert device_entry_for_header("Bearer " + token, devices) is bueno
    assert device_entry_for_header("Bearer " + _hex_token(2), devices) is None


def test_device_entry_for_header_distingue_largo_y_digesto() -> None:
    token = _hex_token(4)
    bueno = {"name": "sala", "token_sha256": _digest(token), "role": "tablet"}
    devices = [
        {"name": "roto", "token_sha256": "nohex", "role": "tablet"},
        {"name": "corto", "token_sha256": "00" * 31, "role": "tablet"},
        bueno,
    ]
    assert device_entry_for_header("Bearer " + token, devices) is bueno
    assert device_entry_for_header("Bearer " + _hex_token(5), devices) is None
    assert device_entry_for_header(None, devices) is None


def test_token_enrolled_valida_forma_y_digesto(tmp_path: Path) -> None:
    token = _hex_token(6)
    save_devices(tmp_path, [{"name": "sala", "token_sha256": _digest(token), "role": "tablet"}])
    assert token_enrolled(tmp_path, _digest(token)) is True
    assert token_enrolled(tmp_path, 5) is False  # type: ignore[arg-type]
    assert token_enrolled(tmp_path, "") is False
    assert token_enrolled(tmp_path, "00" * 31) is False
    assert token_enrolled(tmp_path, "z" * 64) is False
    assert token_enrolled(tmp_path, _hex_token(7)) is False


def test_token_enrolled_rechaza_texto_de_64_con_espacios(tmp_path: Path) -> None:
    assert token_enrolled(tmp_path, "00" * 30 + "    ") is False


def test_token_enrolled_ignora_digesto_guardado_roto(tmp_path: Path) -> None:
    save_devices(
        tmp_path,
        [
            {"name": "roto", "token_sha256": "nohex", "role": "tablet"},
            {"name": "corto", "token_sha256": "00" * 16, "role": "tablet"},
        ],
    )
    assert token_enrolled(tmp_path, _hex_token(8)) is False


# --- fsutil.py -------------------------------------------------------------


def test_write_private_crea_archivo_0600(tmp_path: Path) -> None:
    destino = tmp_path / "sub" / "archivo.bin"
    write_private(destino, b"hola")
    assert destino.read_bytes() == b"hola"
    assert stat.S_IMODE(destino.stat().st_mode) == 0o600


def test_write_private_limpia_temporal_si_falla(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destino = tmp_path / "archivo.bin"

    def falla(src, dst) -> None:
        raise OSError("no se puede reemplazar")

    monkeypatch.setattr(os, "replace", falla)
    with pytest.raises(OSError, match="no se puede reemplazar"):
        write_private(destino, b"x")
    assert not (tmp_path / "archivo.bin.tmp").exists()
    assert not destino.exists()


def test_write_private_tolera_no_poder_borrar_temporal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    destino = tmp_path / "archivo.bin"

    def falla(src, dst) -> None:
        raise OSError("reemplazo roto")

    def unlink_falla(path) -> None:
        raise OSError("borrado roto")

    monkeypatch.setattr(os, "replace", falla)
    monkeypatch.setattr(os, "unlink", unlink_falla)
    with pytest.raises(OSError, match="reemplazo roto"):
        write_private(destino, b"x")


def test_write_private_funciona_sin_o_nofollow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    destino = tmp_path / "archivo.bin"
    write_private(destino, b"y")
    assert destino.read_bytes() == b"y"


# --- tlsutil.py ------------------------------------------------------------


def test_certificado_para_nombre_usa_dns(tmp_path: Path) -> None:
    cert_path, key_path = load_or_create(tmp_path, "localhost")
    certificado = x509.load_pem_x509_certificate(cert_path.read_bytes())
    san = certificado.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["localhost"]
    assert stat.S_IMODE(key_path.stat().st_mode) in (0o600, 0o400)


def test_certificado_existente_se_reutiliza(tmp_path: Path) -> None:
    primero = load_or_create(tmp_path, "127.0.0.1")
    segundo = load_or_create(tmp_path, "127.0.0.1")
    assert primero == segundo


def test_certificado_existente_con_clave_abierta_se_rechaza(tmp_path: Path) -> None:
    _cert_path, key_path = load_or_create(tmp_path, "127.0.0.1")
    key_path.chmod(0o644)
    with pytest.raises(ValueError, match="0600 o 0400"):
        load_or_create(tmp_path, "127.0.0.1")


# --- redact.py -------------------------------------------------------------


def test_scrub_no_toca_valores_sin_secreto() -> None:
    redact.install([])
    marcador = object()
    assert redact._scrub(marcador) is marcador


def test_scrub_convierte_objetos_con_secreto() -> None:
    redact.install(["secretazo123"])

    class Portador:
        def __str__(self) -> str:
            return "valor secretazo123 final"

    assert redact._scrub(Portador()) == "valor [redacted] final"


def test_factory_limpia_args_en_tupla_y_diccionario() -> None:
    redact.install(["secretazo123"])
    tupla = redact._factory("n", logging.INFO, __file__, 1, "%s", ("secretazo123",), None)
    assert tupla.args == ("[redacted]",)
    dicc = redact._factory("n", logging.INFO, __file__, 1, "%(k)s", ({"k": "secretazo123"},), None)
    assert dicc.args == {"k": "[redacted]"}
    ninguno = redact._factory("n", logging.INFO, __file__, 1, "sin args", None, None)
    assert ninguno.args is None


def test_factory_limpia_exc_info_y_stack_info() -> None:
    redact.install(["secretazo123"])
    try:
        raise ValueError("secretazo123")
    except ValueError:
        info = sys.exc_info()
    registro = redact._factory("n", logging.ERROR, __file__, 1, "boom", (), info)
    assert registro.exc_info is None
    assert "secretazo123" not in registro.exc_text
    assert "[redacted]" in registro.exc_text
    pila = redact._factory("n", logging.INFO, __file__, 1, "msg", (), None, None, "pila secretazo123")
    assert "secretazo123" not in pila.stack_info
    assert "[redacted]" in pila.stack_info


def test_install_filtra_secretos_cortos_y_no_texto() -> None:
    redact.install(["corto", "suficientemente_largo", 123])
    assert redact._secrets == ["suficientemente_largo"]
    for nombre in ("aiohttp", "aiohttp.web", "aiohttp.access"):
        assert logging.getLogger(nombre).level == logging.CRITICAL


# --- config.py: carga y helpers -------------------------------------------


def _secreto(path: Path, texto: str) -> Path:
    path.write_text(texto + "\n")
    path.chmod(0o600)
    return path


def _texto_base(tmp_path: Path) -> str:
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    secretos = tmp_path / "secrets"
    secretos.mkdir(exist_ok=True)
    gemini = _secreto(secretos / "gemini_key", "GE-secreto-largo")
    ha = _secreto(secretos / "ha_token", "HA-secreto-largo")
    return f"""
[server]
host = "127.0.0.1"
port = 0
data_dir = {str(data)!r}
heartbeat_ms = 1000

[gemini]
key_file = {str(gemini)!r}
base_url = "http://127.0.0.1:9"
model = "gemini-live-1"
voice = "Fola"
language = "es-MX"
max_seconds = 120

[home_assistant]
url = "http://127.0.0.1:9"
token_file = {str(ha)!r}
control_flag_entity = "input_boolean.asistente_control"
timeout_seconds = 5

[budget]
day_limit_usd = "2"
total_limit_usd = "20"
timezone = "America/Santiago"

[luces]
living = "switch.ejemplo_living"
"""


def _configurar(tmp_path: Path, texto: str | None = None) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(texto if texto is not None else _texto_base(tmp_path))
    return path


def test_config_minima_carga(tmp_path: Path) -> None:
    config = load_config(_configurar(tmp_path))
    assert config.live_provider == "gemini"
    assert config.host == "127.0.0.1"
    assert config.recordatorios_enabled is True
    assert config.encargos_enabled is False


def test_load_config_rechaza_archivo_inexistente(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="no se pudo leer"):
        load_config(tmp_path / "no-existe.toml")


def test_load_config_rechaza_toml_invalido(tmp_path: Path) -> None:
    path = tmp_path / "roto.toml"
    path.write_text("[[[ no es toml")
    with pytest.raises(ConfigError, match="no se pudo leer"):
        load_config(path)


def test_load_config_rechaza_raiz_que_no_es_tabla(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text("")
    monkeypatch.setattr(config_mod.tomllib, "loads", lambda texto: [])
    with pytest.raises(ConfigError, match="no es una tabla"):
        load_config(path)


def test_config_con_recordatorios_y_encargos(tmp_path: Path) -> None:
    texto = _texto_base(tmp_path) + """
[encargos]
enabled = true
por_dia = 4

[recordatorios]
enabled = false
max_activos = 5
texto_max = 100
"""
    config = load_config(_configurar(tmp_path, texto))
    assert config.encargos_enabled is True
    assert config.encargos_por_dia == 4
    assert config.recordatorios_enabled is False
    assert config.recordatorios_max_activos == 5
    assert config.recordatorios_texto_max == 100


def test_dispositivos_rechaza_tablas_mal_formadas(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="tiene que ser una tabla"):
        config_mod._dispositivos(5)
    with pytest.raises(ConfigError, match="no es una tabla"):
        config_mod._dispositivos({"sala": 5})


def test_dispositivos_rechaza_campos_invalidos() -> None:
    base = {"tipo": "interruptor", "entidad": "switch.sala"}
    with pytest.raises(ConfigError, match="descripcion"):
        config_mod._dispositivos({"sala": {**base, "descripcion": 5}})
    with pytest.raises(ConfigError, match="confirmar"):
        config_mod._dispositivos({"sala": {**base, "confirmar": "encender"}})
    with pytest.raises(ConfigError, match="confirmar"):
        config_mod._dispositivos({"sala": {**base, "confirmar": ["encender", 5]}})


def test_dispositivos_rechaza_solo_estado_y_solo_envio_mal() -> None:
    with pytest.raises(ConfigError, match="solo_estado"):
        config_mod._dispositivos(
            {"sala": {"tipo": "interruptor", "entidad": "switch.sala", "solo_estado": "si"}}
        )
    with pytest.raises(ConfigError, match="solo_envio"):
        config_mod._dispositivos(
            {"sala": {"tipo": "clima", "entidad": "climate.sala", "solo_envio": 1}}
        )


def test_dispositivos_acepta_solo_estado_y_solo_envio_validos() -> None:
    configurados = config_mod._dispositivos(
        {
            "riego": {"tipo": "clima", "entidad": "climate.riego", "solo_envio": True},
            "rutina": {"tipo": "automatizacion", "entidad": "automation.rutina", "solo_estado": True},
        }
    )
    assert configurados["riego"].opciones["solo_envio"] is True
    assert configurados["rutina"].opciones["solo_estado"] is True


def test_recordatorios_tabla_y_valores() -> None:
    assert config_mod._recordatorios({}) == {}
    with pytest.raises(ConfigError, match="tiene que ser una tabla"):
        config_mod._recordatorios({"recordatorios": 5})
    with pytest.raises(ConfigError, match="enabled"):
        config_mod._recordatorios({"recordatorios": {"enabled": 1}})
    with pytest.raises(ConfigError, match="max_activos"):
        config_mod._recordatorios({"recordatorios": {"max_activos": 0}})


def test_encargos_tabla_y_valores() -> None:
    assert config_mod._encargos({}) == {}
    with pytest.raises(ConfigError, match="tiene que ser una tabla"):
        config_mod._encargos({"encargos": 5})
    with pytest.raises(ConfigError, match="enabled"):
        config_mod._encargos({"encargos": {"enabled": 1}})
    with pytest.raises(ConfigError, match="por_dia"):
        config_mod._encargos({"encargos": {"por_dia": 0}})
    with pytest.raises(ConfigError, match="por_dia"):
        config_mod._encargos({"encargos": {"por_dia": True}})
    with pytest.raises(ConfigError, match="texto_min"):
        config_mod._encargos({"encargos": {"texto_min": 10, "texto_max": 5}})


def test_provider_y_thinking_validan_entradas() -> None:
    assert config_mod._provider({}) == "gemini"
    assert config_mod._provider({"live": {"provider": "openai"}}) == "openai"
    with pytest.raises(ConfigError, match="live"):
        config_mod._provider({"live": 5})
    with pytest.raises(ConfigError, match="provider"):
        config_mod._provider({"live": {"provider": "otro"}})
    assert gemini_live._thinking({}) == "minimal"
    with pytest.raises(ConfigError, match="thinking_level"):
        gemini_live._thinking({"thinking_level": "turbo"})


def test_service_url_acepta_https_y_loopback() -> None:
    assert config_mod._service_url({"u": "https://jarvis.example/"}, "u", "s") == "https://jarvis.example"
    assert config_mod._service_url({"u": "http://127.0.0.1:9/"}, "u", "s") == "http://127.0.0.1:9"
    with pytest.raises(ConfigError, match="https"):
        config_mod._service_url({"u": "ftp://jarvis.example"}, "u", "s")
    with pytest.raises(ConfigError, match="https"):
        config_mod._service_url({"u": "http://example.com"}, "u", "s")


def test_loopback_reconoce_solo_direcciones_locales() -> None:
    assert tablas._loopback(None) is False
    assert tablas._loopback("localhost") is True
    assert tablas._loopback("127.0.0.1") is True
    assert tablas._loopback("::1") is True
    assert tablas._loopback("example.com") is False
    assert tablas._loopback("fe80::1%eth0") is False


def test_port_valida_rango() -> None:
    assert config_mod._port({"port": 0}) == 0
    with pytest.raises(ConfigError, match="puerto"):
        config_mod._port({"port": 70000})
    with pytest.raises(ConfigError, match="puerto"):
        config_mod._port({"port": True})


def test_money_valida_monto() -> None:
    assert config_mod._money({"m": "2"}, "m", "s") == Decimal("2")
    with pytest.raises(ConfigError, match="monto"):
        config_mod._money({"m": "abc"}, "m", "s")
    with pytest.raises(ConfigError, match="positivo"):
        config_mod._money({"m": "0"}, "m", "s")


def test_string_int_y_bool_validan_tipos() -> None:
    assert config_mod._string({"k": " x "}, "k", "s") == "x"
    with pytest.raises(ConfigError, match="texto"):
        config_mod._string({"k": 5}, "k", "s")
    assert config_mod._int({"k": 5}, "k", "s", minimum=1) == 5
    with pytest.raises(ConfigError, match="entero"):
        config_mod._int({"k": 5}, "k", "s", minimum=10)
    assert tablas._bool({}, "k", "s", default=True) is True
    assert tablas._bool({"k": False}, "k", "s", default=True) is False
    with pytest.raises(ConfigError, match="true o false"):
        tablas._bool({"k": "x"}, "k", "s", default=True)


def test_backoff_valida_lista_de_enteros() -> None:
    assert live._backoff({"attach_backoff_ms": [0, 5]}) == (0, 5)
    with pytest.raises(ConfigError, match="lista"):
        live._backoff({})
    with pytest.raises(ConfigError, match="lista"):
        live._backoff({"attach_backoff_ms": []})
    with pytest.raises(ConfigError, match="enteros"):
        live._backoff({"attach_backoff_ms": [-1]})
    with pytest.raises(ConfigError, match="enteros"):
        live._backoff({"attach_backoff_ms": [True]})


def test_secret_valida_archivo_y_permisos(tmp_path: Path) -> None:
    bueno = _secreto(tmp_path / "bueno", "valor")
    assert config_mod._secret(bueno) == "valor"
    with pytest.raises(ConfigError, match="no se pudo leer"):
        config_mod._secret(tmp_path / "no-existe")
    directorio = tmp_path / "directorio"
    directorio.mkdir()
    with pytest.raises(ConfigError, match="archivo regular"):
        config_mod._secret(directorio)
    abierto = _secreto(tmp_path / "abierto", "valor")
    abierto.chmod(0o644)
    with pytest.raises(ConfigError, match="0600 o 0400"):
        config_mod._secret(abierto)
    vacio = tmp_path / "vacio"
    vacio.write_text("")
    vacio.chmod(0o600)
    with pytest.raises(ConfigError, match="una sola línea"):
        config_mod._secret(vacio)
    multilinea = tmp_path / "multilinea"
    multilinea.write_text("uno\ndos\n")
    multilinea.chmod(0o600)
    with pytest.raises(ConfigError, match="una sola línea"):
        config_mod._secret(multilinea)


def test_secret_mapea_error_de_lectura(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bueno = _secreto(tmp_path / "bueno", "valor")
    real = Path.read_text

    def falla(self, *args, **kwargs):
        if self == bueno:
            raise OSError("sin lectura")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", falla)
    with pytest.raises(ConfigError, match="no se pudo leer"):
        config_mod._secret(bueno)


@pytest.mark.parametrize(("voz", "ha"), [("", "dos"), ("uno", "")])
def test_config_secrets_no_entrega_un_secreto_vacio(voz: str, ha: str) -> None:
    config = SimpleNamespace(voz=SimpleNamespace(key=voz), ha_token=ha)
    assert arranque._config_secrets(config) == [secreto for secreto in (voz, ha) if secreto]


async def test_al_arrancar_el_log_censura_la_clave_de_voz(tmp_path: Path) -> None:
    redact.install([])
    server, _path = await start_core(tmp_path)
    try:
        clave = server.config.voz.key
        registro = logging.getLogger("prueba").makeRecord(
            "prueba", logging.ERROR, __file__, 1, "clave %s", (clave,), None
        )
        assert clave not in registro.getMessage()
    finally:
        await server.stop()
