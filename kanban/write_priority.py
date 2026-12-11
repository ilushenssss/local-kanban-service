import contextlib
import logging
import os
import threading
import time
import uuid


ROLE_PRIORITY = {'employee': 0, 'manager': 1, 'admin': 2}
LEASE_SECONDS = 60
POLL_SECONDS = 0.1


class WritePriority:
    def __init__(self, folder, role):
        self.folder = folder
        self.role = role
        self.local = threading.local()
        self.on_wait = None

    @contextlib.contextmanager
    def operation(self):
        if hasattr(self.local, 'priority'):
            yield
            return
        priority = ROLE_PRIORITY[self.role()]
        with self.lease(priority):
            self.local.priority = priority
            try:
                self.wait()
                yield
            finally:
                del self.local.priority

    def run(self, fn):
        with self.operation():
            return fn()

    @contextlib.contextmanager
    def lease(self, priority):
        if not priority:
            yield
            return
        self.folder.mkdir(exist_ok=True)
        path = self.folder / f'{priority}-{uuid.uuid4().hex}'
        path.touch(exist_ok=False)
        finished = threading.Event()

        def renew():
            while not finished.wait(LEASE_SECONDS / 4):
                try:
                    os.utime(path, None)
                except OSError:
                    logging.exception('Could not renew TeamSync write priority')

        heartbeat = threading.Thread(target=renew, daemon=True)
        try:
            heartbeat.start()
            yield
        finally:
            finished.set()
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logging.exception('Could not release TeamSync write priority')

    def higher_pending(self):
        priority = self.local.priority
        if priority == ROLE_PRIORITY['admin']:
            return False
        cutoff = time.time() - LEASE_SECONDS
        try:
            for path in self.folder.iterdir():
                prefix = path.name.partition('-')[0]
                if prefix not in ('1', '2') or int(prefix) <= priority:
                    continue
                try:
                    renewed_at = path.stat().st_mtime
                    if renewed_at >= cutoff:
                        return True
                    if renewed_at < cutoff - 24 * 60 * 60:
                        path.unlink(missing_ok=True)
                except FileNotFoundError:
                    continue
        except FileNotFoundError:
            return False
        return False

    def wait(self):
        if not self.higher_pending():
            return False
        notify = self.on_wait
        if notify is not None:
            notify(True)
        try:
            while self.higher_pending():
                time.sleep(POLL_SECONDS)
        finally:
            if notify is not None:
                notify(False)
        return True
