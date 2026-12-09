"""Stress Mihomo's Windows control pipe without downloading external data."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import patch

import engine


class BoundRoute(Exception):
    """The real route was verified and is about to be used."""


class NoDownload:
    def __init__(self, *args, **kwargs):
        pass

    def set_tunnel(self, *args, **kwargs):
        pass

    def request(self, *args, **kwargs):
        raise BoundRoute

    def close(self):
        pass


def main():
    profile = engine.connect_clash()
    names = [node.name for node in profile.nodes][:8]
    stop = Event()
    barrier = Barrier(len(names))
    with engine.test_core(profile, stop, names, len(names)) as core:
        def verify(index):
            barrier.wait(timeout=5)
            errors = []
            for attempt in range(35):
                name = names[(index + attempt) % len(names)]
                try:
                    core.measure(name, stop)
                except BoundRoute:
                    continue
                except (OSError, engine.SpeedTestError) as err:
                    errors.append((type(err).__name__, getattr(err, 'errno', None)))
            return errors

        with patch.object(engine.http.client, 'HTTPSConnection', NoDownload):
            with ThreadPoolExecutor(len(names)) as pool:
                errors = [error for group in pool.map(verify, range(len(names))) for error in group]
    assert not errors, f'{len(errors)} of {35 * len(names)} bindings failed, first failures: {errors[:4]}'
    print(f'{35 * len(names)} listener bindings confirmed')


if __name__ == '__main__':
    main()
