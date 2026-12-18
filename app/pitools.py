"""Update the Pi and fetch diag.txt over its Wi-Fi hotspot, with Windows' built-in OpenSSH.

- A key pair of this app's own (no stored password): made on first use, installed on the Pi once
  in a console window where the user types colin's password (an ssh-copy-id equivalent).
- Update: copy the chosen files to /tmp/elrs-gs-update/, then
  `sudo cp -r /tmp/elrs-gs-update/* /boot/firmware/elrs-gs/ && sudo systemctl restart elrs-gs`.
- FakePiTools does the same against a local folder, for tests and desk runs (--fake-ssh DIR).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

USER = "colin"
DEFAULT_HOST = "192.168.4.1"
REMOTE_TMP = "/tmp/elrs-gs-update"
REMOTE_DIR = "/boot/firmware/elrs-gs"
INSTALL_CMD = f"sudo cp -r {REMOTE_TMP}/* {REMOTE_DIR}/ && sudo systemctl restart elrs-gs"
HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,62}")
PATH_RE = re.compile(r"[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-]+)*\.[A-Za-z0-9]{1,8}")   # app/tracker.py, config.ini
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def check_host(host: str) -> str:
    host = (host or DEFAULT_HOST).strip()
    if not HOST_RE.fullmatch(host):
        raise ValueError(f"bad Pi address {host!r}")
    return host


def check_rel_path(p: str) -> str:
    p = (p or "").replace("\\", "/").strip("/")
    if not PATH_RE.fullmatch(p) or len(p) > 200:
        raise ValueError(f"bad file name {p!r}")
    return p


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    sys32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / f"{name}.exe"
    if sys32.exists():
        return str(sys32)
    raise RuntimeError(f"{name} not found: turn on Windows' OpenSSH Client (Settings → Optional features)")


class PiTools:
    """emit(line) gets every output line; the caller runs these on a worker thread."""

    def __init__(self, data_dir: Path, emit, user: str = USER):
        self.dir = Path(data_dir) / "ssh"
        self.key = self.dir / "id_ed25519"
        self.known = self.dir / "known_hosts"
        self.emit, self.user = emit, user
        self.log = Path(data_dir) / "pi-update.log"

    # --- output

    def say(self, line: str) -> None:
        line = line.rstrip()
        try:
            with open(self.log, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
        except OSError:
            pass
        self.emit(line)

    def _run(self, args: list[str], timeout: float = 120) -> int:
        self.say("$ " + " ".join(a if " " not in a else f'"{a}"' for a in args[0:1] + args[1:]))
        p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        end = time.monotonic() + timeout
        assert p.stdout
        for line in p.stdout:
            self.say(line)
            if time.monotonic() > end:
                p.kill()
                self.say("(timed out)")
                break
        return p.wait()

    def _opts(self) -> list[str]:
        return ["-i", str(self.key), "-o", "BatchMode=yes", "-o", f"UserKnownHostsFile={self.known}",
                "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=8"]

    # --- key

    def key_info(self) -> dict:
        pub = self.key.with_suffix(".pub")
        return {"exists": self.key.exists() and pub.exists(), "path": str(self.key)}

    def ensure_key(self) -> None:
        if self.key.exists():
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        rc = self._run([_tool("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-C", "elrs-gs-desktop", "-f", str(self.key)])
        if rc != 0 or not self.key.exists():
            raise RuntimeError("couldn't make an SSH key")
        self.say("Made this PC's SSH key")

    def install_key(self, host: str) -> None:
        """Open a console where the user types colin's password once; the app never sees it."""
        host = check_host(host)
        self.ensure_key()
        pub = self.key.with_suffix(".pub")
        script = self.dir / "install-key.cmd"
        remote = ("mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && "
                  "chmod 600 ~/.ssh/authorized_keys && echo KEY INSTALLED")
        script.write_text(
            "@echo off\r\n"
            f"title ELRS-GS: install SSH key on {self.user}@{host}\r\n"
            f"echo Installing this PC's key on {self.user}@{host}.\r\n"
            f"echo Type the Pi password for {self.user} once (it isn't saved anywhere).\r\n"
            f'type "{pub}" | "{_tool("ssh")}" -o UserKnownHostsFile="{self.known}" '
            f'-o StrictHostKeyChecking=accept-new {self.user}@{host} "{remote}"\r\n'
            "echo.\r\npause\r\n", encoding="utf-8")
        os.startfile(str(script))  # a visible console of its own
        self.say(f"Opened a window to install the key on {self.user}@{host}: type the password there, then press Check")

    # --- remote steps (FakePiTools replaces these three)

    def ssh(self, host: str, command: str, timeout: float = 60) -> int:
        return self._run([_tool("ssh"), *self._opts(), f"{self.user}@{host}", command], timeout)

    def scp_to(self, host: str, local: list[Path], remote_dir: str) -> int:
        return self._run([_tool("scp"), *self._opts(), "-r", *map(str, local), f"{self.user}@{host}:{remote_dir}/"], 300)

    def scp_from(self, host: str, remote: str, local: Path) -> int:
        return self._run([_tool("scp"), *self._opts(), f"{self.user}@{host}:{remote}", str(local)], 60)

    # --- jobs

    def check(self, host: str) -> bool:
        host = check_host(host)
        self.ensure_key()
        ok = self.ssh(host, "echo SSH OK", 20) == 0
        self.say("Key works: no password needed" if ok else "The key isn't installed on the Pi yet (or the Pi isn't reachable): press Set up SSH key")
        return ok

    def update(self, host: str, staging: Path) -> bool:
        host = check_host(host)
        self.ensure_key()
        top = sorted(staging.iterdir()) if staging.exists() else []
        if not top:
            raise ValueError("no files chosen")
        files = [p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file()]
        self.say(f"Updating {self.user}@{host}: {', '.join(files)}")
        steps = [
            lambda: self.ssh(host, f"rm -rf {REMOTE_TMP} && mkdir -p {REMOTE_TMP}"),
            lambda: self.scp_to(host, top, REMOTE_TMP),
            lambda: self.ssh(host, INSTALL_CMD, 90),
        ]
        for step in steps:
            if step() != 0:
                self.say("Update FAILED: nothing after this step was run")
                return False
        self.say("Update done: the Pi program restarted (Bluetooth comes back in about 10 s)")
        return True

    def diag(self, host: str, local: Path) -> str:
        host = check_host(host)
        self.ensure_key()
        if self.scp_from(host, f"{REMOTE_DIR}/diag.txt", local) != 0:
            raise RuntimeError("couldn't fetch diag.txt")
        text = local.read_text(encoding="utf-8", errors="replace")
        self.say(f"Got diag.txt ({len(text)} characters), saved to {local}")
        return text[-500_000:]


class FakePiTools(PiTools):
    """Same steps against a local folder: <root>/tmp/elrs-gs-update and <root>/boot/firmware/elrs-gs."""

    def __init__(self, data_dir: Path, emit, root: Path, on_restart=None):
        super().__init__(data_dir, emit)
        self.root = Path(root)
        self.on_restart = on_restart
        self.restarts = 0

    def _local(self, remote: str) -> Path:
        return self.root / remote.lstrip("/")

    def ensure_key(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        for p in (self.key, self.key.with_suffix(".pub")):
            if not p.exists():
                p.write_text("fake key\n")

    def install_key(self, host: str) -> None:
        self.ensure_key()
        self.say(f"(fake) key installed on {self.user}@{check_host(host)}")

    def ssh(self, host: str, command: str, timeout: float = 60) -> int:
        self.say(f"$ ssh {self.user}@{host} {command}")
        tmp, dst = self._local(REMOTE_TMP), self._local(REMOTE_DIR)
        if command == "echo SSH OK":
            self.say("SSH OK")
        elif command.startswith(f"rm -rf {REMOTE_TMP}"):
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
        elif command == INSTALL_CMD:
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copytree(tmp, dst, dirs_exist_ok=True)
            self.restarts += 1
            self.say("(fake) systemctl restart elrs-gs")
            if self.on_restart:
                self.on_restart()
        else:
            self.say("(fake) unknown command")
            return 1
        return 0

    def scp_to(self, host: str, local: list[Path], remote_dir: str) -> int:
        dest = self._local(remote_dir)
        for p in local:
            self.say(f"$ scp {p.name} -> {self.user}@{host}:{remote_dir}/")
            if p.is_dir():
                shutil.copytree(p, dest / p.name, dirs_exist_ok=True)
            else:
                shutil.copy2(p, dest / p.name)
        return 0

    def scp_from(self, host: str, remote: str, local: Path) -> int:
        src = self._local(remote)
        self.say(f"$ scp {self.user}@{host}:{remote} -> {local}")
        if not src.exists():
            self.say(f"scp: {remote}: No such file or directory")
            return 1
        shutil.copy2(src, local)
        return 0
