import pytest

from relay.sandbox import SandboxError, execute_sandbox, wasi_enabled
from relay.tools import ToolError
from relay.worker import Worker


def test_catalog_mismatch_blocks_save():
    cp = {
        "evidence": [{"id": "S1", "tool": "models.search", "passage": "4.00B tensors, license:mit ctx=8192"}]
    }
    with pytest.raises(ToolError, match="Fix S1"):
        Worker.check_catalog(cp, '{"models":[{"src":"S1","params_B":9,"license":"mit","ctx":8192}]}')
    assert "checked_sources" not in cp
    Worker.check_catalog(cp, '{"models":[{"src":"S1","params_B":4,"license":"mit","ctx":8192}]}')
    assert cp["checked_sources"] == ["S1"]


@pytest.mark.skipif(not wasi_enabled(), reason="WASI runtime not installed")
def test_wasi_isolation(monkeypatch):
    monkeypatch.delenv("RELAY_SANDBOX_URL", raising=False)
    monkeypatch.delenv("RELAY_SANDBOX_TOKEN", raising=False)
    monkeypatch.setenv("PRIVATE_HOST_TEST", "hidden")

    def run(code):
        return execute_sandbox({"language": "python", "code": code})

    code = """import os
assert 'PRIVATE_HOST_TEST' not in os.environ
for path,mode in [('../.env','r'),('/lib/blocked','w'),('C:/Windows/win.ini','r')]:
    try: open(path,mode)
    except OSError: pass
    else: raise AssertionError(path)
try:
    import socket
    socket.socket()
except (ImportError,OSError,AttributeError): pass
else: raise AssertionError('socket')
print('isolated')"""
    assert run(code)["stdout"].strip() == "isolated"
    with pytest.raises(SandboxError, match="AssertionError"):
        run("assert 1==2")
    with pytest.raises(SandboxError):
        run("while True: pass")
    with pytest.raises(SandboxError):
        run("bytearray(256*1024*1024)")
    with pytest.raises(SandboxError):
        execute_sandbox({"language": "shell", "code": "echo no"})
