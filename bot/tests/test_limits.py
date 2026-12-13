import tempfile
import threading
import unittest
from pathlib import Path

from bot import limits
from bot.messenger import FileRef
from bot.whisper import IdleModel


class BoundedCacheTests(unittest.TestCase):
    def test_evicts_least_recently_used(self):
        c = limits.BoundedCache(2)
        c["a"], c["b"] = 1, 2
        c.get("a")
        c["c"] = 3
        self.assertEqual(set(c), {"a", "c"})
        self.assertEqual(len(c), 2)


class Ctx:
    def __init__(self):
        self.said = []
        self.say = self.said.append


class GateTests(unittest.TestCase):
    def test_second_caller_waits_and_hears_once(self):
        started, release = threading.Event(), threading.Event()

        class Slow:
            def run(self, prompt, ctx, model=None):
                started.set()
                release.wait(5)
                return prompt

        agent = limits.GatedAgent(Slow(), 1)
        first, second = Ctx(), Ctx()
        out = []
        t1 = threading.Thread(target=lambda: out.append(agent.run("one", first)))
        t1.start()
        started.wait(5)
        t2 = threading.Thread(target=lambda: out.append(agent.run("two", second)))
        t2.start()
        for _ in range(100):
            if second.said:
                break
            threading.Event().wait(0.02)
        self.assertEqual(second.said, [limits.WAIT_NOTICE])
        release.set()
        t1.join(5)
        t2.join(5)
        self.assertEqual(sorted(out), ["one", "two"])
        self.assertEqual(first.said, [])
        self.assertEqual(second.said, [limits.WAIT_NOTICE])   # once, not again

    def test_no_notice_when_free_and_error_releases(self):
        class Boom:
            def run(self, prompt, ctx, model=None):
                raise RuntimeError("x")

        agent = limits.GatedAgent(Boom(), 1)
        ctx = Ctx()
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                agent.run("p", ctx)
        self.assertEqual(ctx.said, [])

    def test_other_attributes_pass_through(self):
        class A:
            marker = 7

            def run(self, prompt, ctx, model=None):
                return None

        self.assertEqual(limits.GatedAgent(A(), 2).marker, 7)


class FileLimitTests(unittest.TestCase):
    def test_kinds_and_caps(self):
        self.assertEqual(limits.kind_of(FileRef(name="a.PNG")), "image")
        self.assertEqual(limits.kind_of(FileRef(mimetype="audio/mpeg")), "audio")
        self.assertEqual(limits.kind_of(FileRef(name="x.vtt")), "text")
        self.assertEqual(limits.kind_of(FileRef(name="x.pdf")), "document")
        self.assertEqual(limits.kind_of(FileRef(name="x.bin")), "other")

    def test_check_size_rejects_big_declared_file(self):
        limits.check_size(FileRef(name="a.png", size=1000), "image")
        with self.assertRaises(ValueError):
            limits.check_size(FileRef(name="a.png", size=limits.KIND_LIMITS["image"] + 1), "image")

    def test_stream_to_file_stops_at_limit(self):
        import io

        class Resp(io.BytesIO):
            headers = {"Content-Type": "audio/mpeg"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "a"
            ctype = limits.stream_to_file(lambda: Resp(b"x" * 100), dest, 100, chunk=10)
            self.assertEqual(ctype, "audio/mpeg")
            self.assertEqual(dest.stat().st_size, 100)
            with self.assertRaises(ValueError):
                limits.stream_to_file(lambda: Resp(b"x" * 101), dest, 100, chunk=10)
            self.assertFalse(dest.exists())


class IdleModelTests(unittest.TestCase):
    def test_loads_once_and_drops_after_idle(self):
        now = [0.0]
        loads = []
        m = IdleModel(lambda: loads.append(1) or object(), idle=600, clock=lambda: now[0], timer=False)
        a = m.use(lambda model: model)
        b = m.use(lambda model: model)
        self.assertIs(a, b)
        self.assertEqual(len(loads), 1)
        now[0] = 599
        m.sweep()
        self.assertTrue(m.loaded)
        now[0] = 601
        m.sweep()
        self.assertFalse(m.loaded)
        m.use(lambda model: model)
        self.assertEqual(len(loads), 2)

    def test_busy_model_is_not_dropped(self):
        now = [0.0]
        m = IdleModel(object, idle=10, clock=lambda: now[0], timer=False)

        def work(model):
            now[0] = 100
            m.sweep()          # a sweep during use must keep the model
            return m.loaded
        self.assertTrue(m.use(work))


if __name__ == "__main__":
    unittest.main()
