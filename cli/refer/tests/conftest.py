from datetime import datetime,timezone
import pytest
@pytest.fixture
def now():return datetime(2026,11,16,4,tzinfo=timezone.utc)
