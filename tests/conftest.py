import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

AllAtOnce = Callable[[int, Callable[[], Any]], tuple[list[Any], float]]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    del config
    if os.environ.get("TEST_DATABASE_URL"):
        return
    skip = pytest.mark.skip(reason="TEST_DATABASE_URL is not set")
    for item in items:
        if "db" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def all_at_once() -> AllAtOnce:
    """Run work in several threads that start together. Returns what they got and how long it took."""

    def run(count: int, work: Callable[[], Any]) -> tuple[list[Any], float]:
        gate = threading.Barrier(count)

        def one() -> Any:
            gate.wait(5)
            return work()

        began = time.monotonic()
        with ThreadPoolExecutor(count) as pool:
            results = [future.result() for future in [pool.submit(one) for _ in range(count)]]
        return results, time.monotonic() - began

    return run
