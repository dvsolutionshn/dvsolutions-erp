"""Synthetic test runner: no outbound sockets, no deployment-database access."""
import socket
from unittest.mock import patch

from django.test.runner import DiscoverRunner


class NoNetworkRunner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        self._native_network_guards = [
            patch.object(socket.socket, "connect", side_effect=AssertionError("Network disabled in synthetic tests")),
            patch.object(socket, "create_connection", side_effect=AssertionError("Network disabled in synthetic tests")),
        ]
        for guard in self._native_network_guards:
            guard.start()

    def teardown_test_environment(self, **kwargs):
        for guard in reversed(self._native_network_guards):
            guard.stop()
        super().teardown_test_environment(**kwargs)
