"""Pytest fallback bootstrap, including execution outside the project venv."""
from services.database_test_isolation import install
install()
