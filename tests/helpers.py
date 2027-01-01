"""The test helpers of Home Assistant, whichever package provides them.

Home Assistant publishes them itself since 2026.12. Before, they came from a
community package, which the tests with the oldest version still use.
"""

try:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )
    from pytest_homeassistant.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant.test_util.aiohttp import (
        AiohttpClientMocker,
        AiohttpClientMockResponse,
    )
    from pytest_homeassistant.typing import ClientSessionGenerator
except ImportError:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )
    from pytest_homeassistant_custom_component.components.diagnostics import (
        get_diagnostics_for_config_entry,
    )
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMocker,
        AiohttpClientMockResponse,
    )
    from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

__all__ = [
    "AiohttpClientMockResponse",
    "AiohttpClientMocker",
    "ClientSessionGenerator",
    "MockConfigEntry",
    "async_fire_time_changed",
    "get_diagnostics_for_config_entry",
]
