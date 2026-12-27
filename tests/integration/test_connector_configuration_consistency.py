"""Integration tests for connector configuration consistency.

Pins the configuration facts a connector's runtime behavior depends on: the
Last.fm pacing ceiling and the retry settings.
"""

from src.config import settings
from src.config.settings import APIConfig


class TestConnectorConfigurationConsistency:
    """Connector configuration that drives runtime behavior."""

    def test_lastfm_default_pacing_stays_under_the_tos_ceiling(self):
        """Last.fm's API terms cap a client at 5 requests per second per IP."""
        rate_limit = APIConfig().lastfm.rate_limit

        assert rate_limit is not None
        assert 0 < rate_limit <= 5.0

    def test_lastfm_retries_back_off_between_attempts(self):
        """A zero base delay would retry Last.fm back-to-back with no backoff."""
        assert APIConfig().lastfm.retry_base_delay > 0

    def test_all_connectors_support_common_config_keys(self):
        """Verify all connectors expose the same basic configuration fields."""
        configs = [
            settings.api.spotify,
            settings.api.lastfm,
            settings.api.discogs,
        ]

        common_fields = [
            "batch_size",
            "concurrency",
            "retry_count",
        ]

        for config in configs:
            for field in common_fields:
                value = getattr(config, field)
                assert value is not None
                assert isinstance(value, (int, float))
                assert value > 0
