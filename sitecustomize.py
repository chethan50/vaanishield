"""Load the inert-until-tests database safeguard at repository Python startup."""
from services.database_test_isolation import install
install()
