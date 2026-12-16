import math
import re
from pathlib import Path

_DISALLOWED_RAW_TOKENS = ("/", "\\", "\x00", "..")


def sanitizar_nombre(nombre: str) -> str:
    """
    Sanitiza y valida el nombre de una subestación para usarlo como nombre de archivo.

    Rechaza valores vacíos, nulos, rutas absolutas, separadores de ruta y segmentos
    de recorrido de directorios ('.' o '..').
    """
    if nombre is None or (isinstance(nombre, float) and math.isnan(nombre)):
        raise ValueError("El nombre de la subestación no puede ser nulo.")

    raw = str(nombre)
    raw_stripped = raw.strip()

    if not raw_stripped or raw_stripped in {".", ".."}:
        raise ValueError(f"Nombre de subestación inválido: {nombre!r}")

    if Path(raw_stripped).is_absolute() or any(
        token in raw for token in _DISALLOWED_RAW_TOKENS
    ):
        raise ValueError(
            f"Nombre de subestación contiene caracteres o rutas no permitidas: {nombre!r}"
        )

    safe_name = re.sub(r"[^\w\s-]", "", raw).strip()
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError(
            f"El nombre de subestación sanitizado está vacío o es inválido: {nombre!r}"
        )

    return safe_name


def resolver_ruta_subestacion(base_dir: Path, nombre: str, suffix: str = "") -> Path:
    """
    Resuelve de forma segura la ruta de un archivo de subestación dentro de `base_dir`.

    Verifica que el archivo resultante sea un hijo directo contenido estrictamente
    dentro de `base_dir.resolve()`, lanzando ValueError en caso contrario.
    """
    if not isinstance(suffix, str) or any(
        token in suffix for token in _DISALLOWED_RAW_TOKENS
    ):
        raise ValueError(f"Sufijo de archivo inválido: {suffix!r}")

    safe_name = sanitizar_nombre(nombre)
    base_resolved = Path(base_dir).resolve()
    filename = f"{safe_name}{suffix}"
    candidate = (base_resolved / filename).resolve()

    if not candidate.is_relative_to(base_resolved) or candidate.parent != base_resolved:
        raise ValueError(
            f"La ruta resuelta '{candidate}' escapa del directorio base '{base_resolved}'."
        )

    return candidate
