"""The documented Gen1 scripts work when Git checks out links as plain text."""
from pathlib import Path
import runpy
import sys


def test_plain_file_entry_scripts(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[3] / "examples/gen1_multishell"
    example = tmp_path / "examples/gen1_multishell"
    example.mkdir(parents=True)
    monkeypatch.chdir(example)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    # Reproduce core.symlinks=false without requiring a Git checkout in tests.
    for entry in source.glob("*.py"):
        contents = str(entry.readlink()).encode() if entry.is_symlink() else entry.read_bytes()
        (example / entry.name).write_bytes(contents)

    runpy.run_path(str(example / "scene.py"), run_name="__main__")
    from skyseed import Scene
    scene = Scene.load(example / "output/scene/scene.scene")
    assert (len(scene.get_satellites()), len(scene.get_ground_stations())) == (520, 205)

    outputs = []
    for name in ("emu", "simu", "run", "view"):
        monkeypatch.setattr(f"examples.s4_handover.{name}.main", outputs.append)
        runpy.run_path(str(example / f"{name}.py"), run_name="__main__")
    assert outputs == [example / "output"] * 4

    calls = []
    monkeypatch.setattr("tools.internet_map.build_image", lambda: calls.append("map"))
    runpy.run_path(str(example / "map.py"), run_name="__main__")
    assert calls == ["map"]
