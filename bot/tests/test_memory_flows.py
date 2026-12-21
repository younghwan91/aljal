import tempfile
import threading
import unittest
from pathlib import Path

from bot import limits
from bot.actions import Actions
from bot.agent import PendingQuestions
from bot.config import Settings, load_app_config
from bot.main import Secretary, build
from bot.messenger import FileRef
from bot.people import People
from bot.slack_adapter import SlackMessenger
from bot.store import RecordStore, State
from bot.tests import fakes
from bot.tests.test_main import BOT, FakeAgent


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.root = fakes.make_repo()
        config = lambda: load_app_config(self.root)
        self.store, self.people = RecordStore(self.root), People(self.root)
        self.settings = Settings("xoxb-test", "xapp-test", self.root, download_concurrency=1)
        self.live = self.peak = 0
        self.lock = threading.Lock()
        self.payload = b"x" * 10

        def fetch(url):
            with self.lock:
                self.live += 1
                self.peak = max(self.peak, self.live)
            threading.Event().wait(0.05)
            with self.lock:
                self.live -= 1
            return self.payload
        self.messenger = SlackMessenger(fakes.FakeSlack(), BOT, fetch=fetch)
        q = PendingQuestions()
        self.sec = Secretary(self.settings, self.store, self.people, self.messenger,
                             FakeAgent(self.store, self.people, config, q),
                             Actions(self.store, self.people, self.messenger, State(self.root / ".aljal/state.db"), config),
                             q, config)

    def test_downloads_are_bounded(self):
        f = FileRef(name="a.png", url="https://files.example/a")
        threads = [threading.Thread(target=self.sec.fetch, args=(f,)) for _ in range(4)]
        [t.start() for t in threads]
        [t.join(5) for t in threads]
        self.assertEqual(self.peak, 1)

    def test_size_cap_per_kind(self):
        with self.assertRaises(ValueError):
            self.sec.fetch(FileRef(name="a.png", url="u", size=limits.KIND_LIMITS["image"] + 1))
        self.payload = b"x" * (limits.KIND_LIMITS["text"] + 1)
        with self.assertRaises(ValueError):
            self.sec.fetch(FileRef(name="a.txt", url="u"), "text")

    def test_fetch_to_writes_file_through_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "a.mp3"
            self.sec.fetch_to(FileRef(name="a.mp3", url="u"), dest, "audio")
            self.assertEqual(dest.read_bytes(), self.payload)

    def test_build_gates_the_agent(self):
        bot = build(Settings("xoxb-test", "xapp-test", self.root, agent_concurrency=2), self.messenger)
        self.assertIsInstance(bot.agent, limits.GatedAgent)


if __name__ == "__main__":
    unittest.main()
