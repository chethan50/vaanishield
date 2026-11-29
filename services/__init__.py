"""Application services; activate database protection only during test execution."""
from services.database_test_isolation import install as _install_database_test_guard
_install_database_test_guard()
