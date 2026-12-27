"""Render the terminal mascot at desktop resolution. Optional build tool requires Pillow."""
from pathlib import Path
import sys

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from jinja_ghost import raster

if __name__ == "__main__":
    out = HERE / "media"
    out.mkdir(exist_ok=True)
    for name, devil in (("ghost", False), ("devil", True)):
        avatar = Image.new("RGBA", (320, 320))
        avatar.putdata([(*c, 255) if c else (0, 0, 0, 0)
                        for row in raster(320, 320, 3, devil) for c in row])
        avatar.save(out / f"{name}.png", optimize=True)
        if not devil:
            tile = Image.new("RGBA", avatar.size)
            ImageDraw.Draw(tile).rounded_rectangle((0, 0, 319, 319), 77, (63, 47, 150))
            tile.alpha_composite(avatar)
            tile.save(out / "jinja.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
