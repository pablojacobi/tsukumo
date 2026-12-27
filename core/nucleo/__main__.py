"""Arranque: enrolar, revocar, validar la configuración o servir."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import logging
import os
from pathlib import Path
import signal
import sys
from zoneinfo import ZoneInfo

from . import __version__, asistente, idiomas
from .config import check_port, load_config
from .devices import enroll, revoke
from .health import check as check_health
from .redact import install as install_redactor
from .server import CoreServer, assert_host
from .tlsutil import EncryptedKeyError, check_key_mode, key_without_certificate, load_pair


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv if argv is not None else sys.argv[1:])
    try:
        if args.check and (args.enroll is not None or args.revoke is not None):
            raise ValueError("--check no se combina con --enroll ni --revoke")
        if args.health and (args.check or args.enroll is not None or args.revoke is not None):
            raise ValueError("--health no se combina con --check, --enroll ni --revoke")
        if args.enroll is not None:
            if not args.data:
                raise ValueError("falta --data")
            token = enroll(Path(args.data), args.enroll, args.role)
            sys.stdout.write(f"token={token}\nname={args.enroll.strip()}\n")
            return 0
        if args.revoke is not None:
            if not args.data:
                raise ValueError("falta --data")
            revoke(Path(args.data), args.revoke)
            sys.stdout.write(f"revoked={args.revoke.strip()}\n")
            return 0
        if not args.config:
            raise ValueError("falta --config")
        config = load_config(Path(args.config))
        host = config.host if args.host is None else args.host
        if args.host is True:
            raise ValueError("no se escucha en todas las interfaces; pasa una sola dirección con --host")
        assert_host(str(host))
        updates: dict[str, object] = {"host": str(host)}
        if args.port is not None:
            updates["port"] = args.port
        if args.heartbeat_ms is not None:
            updates["heartbeat_ms"] = args.heartbeat_ms
        if args.health:
            version = check_health(replace(config, **updates))
            sys.stdout.write(f"salud correcta (version: {version})\n")
            return 0
        if args.check:
            _check_timezone(config.timezone)
            check_port(updates.get("port", config.port))
            _check_data_dir(config.data_dir)
            idiomas.usar(config.idioma)
            sys.stdout.write(f"configuración válida (idioma: {config.idioma})\n")
            return 0
        idiomas.usar(config.idioma)  # antes de atender: después no cambia
        asistente.usar(config.asistente)
        asyncio.run(_serve(replace(config, **updates)))
        return 0
    except Exception as exc:
        message = str(exc).strip() or exc.__class__.__name__
        sys.stderr.write(f"{message}\n")
        return 1


def _check_timezone(name: str) -> None:
    # Al servir, la zona la valida el presupuesto al construirse; --check no lo construye.
    try:
        ZoneInfo(name)
    except Exception as exc:
        raise ValueError("budget.timezone no es una zona horaria") from exc


def _check_data_dir(data_dir: Path) -> None:
    # Lo que el arranque crearía o exigiría, mirado sin escribir.
    existing = data_dir
    while not os.path.lexists(existing) and existing != existing.parent:
        existing = existing.parent
    if not existing.is_dir():
        raise ValueError("server.data_dir no es un directorio")
    if not os.access(existing, os.W_OK | os.X_OK):
        raise ValueError("server.data_dir no se puede escribir")
    cert_path, key_path = data_dir / "cert.pem", data_dir / "key.pem"
    for path in (cert_path, key_path):
        if path.is_dir():
            raise ValueError(f"server.data_dir: {path.name} es una carpeta")
    if cert_path.is_file() and key_path.is_file():
        check_key_mode(key_path)
        try:
            load_pair(cert_path, key_path)
        except EncryptedKeyError:
            raise
        except (OSError, ValueError) as exc:
            raise ValueError("cert.pem y key.pem de server.data_dir no se pueden cargar como par") from exc
    else:
        key_without_certificate(cert_path, key_path)


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="nucleo")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--enroll", nargs="?", const="", default=None)
    parser.add_argument("--revoke", nargs="?", const="", default=None)
    parser.add_argument("--data")
    parser.add_argument("--role", default="tablet")
    parser.add_argument("--config")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--host", nargs="?", const=True, default=None)
    parser.add_argument("--port", type=int)
    parser.add_argument("--heartbeat-ms", type=int, dest="heartbeat_ms")
    return parser.parse_args(argv)


def _configure_logging(secrets: list[str] | None = None) -> None:
    """Antes de loguear, el redactor; después, INFO visible en docker logs."""
    install_redactor([secret for secret in (secrets or []) if isinstance(secret, str)])
    logger = logging.getLogger("nucleo")
    logger.setLevel(logging.INFO)
    if not any(getattr(handler, "_nucleo", False) for handler in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        handler._nucleo = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.propagate = False


def _config_secrets(config) -> list[str]:
    return [
        secret
        for secret in (config.voz.key, config.ha_token)
        if secret
    ]


async def _serve(config) -> None:
    _configure_logging(_config_secrets(config))
    server = CoreServer(config)
    await server.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for caught in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(caught, stop.set)
        except NotImplementedError:
            pass
    try:
        await stop.wait()
    finally:
        await server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
