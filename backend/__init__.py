"""API package and direct unittest import safeguard."""
from services.database_test_isolation import install as _install_database_test_guard
_install_database_test_guard()
