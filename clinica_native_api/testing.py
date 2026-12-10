"""Synthetic test runner: no outbound sockets, no deployment-database access."""
import socket
from contextlib import ExitStack
from unittest.mock import patch

from django.test.runner import DiscoverRunner


class NoNetworkRunner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        self._native_network_stack = ExitStack()
        guards = [
            patch.object(socket.socket, "connect", side_effect=AssertionError("Network disabled in synthetic tests")),
            patch.object(socket, "create_connection", side_effect=AssertionError("Network disabled in synthetic tests")),
        ]
        # Context-managed patches are NOT registered in patch._active_patches.
        # A legacy test's patch.stopall() must never remove the runner's guard.
        for guard in guards:
            self._native_network_stack.enter_context(guard)

    def teardown_test_environment(self, **kwargs):
        self._native_network_stack.close()
        super().teardown_test_environment(**kwargs)
