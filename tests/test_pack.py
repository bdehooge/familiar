"""Persona pack format + CLI: python -m pytest tests"""
import json, os, zipfile

import pytest
from PIL import Image

from familiar import pack
from familiar.persona import MOODS, Persona


@pytest.fixture(autouse=True)
def user_personas(tmp_path, monkeypatch):
    d = tmp_path / "home" / "personas"
    monkeypatch.setenv("FAMILIAR_PERSONAS_DIR", str(d))
    return d


def make_pack(root, n=3, size=(8, 10), meta=None, moods=None):
    root.mkdir(parents=True, exist_ok=True)
    cfg = {"name": "Tester", "id": "tester", "version": "1.0.0", "author": "me", "license": "CC-BY-4.0"}
    cfg.update(meta or {})
    (root / "persona.json").write_text(json.dumps(cfg), encoding="utf-8")
    (root / "frames").mkdir(exist_ok=True)
    for m in (moods or MOODS):
        for i in range(n):
            Image.new("RGBA", size, (i * 20, 0, 0, 255)).save(root / "frames" / ("%s_%d.png" % (m, i)))
    return root


def zip_dir(src, out, extra=()):
    with zipfile.ZipFile(out, "w") as z:
        for dp, _, fs in os.walk(src):
            for f in fs:
                p = os.path.join(dp, f)
                z.write(p, os.path.relpath(p, src).replace(os.sep, "/"))
        for name, data in extra:
            z.writestr(name, data)
    return str(out)


def errors(path):
    return pack.validate(str(path))[0]


def test_valid_dir_and_zip(tmp_path):
    d = make_pack(tmp_path / "p")
    assert errors(d) == []
    assert errors(zip_dir(d, tmp_path / "p.zip")) == []


def test_missing_mood_and_gap(tmp_path):
    d = make_pack(tmp_path / "p", moods=[m for m in MOODS if m != "sad"])
    assert any("'sad'" in e for e in errors(d))
    d = make_pack(tmp_path / "q")
    os.remove(d / "frames" / "idle_1.png")
    assert any("'idle'" in e and "gaps" in e for e in errors(d))


def test_frame_count_limits(tmp_path):
    assert any("1 frames" in e for e in errors(make_pack(tmp_path / "p", n=1)))
    assert any("33 frames" in e for e in errors(make_pack(tmp_path / "q", n=33, size=(2, 2))))


def test_inconsistent_sizes_within_a_mood_only(tmp_path):
    d = make_pack(tmp_path / "p")
    Image.new("RGBA", (9, 10)).save(d / "frames" / "idle_2.png")
    assert any("idle" in e and "consistent" in e for e in errors(d))
    d2 = make_pack(tmp_path / "q")
    for i in range(3):   # a whole mood at another size is fine
        Image.new("RGBA", (12, 12)).save(d2 / "frames" / ("gpu_%d.png" % i))
    assert errors(d2) == []


def test_bad_png_and_oversize_dimensions(tmp_path):
    d = make_pack(tmp_path / "p")
    (d / "frames" / "idle_0.png").write_bytes(b"not a png")
    assert any("idle_0.png" in e for e in errors(d))
    d = make_pack(tmp_path / "q", size=(pack.MAX_DIM + 1, 1))
    assert any("max" in e for e in errors(d))


@pytest.mark.parametrize("meta,frag", [
    ({"name": ""}, "'name'"), ({"id": "Bad Id"}, "'id'"), ({"homepage": "javascript:alert(1)"}, "homepage"),
    ({"scale": -1}, "scale"), ({"working_phrases": {"think": "x"}}, "working_phrases"), ({"version": 2}, "'version'"),
    ({"frame_sec": {"idle": 0}}, "frame_sec"), ({"boops": [1]}, "boops"),
])
def test_schema_errors(tmp_path, meta, frag):
    assert any(frag in e for e in errors(make_pack(tmp_path / "p", meta=meta)))


def test_metadata_is_optional(tmp_path):
    d = make_pack(tmp_path / "p")
    (d / "persona.json").write_text(json.dumps({"name": "Old"}))
    errs, warns, _ = pack.validate(str(d))
    assert errs == [] and any("'id'" in w for w in warns)


@pytest.mark.parametrize("evil", ["../evil.png", "frames/../../evil.png", "/abs.png", "C:/x.png", "..\\evil.png", "frames/./a.png"])
def test_zip_slip_rejected(tmp_path, evil):
    d = make_pack(tmp_path / "p")
    z = zip_dir(d, tmp_path / "p.zip", extra=[(evil, b"x")])
    errs = errors(z)
    assert errs and "unsafe path" in errs[0]
    with pytest.raises(pack.PackError):
        pack.install(z)
    assert not os.path.exists(tmp_path / "evil.png")


def test_zip_symlink_rejected(tmp_path):
    d = make_pack(tmp_path / "p")
    z = zip_dir(d, tmp_path / "p.zip")
    with zipfile.ZipFile(z, "a") as zf:
        info = zipfile.ZipInfo("link.png")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")
    assert "symlink" in errors(z)[0]


def test_size_limits(tmp_path, monkeypatch):
    d = make_pack(tmp_path / "p")
    monkeypatch.setattr(pack, "MAX_FILE_BYTES", 40)
    assert any("larger" in e for e in errors(d))
    monkeypatch.setattr(pack, "MAX_FILE_BYTES", 10**7)
    monkeypatch.setattr(pack, "MAX_TOTAL_BYTES", 500)
    assert any("pack is larger" in e for e in errors(d))
    monkeypatch.setattr(pack, "MAX_TOTAL_BYTES", 10**8)
    monkeypatch.setattr(pack, "MAX_ENTRIES", 5)
    assert "too many" in errors(zip_dir(d, tmp_path / "p.zip"))[0]


def test_not_a_pack(tmp_path):
    (tmp_path / "x.zip").write_bytes(b"garbage")
    assert errors(tmp_path / "x.zip")
    assert errors(tmp_path / "nope")
    (tmp_path / "e").mkdir()
    assert "persona.json is missing" in errors(tmp_path / "e")[0]


def test_install_list_remove_roundtrip(tmp_path, user_personas, capsys):
    z = zip_dir(make_pack(tmp_path / "p"), tmp_path / "t.zip", extra=[("notes.txt", b"ignored"), ("LICENSE.txt", b"CC")])
    assert pack.main(["install", z]) == 0
    dest = user_personas / "tester"
    assert (dest / "persona.json").is_file() and (dest / "LICENSE.txt").is_file()
    assert not (dest / "notes.txt").exists()                 # only allow-listed files are extracted
    assert Persona(str(dest)).name == "Tester" and len(Persona(str(dest)).frames("idle")) == 3
    assert not [n for n in os.listdir(user_personas) if n.startswith(".install-")]
    assert pack.main(["install", z]) == 1                    # refuses to overwrite
    assert pack.main(["install", z, "--force"]) == 0
    assert ("tester", str(dest), "installed") in pack.list_personas()
    pack.main(["list"])
    assert "tester" in capsys.readouterr().out
    assert pack.main(["remove", "tester"]) == 0 and not dest.exists()
    assert pack.main(["remove", "tester"]) == 1


def test_install_invalid_leaves_nothing(tmp_path, user_personas):
    d = make_pack(tmp_path / "p", moods=["idle"])
    assert pack.main(["install", str(d)]) == 1
    assert not user_personas.exists() or os.listdir(user_personas) == []


def test_install_derives_id_from_name(tmp_path, user_personas):
    d = make_pack(tmp_path / "p")
    cfg = json.loads((d / "persona.json").read_text())
    del cfg["id"]
    cfg["name"] = "Mr. Fox!"
    (d / "persona.json").write_text(json.dumps(cfg))
    assert pack.install(str(d))[0] == "mr-fox"


def test_remove_rejects_traversal_and_bundled():
    for bad in ("..", "../x", "orion", "a/b"):
        assert pack.main(["remove", bad]) == 1
    assert os.path.isdir(os.path.join(pack.BUNDLED_DIR, "orion"))


def test_activate_writes_config(tmp_path, user_personas):
    d = make_pack(tmp_path / "p")
    assert pack.main(["install", str(d), "--activate"]) == 0
    cfg = json.loads((user_personas.parent / "config.json").read_text())
    assert cfg["persona"] == str(user_personas / "tester")


def test_export_roundtrip(tmp_path):
    d = make_pack(tmp_path / "p")
    (d / "reference.jpg").write_bytes(b"not part of a pack")
    Image.new("P", (4, 4)).save(d / "preview.gif")
    pack.install(str(d))
    out = tmp_path / "out.familiar.zip"
    assert pack.main(["export", "tester", "-o", str(out)]) == 0
    names = zipfile.ZipFile(out).namelist()
    assert "persona.json" in names and "preview.gif" in names and "reference.jpg" not in names
    assert errors(out) == []
    assert pack.main(["export", "ghost", "-o", str(tmp_path / "g.zip")]) == 1


def test_find_persona_by_name_and_path(tmp_path, user_personas):
    d = make_pack(tmp_path / "p")
    pack.install(str(d))
    assert pack.find_persona("tester") == str(user_personas / "tester")
    assert pack.find_persona(str(d)) == str(d)
    assert pack.find_persona("orion").endswith("orion")
    assert pack.find_persona("nope") is None
    assert pack.find_persona("../x") is None


def test_export_creates_missing_parent_dir(tmp_path):
    d = make_pack(tmp_path / "p")
    pack.install(str(d))
    out = tmp_path / "no" / "such" / "dir" / "out.familiar.zip"
    assert pack.main(["export", "tester", "-o", str(out)]) == 0
    assert out.is_file() and errors(out) == []