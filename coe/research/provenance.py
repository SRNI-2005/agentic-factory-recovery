"""Environment metadata captured alongside measurements."""
import platform
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version


def measurement_environment(*packages: str) -> dict:
    versions = {}
    for package in packages:
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = None
    return {"host": platform.node(), "python": platform.python_version(), "packages": versions,
            "timestamp_utc": datetime.now(timezone.utc).isoformat()}
