"""CPU gate and FIFO tests never invoke Vivado or launch a toolchain."""

import threading
import time
from unittest.mock import patch
from studio.jobqueue import VivadoSlot, sample, _MAGIC
from studio.project import Project
from studio.runner import Tools, Result
from studio.simulate import Run
from tests.base import TempCase


class Admission(TempCase):
    def setUp(self):
        super().setUp()
        self.events = []
        self.cancel = threading.Event()
        self.slot = lambda event=None: VivadoSlot(
            event or self.cancel, self.events.append, self.events.append, self.root
        )

    def test_live_sample_only(self):
        usage = sample(self.cancel, 0.3)
        self.assertTrue(0 <= usage <= 100)

    def test_fifo_and_cancel(self):
        order = []
        errors = []
        cancelled = threading.Event()

        def another(n, event):
            try:
                with self.slot(event):
                    order.append(n)
            except InterruptedError:
                order.append(-n)
            except BaseException as exc:
                errors.append(exc)

        jobs = []
        with self.slot():
            for i in (1, 2, 3):
                t = threading.Thread(target=another, args=(i, cancelled if i == 2 else self.cancel))
                jobs.append(t)
                t.start()
                start = time.monotonic()
                while len(list(self.root.glob("*.vsq"))) < i + 1 and time.monotonic() - start < 10:
                    time.sleep(0.01)
            cancelled.set()
            jobs[1].join(4)
            self.assertEqual(order, [-2], errors)
        for t in jobs:
            t.join(6)
        self.assertFalse(errors)
        self.assertEqual(order, [-2, 1, 3])
        self.assertFalse(list(self.root.glob("*.vsq")))

    def test_stale_tickets_and_busy(self):
        orphan = self.root / ("0" * 16 + "-" + "a" * 32 + ".vsq")
        orphan.write_bytes(_MAGIC)
        with (
            patch("studio.jobqueue.sample", side_effect=[100.0, 81.3, 70.0, 69.9]),
            patch("studio.jobqueue._pause"),
        ):
            with self.slot() as slot:
                slot.wait_cpu()
                self.assertEqual(slot.samples, [69.9])
                self.assertFalse(orphan.exists())
        self.assertFalse(list(self.root.glob("*.vsq")))
        self.assertTrue(any("100.0%" in s for s in self.events))

    def test_stop_while_busy(self):
        def busy(_):
            self.cancel.set()
            return 88.1

        with patch("studio.jobqueue.sample", side_effect=busy), self.assertRaises(InterruptedError):
            with self.slot() as slot:
                slot.wait_cpu()
        self.assertFalse(list(self.root.glob("*.vsq")))

    def test_unavailable_does_not_start(self):
        with patch("studio.jobqueue.sample", side_effect=OSError("counter")), patch("studio.jobqueue._pause"):
            with self.slot() as slot, self.assertRaisesRegex(ValueError, "未启动"):
                slot.wait_cpu()

    def test_stages_are_gated_before_each_process(self):
        self.write("tb_load.sv", "module tb_load;\nendmodule\n")
        p = Project.open(self.root)
        p.options.backend = "XSim"
        t = Tools(xvlog="mock", xsim="mock", xelab="mock")
        r = Run(p, "tb_load", tools=t)
        admission = iter([90, 50, 75, 30, 60])
        usage = []

        def capacity(event):
            value = next(admission)
            usage.append(value)
            return value

        observed = []
        with (
            patch("studio.jobqueue.app_home", return_value=self.root),
            patch("studio.jobqueue.sample", side_effect=capacity),
            patch("studio.jobqueue._pause"),
            patch.object(r, "_execute", side_effect=lambda a: observed.append(usage[-1]) or 0),
        ):
            result = r.start()
        self.assertEqual(result.status, "complete", result.marker)
        self.assertEqual(observed, [50, 30, 60])
        self.assertEqual(result.cpu_samples, [50, 30, 60])
        restored = Result.restore(result.folder)
        self.assertEqual(restored.cpu_samples, result.cpu_samples)
        self.assertEqual(restored.queue_wait, result.queue_wait)
        self.assertFalse(list((self.root / "vivado-queue").glob("*.vsq")))
