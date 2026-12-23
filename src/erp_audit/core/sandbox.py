"""Read-only, path-safe access to the data directory."""

from __future__ import annotations

import os
import stat
import unicodedata
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePath
from types import MappingProxyType

from erp_audit.core.errors import FileTooLargeError, SandboxError, UnsupportedFormatError
from erp_audit.core.models import SourceFile, SourceFormat, safe_text

SUPPORTED_SUFFIXES: Mapping[str, SourceFormat] = MappingProxyType(
    {
        ".csv": SourceFormat.CSV,
        ".xml": SourceFormat.XML,
        ".db": SourceFormat.SQLITE,
        ".sqlite": SourceFormat.SQLITE,
        ".sqlite3": SourceFormat.SQLITE,
    }
)
DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024
DATA_DIR_ENV = "ERP_AUDIT_DATA_DIR"

# Control, invisible, lone surrogate and line separator characters.
_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{port}{digit}" for port in ("COM", "LPT") for digit in "0123456789¹²³"}
)


def sample_data_dir() -> Path:
    """Directory of the bundled samples and schema, in a wheel or in the repository."""
    module = Path(__file__).resolve()
    packaged = module.parents[1] / "sample_data"
    return packaged if packaged.is_dir() else module.parents[3] / "data"


def default_data_dir() -> Path:
    """Directory named by the environment variable, or the bundled samples."""
    configured = os.environ.get(DATA_DIR_ENV, "").strip()
    if not configured:
        return sample_data_dir()
    path = Path(configured)
    if not path.is_dir():
        raise SandboxError(
            f"{DATA_DIR_ENV} ortam değişkeni var olan bir klasörü göstermiyor. "
            "Değeri düzeltin veya değişkeni kaldırın."
        )
    return path


def detect_format(path: PurePath) -> SourceFormat:
    """Map the file extension to a format, or raise UnsupportedFormatError."""
    source_format = SUPPORTED_SUFFIXES.get(path.suffix.lower())
    if source_format is None:
        supported = ", ".join(SUPPORTED_SUFFIXES)
        raise UnsupportedFormatError(
            f"Desteklenmeyen dosya türü: '{safe_text(path.name, max_length=80)}'. "
            f"Desteklenen uzantılar: {supported}."
        )
    return source_format


class DataSandbox:
    """Resolves untrusted relative paths to regular files below one root directory."""

    def __init__(self, root: Path, *, max_file_bytes: int = DEFAULT_MAX_FILE_BYTES) -> None:
        try:
            self._root = root.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            raise SandboxError("Veri klasörü bulunamadı veya açılamadı.") from None
        if not self._root.is_dir():
            raise SandboxError("Veri klasörü olarak verilen yol bir klasör değil.")
        self._max_file_bytes = max_file_bytes

    @property
    def root(self) -> Path:
        return self._root

    def resolve(self, relative: str) -> Path:
        """Return the real path of an allowed file, or raise a SandboxError."""
        path, size = self._locate(relative)
        if size > self._max_file_bytes:
            raise FileTooLargeError(
                f"Dosya çok büyük: {_grouped(size)} bayt, sınır {_grouped(self._max_file_bytes)} "
                "bayt. Dosyayı parçalara bölün."
            )
        return path

    def list_files(self) -> list[SourceFile]:
        """List the files that `resolve` accepts, plus those that are only too large."""
        files = []
        for name in self._candidate_names():
            try:
                path, size = self._locate(name)
            except SandboxError:
                continue
            files.append(SourceFile(name=name, format=detect_format(path), size_bytes=size))
        return sorted(files, key=lambda file: file.name)

    def _candidate_names(self) -> Iterator[str]:
        for directory, subdirectories, names in os.walk(self._root):
            current = Path(directory)
            subdirectories[:] = [name for name in subdirectories if _is_walkable(current / name)]
            for name in names:
                yield (current / name).relative_to(self._root).as_posix()

    def _locate(self, relative: str) -> tuple[Path, int]:
        requested = PurePath(*_safe_components(relative))
        detect_format(requested)
        try:
            real = (self._root / requested).resolve(strict=True)
            info = real.stat()
        except (OSError, RuntimeError, ValueError):
            raise SandboxError(
                f"Dosya bulunamadı veya açılamadı: '{safe_text(relative, max_length=120)}'. "
                "Kullanılabilir dosyaları listeleyip adı kontrol edin."
            ) from None
        if not real.is_relative_to(self._root):
            raise SandboxError("Bu yol veri klasörünün dışına çıkıyor, erişim reddedildi.")
        if not stat.S_ISREG(info.st_mode):
            raise SandboxError("Bu yol normal bir dosya değil.")
        detect_format(real)
        return real, info.st_size


def _grouped(number: int) -> str:
    return f"{number:,}".replace(",", ".")


def _is_walkable(directory: Path) -> bool:
    """Skip hidden directories and links; a link's target is listed at its real place."""
    try:
        attributes = getattr(directory.lstat(), "st_file_attributes", 0)
        is_link = directory.resolve() != directory
    except (OSError, RuntimeError):
        return False
    hidden = directory.name.startswith(".") or attributes & stat.FILE_ATTRIBUTE_HIDDEN
    return not hidden and not is_link


def _safe_components(relative: str) -> list[str]:
    """Split a relative path after rejecting everything that could change its meaning."""
    if not relative.strip():
        raise SandboxError("Dosya adı boş olamaz.")
    if any(unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in relative):
        raise SandboxError("Dosya yolunda kontrol karakteri veya görünmeyen karakter var.")
    normalized = relative.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized:
        raise SandboxError(
            "Mutlak yol, sürücü harfi ve ':' kullanılamaz. "
            "Dosyayı veri klasörüne göre yazın, örneğin 'klasor/dosya.csv'."
        )
    components = normalized.split("/")
    for component in components:
        _check_component(component)
    return components


def _check_component(component: str) -> None:
    if component == "..":
        raise SandboxError("Yolda '..' kullanılamaz, veri klasörünün dışına çıkılamaz.")
    if not component or component.endswith((".", " ")):
        raise SandboxError("Dosya yolunda boş, nokta veya boşlukla biten bir bölüm var.")
    if component.split(".")[0].rstrip().upper() in _DEVICE_NAMES:
        raise SandboxError("Yolda Windows'a ayrılmış bir aygıt adı var (CON, NUL, COM1 gibi).")
