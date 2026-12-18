"""Системные выборки с привязкой к монотонным часам."""

import shutil
import subprocess
from threading import Event, Thread
from time import perf_counter

import psutil


class Monitor:
    def __init__(self):
        self.done = Event()
        self.samples = []
        self.thread = Thread(target=self.poll, daemon=True)

    def poll(self):
        gpu = shutil.which("nvidia-smi")
        psutil.cpu_percent()
        while not self.done.is_set():
            row = {"at": perf_counter(), "ram_mib": round(psutil.virtual_memory().used / 2**20, 1)}
            if gpu:
                try:
                    output = subprocess.check_output(
                        [
                            gpu,
                            "--query-gpu=memory.used,utilization.gpu,power.draw,temperature.gpu",
                            "--format=csv,noheader,nounits",
                        ],
                        timeout=3,
                        text=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    row.update(
                        zip(
                            ("vram_mib", "gpu_pct", "watts", "temp_c"),
                            map(float, output.splitlines()[0].split(",")),
                        )
                    )
                except (ValueError, subprocess.SubprocessError, OSError):
                    gpu = None
            row["cpu_pct"] = psutil.cpu_percent()
            self.samples.append(row)
            self.done.wait(0.28)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.done.set()
        self.thread.join()
