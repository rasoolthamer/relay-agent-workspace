"""Trusted entrypoint. Guest code is passed only to CPython inside WASI."""

import hashlib
import sys
import threading
from pathlib import Path

import wasmtime as w


def main(root):
    cfg = w.Config()
    cfg.consume_fuel = True
    cfg.epoch_interruption = True
    cfg.cranelift_opt_level = "none"
    engine = w.Engine(cfg)
    blob = (root / "python.wasm").read_bytes()
    if hashlib.sha256(blob).hexdigest() != "dd076791fb6d1286a5dfe105852dfb3367e10562de68ca0a618e615625cdf636":
        raise RuntimeError("Unexpected runtime")
    module = w.Module(engine, blob)
    store = w.Store(engine)
    store.set_limits(memory_size=128 * 1024**2, instances=1)
    store.set_fuel(2_000_000_000)
    store.set_epoch_deadline(1)
    timer = threading.Timer(8, engine.increment_epoch)
    wasi = w.WasiConfig()
    wasi.preopen_dir(str(root / "lib"), "/lib", fs_mutable=False)
    wasi.env = [("PYTHONHOME", "/"), ("PYTHONDONTWRITEBYTECODE", "1")]
    code = sys.stdin.buffer.read().decode("utf8")
    wrapper = (
        "import sys\ntry:\n exec(compile("
        + repr(code)
        + ", '<guest>', 'exec'), globals())\nexcept Exception as e:\n"
        " tb=e.__traceback__\n while tb.tb_next: tb=tb.tb_next\n"
        " print('GuestError:',type(e).__name__,'line',tb.tb_lineno,str(e)[:160],file=sys.stderr,flush=True)\n sys.exit(1)"
    )
    wasi.argv = ["python", "-B", "-S", "-c", wrapper]
    out = bytearray()
    err = bytearray()

    def write(dest, data):
        dest.extend(data[: max(0, 10000 - len(dest))])
        return len(data)

    wasi.stdout_custom = lambda data: write(out, data)
    wasi.stderr_custom = lambda data: write(err, data)
    store.set_wasi(wasi)
    linker = w.Linker(engine)
    linker.define_wasi()
    rc = 0
    try:
        timer.start()
        instance = linker.instantiate(store, module)
        instance.exports(store)["_start"](store)
    except w.ExitTrap as exc:
        rc = exc.code or 1
    except w.Trap as exc:
        rc = 1
        if exc.trap_code == w.TrapCode.OUT_OF_FUEL:
            err.extend(b"GuestError: WASI instruction limit reached. Reduce imports and loop work.")
        else:
            err.extend(b"Guest trapped")
    finally:
        timer.cancel()
        store.close()
    sys.stdout.buffer.write(out)
    sys.stderr.buffer.write(err)
    return rc


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
