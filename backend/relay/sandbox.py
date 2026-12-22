"""Broker client and fail-closed gVisor runner for disposable offline jobs."""

import hmac
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool


class SandboxError(Exception):
    pass


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: Literal["python", "shell"]
    code: str = Field(min_length=1, max_length=8000)


WASI_CODE_LIMIT = 24000


class WasiJob(Job):
    code: str = Field(min_length=1, max_length=WASI_CODE_LIMIT)


class Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    text: str = Field(max_length=12000)


class JobResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exit_code: int = Field(ge=-128, le=255)
    stdout: str = Field(max_length=12000)
    stderr: str = Field(max_length=12000)
    files: list[Artifact] = Field(max_length=3)


def wasi_enabled():
    root = os.getenv("RELAY_WASI_ROOT")
    return bool(root and (Path(root) / "python.wasm").is_file() and (Path(root) / "lib").is_dir())


def wasi_run(arguments):
    job = WasiJob.model_validate(arguments)
    if job.language != "python":
        raise SandboxError("WASI accepts Python only")
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).with_name("wasi_guest.py")),
                os.environ["RELAY_WASI_ROOT"],
            ],
            input=job.code.encode(),
            capture_output=True,
            timeout=45,
            env={k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ},
        )
    except (OSError, subprocess.TimeoutExpired):
        raise SandboxError("Isolated Python unavailable or timeout") from None
    err = result.stderr.decode("utf8", "replace")
    if result.returncode:
        detail = err[-260:] if "GuestError:" in err else "guest trap, resource limit or runtime failure"
        raise SandboxError("Isolated Python failed: " + detail)
    return JobResult(
        exit_code=0, stdout=result.stdout.decode("utf8", "replace"), stderr=err, files=[]
    ).model_dump()


def sandbox_enabled():
    return wasi_enabled() or bool(os.getenv("RELAY_SANDBOX_URL") and os.getenv("RELAY_SANDBOX_TOKEN"))


def local_wasi():
    return not os.getenv("RELAY_SANDBOX_URL") and not os.getenv("RELAY_SANDBOX_TOKEN") and wasi_enabled()


def execute_sandbox(arguments):
    endpoint = os.getenv("RELAY_SANDBOX_URL", "")
    token = os.getenv("RELAY_SANDBOX_TOKEN", "")
    if local_wasi():
        return wasi_run(arguments)
    parts = urlsplit(endpoint)
    if (
        not token
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or (
            parts.scheme != "https"
            and not (parts.scheme == "http" and parts.hostname in {"127.0.0.1", "::1"})
        )
    ):
        raise SandboxError("Sandbox broker requires HTTPS or a literal loopback HTTP address")
    data = bytearray()
    try:
        with httpx.Client(timeout=32, follow_redirects=False, trust_env=False) as client:
            with client.stream(
                "POST",
                endpoint.rstrip("/") + "/execute",
                headers={"Authorization": "Bearer " + token},
                json=arguments,
            ) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 100000:
                        raise SandboxError("Sandbox response exceeded the size limit")
        result = JobResult.model_validate_json(data)
    except (httpx.HTTPError, ValidationError):
        raise SandboxError("Sandbox job failed or the broker is unavailable") from None
    if result.exit_code != 0:
        raise SandboxError(f"Sandbox process exited with status {result.exit_code}; no artifacts published")
    return result.model_dump()


def container_command(docker, name, image):
    return [
        docker,
        "create",
        "--rm",
        "--name",
        name,
        "--label",
        "relay.sandbox=job",
        "--pull=never",
        "--runtime=runsc",
        "--network=none",
        "--ipc=none",
        "--cgroupns=private",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--user=65532:65532",
        "--cpus=0.5",
        "--memory=128m",
        "--memory-swap=128m",
        "--pids-limit=24",
        "--ulimit=nofile=64:64",
        "--ulimit=core=0:0",
        "--tmpfs=/work:rw,noexec,nosuid,nodev,size=32m,mode=0700,uid=65532,gid=65532",
        "--workdir=/work",
        "--log-driver=none",
        "--entrypoint=/usr/local/bin/python",
        "-i",
        image,
        "-I",
        "/opt/relay/job.py",
    ]


class SandboxRunner:
    def __init__(self, docker, image):
        if not Path(docker).is_absolute() or not Path(docker).is_file():
            raise SandboxError("Configure an absolute Docker executable")
        if not re.fullmatch(r"(?:[a-zA-Z0-9][a-zA-Z0-9/_.:-]*@)?sha256:[a-f0-9]{64}", image):
            raise SandboxError("Configure a digest-pinned sandbox image")
        self.docker = docker
        self.image = image
        self.env = {
            key: os.environ[key]
            for key in ("SystemRoot", "WINDIR", "PATH", "XDG_RUNTIME_DIR", "HOME")
            if key in os.environ
        }
        if os.getenv("RELAY_SANDBOX_DOCKER_HOST"):
            self.env["DOCKER_HOST"] = os.environ["RELAY_SANDBOX_DOCKER_HOST"]

    def verify_capabilities(self):
        try:
            reply = subprocess.run(
                [self.docker, "info", "--format", "{{json .}}"],
                env=self.env,
                timeout=5,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            info = json.loads(reply.stdout)
            supported = (
                info["OSType"] == "linux"
                and "runsc" in info["Runtimes"]
                and all(
                    info.get(key) is True for key in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit")
                )
            )
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            supported = False
        if not supported:
            raise SandboxError("Runner must provide Linux gVisor with CPU, memory, swap, and PID enforcement")

    def run(self, job):
        self.verify_capabilities()
        name = "relay-sandbox-" + uuid4().hex
        process = None
        output = bytearray()
        oversized = threading.Event()
        try:
            subprocess.run(
                container_command(self.docker, name, self.image),
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=True,
            )
            process = subprocess.Popen(
                [self.docker, "start", "-ai", name],
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )

            def send():
                try:
                    with process.stdin:
                        process.stdin.write(job.model_dump_json().encode("utf-8") + b"\n")
                except OSError:
                    pass

            def receive():
                with process.stdout:
                    while chunk := process.stdout.read1(8192):
                        if len(output) + len(chunk) > 100000:
                            oversized.set()
                            process.kill()
                            return
                        output.extend(chunk)

            writer = threading.Thread(target=send, daemon=True)
            reader = threading.Thread(target=receive, daemon=True)
            writer.start()
            reader.start()
            state = process.wait(timeout=15)
            reader.join(timeout=1)
            if reader.is_alive() or oversized.is_set() or state:
                raise SandboxError("Sandbox output exceeded its bounds or execution failed")
            return JobResult.model_validate_json(output)
        except (OSError, subprocess.SubprocessError, ValidationError):
            raise SandboxError("Sandbox runner failed, timed out, or rejected the result") from None
        finally:
            if process and process.poll() is None:
                try:
                    process.kill()
                    process.wait(timeout=2)
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                subprocess.run(
                    [self.docker, "rm", "-f", name],
                    env=self.env,
                    timeout=5,
                    check=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.SubprocessError):
                pass


def create_broker(runner=None, token=None):
    runner = runner or SandboxRunner(os.environ["RELAY_SANDBOX_DOCKER"], os.environ["RELAY_SANDBOX_IMAGE"])
    token = token or os.environ["RELAY_SANDBOX_TOKEN"]
    if len(token) < 32:
        raise RuntimeError("Sandbox broker token must contain at least 32 characters")
    slots = threading.BoundedSemaphore(2)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/execute")
    async def execute(request: Request):
        if not hmac.compare_digest(
            request.headers.get("Authorization", "").encode(), ("Bearer " + token).encode()
        ):
            raise HTTPException(401, "Sandbox authentication failed")
        payload = bytearray()
        async for chunk in request.stream():
            payload.extend(chunk)
            if len(payload) > 32768:
                raise HTTPException(413, "Sandbox request exceeds the input limit")
        try:
            job = Job.model_validate_json(payload)
        except ValidationError:
            raise HTTPException(422, "Invalid sandbox request") from None
        if not slots.acquire(blocking=False):
            raise HTTPException(429, "Sandbox capacity reached")
        try:
            return await run_in_threadpool(runner.run, job)
        except SandboxError:
            raise HTTPException(502, "Sandbox runner did not complete the job") from None
        finally:
            slots.release()

    return app
