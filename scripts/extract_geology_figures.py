"""Извлечь рисунки вариантов 1–25 из локального PDF задания."""

import argparse
import subprocess
import tempfile
from pathlib import Path

from PIL import Image


def extract(pdf: Path, output: Path, pdftoppm: str = "pdftoppm") -> None:
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        for page in range(20, 33):
            target = Path(directory) / "page"
            subprocess.run(
                [pdftoppm, "-f", str(page), "-l", str(page), "-scale-to", "2400",
                 "-png", "-singlefile", str(pdf), str(target)],
                check=True, stdout=subprocess.DEVNULL,
            )
            image = Image.open(target.with_suffix(".png")).convert("RGB")
            if image.height > image.width:
                image = image.rotate(-90, expand=True)
            width, height = image.size
            if page == 20:
                crops = ((1, (0.095, 0.10, 0.495, 0.90)),)
            else:
                even = 2 * (page - 20)
                crops = (
                    (even + 1, (0.095, 0.10, 0.495, 0.90)),
                    (even, (0.505, 0.10, 0.905, 0.90)),
                )
            for number, (x0, y0, x1, y1) in crops:
                figure = image.crop((round(width*x0), round(height*y0), round(width*x1), round(height*y1)))
                figure.save(output / f"{number}.png", optimize=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pdftoppm", default="pdftoppm")
    args = parser.parse_args()
    extract(args.pdf, args.output, args.pdftoppm)
