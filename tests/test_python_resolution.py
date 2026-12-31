"""Python interpreter resolution: a PATH shim (mise, pyenv, asdf) may put a python3 without the system GI bindings
first; pulse-live, install-live and `omarchy-pulse doctor` must pick one that can `import gi` and say which
python3 a failed dependency check saw."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import stat
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PULSE_LIVE = ROOT / "extras/pulse-live"


def load_pulse(home: Path):
    os.environ["HOME"] = str(home)
    os.environ["XDG_CONFIG_HOME"] = str(home / ".config")
    os.environ["XDG_STATE_HOME"] = str(home / ".local/state")
    path = ROOT / "extras/pulse/omarchy-pulse"
    loader = importlib.machinery.SourceFileLoader("pulse_pyres", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def write_exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


class PulseLivePythonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: os.system(f"rm -rf {self.tmp}"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        share = self.home / ".local/share/omarchy-pulse"
        share.mkdir(parents=True)
        self.out = self.tmp / "out.txt"
        self.engine = write_exe(share / "omarchy-pulse",
                                "import sys, os\nopen(os.environ['OUT_FILE'], 'w').write(sys.executable)\n")
        (self.home / ".config/omarchy-pulse").mkdir(parents=True)
        (self.home / ".config/omarchy-pulse/live.conf").write_text("ALWAYS=1\n")
        self.runtime = self.tmp / "run"
        self.runtime.mkdir()
        (self.runtime / "wayland-1").write_text("")
        (self.runtime / "hypr/sig").mkdir(parents=True)

    def shim(self, name: str, ok: bool) -> Path:
        d = self.tmp / name
        d.mkdir()
        if ok:
            body = 'if [ "$1" = "-c" ]; then exit 0; fi\n: > "$SHIM_MARKER"\nexec /usr/bin/python3 "$@"\n'
        else:
            body = 'if [ "$1" = "-c" ]; then exit 1; fi\n: > "$SHIM_MARKER"\nexit 0\n'
        write_exe(d / "python3", "#!/bin/bash\n" + body)
        return d

    def run_live(self, shim_dir: Path):
        marker = self.tmp / "shim-used"
        env = dict(os.environ)
        env.update(HOME=str(self.home), XDG_RUNTIME_DIR=str(self.runtime), WAYLAND_DISPLAY="wayland-1",
                   HYPRLAND_INSTANCE_SIGNATURE="sig", PATH=str(shim_dir) + ":" + os.environ["PATH"],
                   OUT_FILE=str(self.out), SHIM_MARKER=str(marker))
        env.pop("OMARCHY_PULSE_PYTHON", None)
        import subprocess
        r = subprocess.run(["bash", str(PULSE_LIVE), "--run"], env=env, capture_output=True, text=True, timeout=30)
        return r, marker

    def test_skips_python3_shim_without_gi(self):
        if not (os.path.exists("/usr/bin/python3") and os.access("/usr/bin/python3", os.X_OK)):
            self.skipTest("no /usr/bin/python3 on this box")
        r, marker = self.run_live(self.shim("shim_bad", ok=False))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.out.read_text().strip(), "/usr/bin/python3")
        self.assertFalse(marker.exists(), "pulse-live ran the engine with the shadowing python3")

    def test_uses_python3_shim_that_can_import_gi(self):
        r, marker = self.run_live(self.shim("shim_ok", ok=True))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.out.read_text().strip())
        self.assertTrue(marker.exists(), "pulse-live ignored a python3 that can import gi")


class EnginePythonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: os.system(f"rm -rf {self.tmp}"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.old = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "OMARCHY_PULSE_PYTHON")}
        self.addCleanup(self.restore)
        self.pulse = load_pulse(self.home)

    def restore(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def fake(self, name: str, ok: bool) -> str:
        return str(write_exe(self.tmp / name, "#!/bin/bash\n" + ('exit 0\n' if ok else 'exit 1\n')))

    def test_python_with_gi_skips_interpreter_without_gi(self):
        bad, good = self.fake("bad_py", False), self.fake("good_py", True)
        self.assertEqual(self.pulse.python_with_gi([bad, good]), good)
        self.assertEqual(self.pulse.python_with_gi([good, bad]), good)

    def test_python_with_gi_falls_back_to_system_python(self):
        bad = self.fake("bad_py", False)
        py = self.pulse.python_with_gi([bad])
        self.assertIn(py, ("/usr/bin/python3", "/usr/local/bin/python3", self.pulse.shutil.which("python3")))

    def test_env_override_is_first_candidate(self):
        exe = self.fake("override_py", True)
        os.environ["OMARCHY_PULSE_PYTHON"] = exe
        self.assertEqual(self.pulse.python_candidates()[0], exe)

    def test_doctor_names_interpreter_on_miss(self):
        import shutil
        if shutil.which("python3") is None:
            self.skipTest("no python3")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.pulse.main(["omarchy-pulse", "doctor"])
        text = out.getvalue()
        if "MISS" in text:
            self.assertIn("python3 ->", text)
            self.assertRegex(text, r"python: .+\(.+\)")


if __name__ == "__main__":
    unittest.main()
