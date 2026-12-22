"""Trusted entrypoint published inside the dedicated sandbox image."""
import json
import os
import re
import resource
import signal
import stat
import subprocess
import sys
from pathlib import Path

WORK = Path("/work")
ARTIFACTS = WORK / "artifacts"


def read_outputs():
    files = []
    try:
        directory = os.open(ARTIFACTS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return files
    try:
        for name in sorted(os.listdir(directory))[:100]:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name):
                continue
            try:
                descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(descriptor, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 12000:
                        continue
                    data = stream.read(12001)
                    if len(data) <= 12000:
                        files.append({"title": name, "text": data.decode("utf-8")})
            except (OSError, UnicodeDecodeError):
                continue
            if len(files) == 3:
                break
    finally:
        os.close(directory)
    return files


def log(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    with os.fdopen(descriptor, "rb") as stream:
        if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            return stream.read(12000).decode("utf-8", errors="replace")
    return ""


def main():
    payload = sys.stdin.buffer.readline(32769)
    if len(payload) > 32768:
        raise ValueError("job too large")
    job = json.loads(payload)
    language = job["language"]
    if language not in {"python", "shell"}:
        raise ValueError("unsupported job language")
    ARTIFACTS.mkdir(mode=0o700)
    source = WORK / "request"
    source.write_text(job["code"], encoding="utf-8")
    resource.setrlimit(resource.RLIMIT_FSIZE, (1_048_576, 1_048_576))
    command = [sys.executable, "-I", str(source)] if language == "python" else ["/bin/sh", str(source)]
    stdout, stderr = WORK / "stdout", WORK / "stderr"
    with stdout.open("xb") as out, stderr.open("xb") as err:
        process = subprocess.Popen(command, cwd=WORK, stdin=subprocess.DEVNULL, start_new_session=True,
                                   stdout=out, stderr=err, close_fds=True,
                                   env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/work", "TMPDIR": "/work"})
        try:
            status = process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            status = 124
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    print(json.dumps({"exit_code": status, "stdout": log(stdout), "stderr": log(stderr),
                      "files": read_outputs() if status == 0 else []},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()

