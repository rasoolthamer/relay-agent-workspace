"""Windows offline project runner. Only the child reads generated source."""

import ctypes as c
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path

PACKAGES = "py.py opentelemetry importlib_metadata zipp annotated_doc psutil fastapi starlette anyio pydantic pydantic_core annotated_types typing_extensions.py typing_inspection idna pytest _pytest pluggy iniconfig packaging pygments colorama httpx httpcore certifi h11 sniffio uvicorn click websockets".split()


class Cap(c.Structure):
    _fields_ = [("sid", c.c_void_p), ("caps", c.c_void_p), ("count", w.DWORD), ("reserved", w.DWORD)]


class Info(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class Startup(c.Structure):
    _fields_ = [("size", w.DWORD), ("pad", c.c_byte * 100), ("attrs", c.c_void_p)]


def ok(flag):
    if not flag:
        raise c.WinError(c.get_last_error())


@contextmanager
def isolated():
    import win32security

    if c.sizeof(c.c_void_p) != 8:
        raise RuntimeError("Requires x64 Windows")
    user = c.WinDLL("userenv")
    name = "Relay" + uuid.uuid4().hex
    sid = c.c_void_p()
    hr = user.CreateAppContainerProfile(name, name, name, None, 0, c.byref(sid))
    if hr:
        raise OSError("Profile failed " + hex(hr & 0xFFFFFFFF))
    try:
        with tempfile.TemporaryDirectory(prefix="relay-box-") as tmp:
            root = Path(tmp)
            lib = root / "deps"
            lib.mkdir()
            for package in PACKAGES:
                src = Path(sys.prefix) / "Lib" / "site-packages" / package
                if src.is_dir():
                    shutil.copytree(src, lib / package, ignore=shutil.ignore_patterns("__pycache__"))
                elif src.is_file():
                    shutil.copyfile(src, lib / package)
            sidstr = win32security.ConvertSidToStringSid(
                win32security.SID(c.string_at(sid, c.windll.advapi32.GetLengthSid(sid)))
            )
            subprocess.run(
                ["icacls", tmp, "/grant", "*" + sidstr + ":(OI)(CI)M"], check=True, capture_output=True
            )
            yield root, Cap(sid, None, 0, 0)
    finally:
        c.windll.advapi32.FreeSid(sid)
        user.DeleteAppContainerProfile(name)


def launch(root, cap, script, timeout):
    import win32event
    import win32job
    import win32process

    kernel = c.WinDLL("kernel32", use_last_error=True)
    job = win32job.CreateJobObject(None, uuid.uuid4().hex)
    cls = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, cls)
    limits["BasicLimitInformation"].update(
        LimitFlags=0x2000 | 0x200 | 8 | 4, ActiveProcessLimit=12, PerJobUserTimeLimit=600000000
    )
    limits["JobMemoryLimit"] = 768 * 1024**2
    win32job.SetInformationJobObject(job, cls, limits)
    n = c.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 1, 0, c.byref(n))
    attrs = c.create_string_buffer(n.value)
    ok(kernel.InitializeProcThreadAttributeList(attrs, 1, 0, c.byref(n)))
    proc = Info()
    try:
        ok(kernel.UpdateProcThreadAttribute(attrs, 0, 0x20009, c.byref(cap), c.sizeof(cap), None, None))
        startup = Startup()
        startup.size = c.sizeof(startup)
        startup.attrs = c.addressof(attrs)
        exe = str(Path(sys.base_prefix) / "python.exe")
        argv = c.create_unicode_buffer(subprocess.list2cmdline([exe, "-I", "-S", "-c", script]))
        env = c.create_unicode_buffer(
            "LOCALAPPDATA="
            + os.environ["LOCALAPPDATA"]
            + "\0USERPROFILE="
            + os.environ["USERPROFILE"]
            + "\0SystemRoot="
            + os.environ["SystemRoot"]
            + "\0TEMP="
            + str(root)
            + "\0TMP="
            + str(root)
            + "\0"
        )
        ok(
            kernel.CreateProcessW(
                exe, argv, None, None, False, 0x08080404, env, str(root), c.byref(startup), c.byref(proc)
            )
        )
        win32job.AssignProcessToJobObject(job, proc.process)
        ok(kernel.ResumeThread(w.HANDLE(proc.thread)) != -1)
        if win32event.WaitForSingleObject(proc.process, timeout * 1000) != 0:
            return 124
        return win32process.GetExitCodeProcess(proc.process)
    finally:
        if proc.process:
            kernel.TerminateProcess(w.HANDLE(proc.process), 1)
            kernel.CloseHandle(w.HANDLE(proc.thread))
            kernel.CloseHandle(w.HANDLE(proc.process))
        job.Close()
        kernel.DeleteProcThreadAttributeList(attrs)


def run(files, entry, timeout=90):
    import re

    with isolated() as (base, cap):
        root = base / "project"
        root.mkdir()
        for name, body in files.items():
            if not re.fullmatch(
                r"[A-Za-z0-9_-]{1,64}\.(py|md|html|txt|json|css|js)", name
            ) or os.path.isreserved(name):
                raise ValueError("Invalid project path")
            (root / name).write_text(body, encoding="utf8")
        (base / "pytest.ini").write_text("[pytest]")
        (root / "pytest.ini").write_text("[pytest]\n")
        script = (
            """import sys,os,traceback,runpy
sys.stdout=sys.stderr=open('output.log','w',encoding='utf8',buffering=1)
sys.path[:0]=[os.getcwd(),os.path.abspath('../deps')]
sys.stdin=open(os.devnull)
_mkdir=os.mkdir
os.mkdir=lambda path,mode=511,**kw:_mkdir(path,511,**kw) if mode==448 else _mkdir(path,mode,**kw)
os.environ['PYTHONPATH']=os.pathsep.join(sys.path[:2])
try:
 """
            + (
                "import pytest;sys.exit(pytest.main(['-q','-s','-p','no:faulthandler','--tb=short','--ignore=deps','-p','no:cacheprovider','--basetemp=./tmp','--rootdir=.', '-c','pytest.ini', '.']))"
                if entry == "pytest"
                else "runpy.run_path(" + repr(entry) + ",run_name='__main__')"
            )
            + """
except Exception:
 traceback.print_exc()
 sys.exit(1)
"""
        )
        status = launch(root, cap, script, timeout)
        log = root / "output.log"
        if not log.exists() or log.is_symlink() or log.is_junction() or log.stat().st_nlink != 1:
            return status or 1, "No safe output"
        with log.open("rb") as f:
            f.seek(max(0, log.stat().st_size - 8000))
            return status, f.read(8000).decode("utf8", "replace")
