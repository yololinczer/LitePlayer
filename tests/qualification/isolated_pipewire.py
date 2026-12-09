#!/usr/bin/env python3
"""Owned, non-RT, hardware-free PipeWire fixture; never targets user services."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid


COMMON = """
context.properties = { support.dbus = false mem.allow-mlock = false loop.rt-prio = 0 }
context.spa-libs = {
    audio.convert.* = audioconvert/libspa-audioconvert
    audio.adapt = audioconvert/libspa-audioconvert
    support.* = support/libspa-support
}
context.modules = [
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-metadata }
]
stream.properties = {
    adapter.auto-port-config = { mode = dsp monitor = false position = preserve }
}
"""


class Server:
    """Use env only in child processes. identity() returns PID/cookie/start ticks.

    Private runtime is retained until close(); config/logs always stay in outdir.
    stop()/kill() signal only the Popen-owned unreaped child, never a discovered PID.
    """

    def __init__(self, outdir):
        self.outdir = Path(outdir).resolve()
        self.outdir.mkdir(parents=True, exist_ok=True)
        self.runtime = Path(tempfile.mkdtemp(prefix="rcg01-pw-"))
        os.chmod(self.runtime, 0o700)
        self.configdir = self.runtime / "config"
        self.configdir.mkdir(mode=0o700)
        self.socket_name = "b1-owned"
        self.correlation_id = "b1-isolated-" + uuid.uuid4().hex
        self.proc = None
        self.log = None
        self.generation = 0
        self.env = os.environ.copy()
        for key in (
            "PIPEWIRE_CONFIG_PREFIX",
            "PIPEWIRE_CONFIG_NAME",
            "PIPEWIRE_CONFIG_DIR",
            "PIPEWIRE_PROPS",
        ):
            self.env.pop(key, None)
        self.env.update(
            {
                "PIPEWIRE_RUNTIME_DIR": str(self.runtime),
                "XDG_RUNTIME_DIR": str(self.runtime),
                "PIPEWIRE_REMOTE": self.socket_name,
                "PIPEWIRE_CONFIG_DIR": str(self.configdir),
                "PIPEWIRE_CONFIG_NAME": "client.conf",
                "XDG_CONFIG_HOME": str(self.runtime / "xdg-config"),
                "XDG_CONFIG_DIRS": str(self.runtime / "xdg-system-config"),
            }
        )
        server_common = COMMON.replace(
            "context.properties = { support.dbus = false mem.allow-mlock = false loop.rt-prio = 0 }",
            "",
        ).replace(
            "    { name = libpipewire-module-metadata }",
            """
    { name = libpipewire-module-metadata }
    { name = libpipewire-module-spa-node-factory }
    { name = libpipewire-module-link-factory }
    { name = libpipewire-module-access }
""",
        )
        server_config = (
            server_common
            + """
context.properties = {
    support.dbus = false mem.allow-mlock = false loop.rt-prio = 0
    core.daemon = true core.name = b1-owned
    default.clock.rate = 48000 default.clock.quantum = 256
    default.clock.min-quantum = 32 default.clock.max-quantum = 1024
}
context.objects = [
    { factory = metadata args = {
        metadata.name = default
        metadata.values = [
            { key = default.audio.sink value = { name = b1-null-sink } }
            { key = default.configured.audio.sink value = { name = b1-null-sink } }
        ]
    } }
    { factory = spa-node-factory args = {
        factory.name = support.node.driver node.name = B1-Dummy-Driver
        node.group = pipewire.dummy priority.driver = 20000
    } }
    { factory = adapter args = {
        factory.name = support.null-audio-sink node.name = b1-null-sink
        node.description = "B1 owned null sink" media.class = Audio/Sink
        audio.rate = 48000 audio.channels = 2 audio.position = [ FL FR ]
        node.virtual = true node.pause-on-idle = false
        adapter.auto-port-config = { mode = dsp monitor = false position = preserve }
    } }
]
"""
        )
        for name, content in (("isolated.conf", server_config), ("client.conf", COMMON)):
            (self.configdir / name).write_text(content)
            (self.outdir / name).write_text(content)
        (self.outdir / "environment.json").write_text(
            json.dumps(
                {
                    k: self.env[k]
                    for k in (
                        "PIPEWIRE_RUNTIME_DIR",
                        "XDG_RUNTIME_DIR",
                        "PIPEWIRE_REMOTE",
                        "PIPEWIRE_CONFIG_DIR",
                        "PIPEWIRE_CONFIG_NAME",
                        "XDG_CONFIG_HOME",
                        "XDG_CONFIG_DIRS",
                    )
                },
                indent=2,
            )
        )

    def _record(self, kind, **data):
        with open(self.outdir / "lifecycle.jsonl", "a") as f:
            f.write(
                json.dumps(
                    {
                        "kind": kind,
                        "correlation_id": self.correlation_id,
                        "monotonic_timestamp_ns": time.monotonic_ns(),
                        "wall_timestamp_ns": time.time_ns(),
                        "generation": self.generation,
                        **data,
                    }
                )
                + "\n"
            )

    def start(self):
        if self.proc is not None and self.proc.poll() is None:
            return self
        self.generation += 1
        self.log = open(self.outdir / f"server-{self.generation:03d}.txt", "ab")
        daemon_env = {**self.env, "PIPEWIRE_CONFIG_NAME": "isolated.conf"}
        self.proc = subprocess.Popen(
            ["pipewire", "-c", str(self.configdir / "isolated.conf")],
            env=daemon_env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        self._record("spawn", pid=self.proc.pid)
        deadline = time.monotonic() + 8
        last_error = None
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                graph = self.graph()
                identity = self._identity_from_graph(graph)
                sinks = [
                    o
                    for o in graph
                    if o.get("info", {}).get("props", {}).get("node.name") == "b1-null-sink"
                ]
                if identity["cookie"] is not None and sinks:
                    sinkid = sinks[0]["id"]
                    ports = [
                        o
                        for o in graph
                        if o.get("type") == "PipeWire:Interface:Port"
                        and str(o.get("info", {}).get("props", {}).get("node.id")) == str(sinkid)
                    ]
                    channels = {
                        o.get("info", {}).get("props", {}).get("audio.channel") for o in ports
                    }
                    if {"FL", "FR"} <= channels:
                        (self.outdir / f"graph-{self.generation:03d}-ready.json").write_text(
                            json.dumps(graph, indent=2)
                        )
                        self._record(
                            "ready", identity=identity, sink_id=sinkid, channels=sorted(channels)
                        )
                        return self
            except (RuntimeError, subprocess.SubprocessError, ValueError) as e:
                last_error = str(e)
            time.sleep(0.05)
        self.stop()
        raise RuntimeError(
            "Owned PipeWire failed readiness (PID/cookie/stereo sink ports): " + str(last_error)
        )

    def graph(self):
        result = subprocess.run(
            ["pw-dump", "--remote", self.socket_name],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode:
            raise RuntimeError(result.stderr)
        return json.loads(result.stdout)

    def _identity_from_graph(self, graph):
        core = next((o for o in graph if o.get("type") == "PipeWire:Interface:Core"), {})
        pid = self.proc.pid if self.proc is not None else None
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            start_ticks = int(stat[stat.rfind(")") + 2 :].split()[19])
        except (OSError, ValueError, IndexError):
            start_ticks = None
        return {
            "pid": pid,
            "cookie": core.get("info", {}).get("cookie"),
            "start_ticks": start_ticks,
            "generation": self.generation,
        }

    def identity(self):
        return self._identity_from_graph(self.graph())

    def _terminate(self, force):
        if self.proc is None:
            return
        pid = self.proc.pid
        if self.proc.poll() is None:
            self.proc.kill() if force else self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        self._record(
            "owned_kill" if force else "owned_stop", pid=pid, returncode=self.proc.returncode
        )
        if self.log:
            self.log.close()
            self.log = None

    def stop(self):
        self._terminate(False)

    def kill(self):
        self._terminate(True)

    def restart(self):
        self.stop()
        return self.start()

    def close(self):
        self.stop()
        shutil.rmtree(self.runtime)

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
