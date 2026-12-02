import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_guide_images_are_few_small_and_named():
    imgs = sorted((ROOT / "control_center/static/guide/img").glob("*.png"))
    assert 10 <= len(imgs) <= 14
    for p in imgs:
        assert re.fullmatch(r"shot-[0-9]{2}-[a-z0-9-]+\.png", p.name)
        assert p.stat().st_size <= 80 * 1024
        w = int.from_bytes(p.read_bytes()[16:20], "big")   # PNG IHDR width
        assert w <= 1400
