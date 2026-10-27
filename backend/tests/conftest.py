import asyncio
import os
import sys
import tempfile
from pathlib import Path
import pytest

backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

# Configure an isolated test database to prevent polluting live parishad.db
test_db_file = Path(tempfile.gettempdir()) / f"parishad_test_{os.getpid()}.db"
if test_db_file.exists():
    try:
        test_db_file.unlink()
    except Exception:
        pass

os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{test_db_file.as_posix()}"
os.environ["DEBUG"] = "true"
os.environ["ENVIRONMENT"] = "testing"

from app.config import get_settings
get_settings.cache_clear()

from app.database.connection import init_db, engine


@pytest.fixture(scope="session", autouse=True)
def setup_test_db():
    """Ensure database tables and columns are initialized in the isolated test DB."""
    asyncio.run(init_db())
    yield
    # Cleanup test database file after test session
    try:
        asyncio.run(engine.dispose())
        if test_db_file.exists():
            test_db_file.unlink()
    except Exception:
        pass
