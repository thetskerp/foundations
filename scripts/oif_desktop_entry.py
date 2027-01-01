"""Точка входа для PyInstaller и автономной проверки собранного приложения."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke_test() -> list[str]:
    """Exercise the installed app without opening a window or user catalog."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from docx import Document
    from openpyxl import load_workbook

    from oif.domain import FoundationInput, FoundationKind, GeologyLayer, Project
    from oif.project_io import input_fingerprint
    from oif.reports.catalog_export import export_catalog_pdf
    from oif.reports.excel import export_excel
    from oif.reports.word import export_word
    from oif.reports.pz_word import export_pz_word
    from oif.shallow import ShallowFoundationCalculator, ShallowOptions
    from oif.ui.main_window import MainWindow
    from oif.units import Quantity

    checks = ["imports"]
    app = QApplication.instance() or QApplication([])
    with TemporaryDirectory(prefix="oif-desktop-smoke-") as directory:
        root = Path(directory)
        previous_data_dir = os.environ.get("OIF_DATA_DIR")
        os.environ["OIF_DATA_DIR"] = directory
        window = None
        try:
            window = MainWindow(root / "catalog.sqlite")
            app.processEvents()
            if window.isVisible() or not window._screens:
                raise RuntimeError("The smoke-test interface did not initialize invisibly")
            checks.append("qt")
            catalog = window.catalog
            if not all(catalog.get(kind, key) for kind, key in (
                ("soil", "29"), ("scheme", "18"), ("load", "18:even:3:1"),
            )):
                raise RuntimeError("The bundled catalog could not be seeded")
            checks.append("catalog")
            for resource in ("data/schemes/1.png", "data/geology/1.png"):
                if QImage.fromData(files("oif").joinpath(resource).read_bytes()).isNull():
                    raise RuntimeError(f"Qt could not load bundled image: {resource}")
            checks.append("resources")

            project = Project(
                "Проверка сборки", scheme_number=18, scheme_variant="even", selected_soils=[29],
                foundations=[FoundationInput(3, FoundationKind.PAD, Quantity.of(3, "m"),
                                             Quantity.of(3, "m"), Quantity.of(2, "m"))],
                layers=[GeologyLayer("smoke-layer", 29, Decimal(0), Decimal(20))],
            )
            options = ShallowOptions(
                combination=1, rigid_scheme=False, length_height_ratio=None,
                sand_moisture=None, loose_sand=False, strength_from_tests=True,
                moment_at_base=Quantity.of(63, "tf*m"), moment_basis="Проверка сборки",
                foundation_unit_weight=Quantity.of(24, "kN/m3"),
                gamma_below_base=Quantity.of(20, "kN/m3"),
                groundwater_absent=True, submerged_gamma_by_soil={},
            )
            project.calculation_snapshot = ShallowFoundationCalculator(catalog).calculate(
                project, 3, options,
            ).as_snapshot()
            project.calculation_snapshot["input_hash"] = input_fingerprint(project)
            word_path, excel_path, pdf_path = root / "report.docx", root / "report.xlsx", root / "catalog.pdf"
            export_word(project, word_path)
            pz_path = root / "pz.docx"
            export_pz_word(project, pz_path, shallow_snapshots=[project.calculation_snapshot],
                           pile_snapshots=[], foundation_numbers=[3])
            if not any("3 Фундаменты мелкого заложения" in p.text for p in Document(pz_path).paragraphs):
                raise RuntimeError("The unified PZ report could not be read back")
            export_excel(project, excel_path)
            export_catalog_pdf(catalog, pdf_path, keys={"29"})
            if project.name not in "\n".join(paragraph.text for paragraph in Document(word_path).paragraphs):
                raise RuntimeError("The Word report could not be read back")
            book = load_workbook(excel_path, read_only=True, data_only=True)
            try:
                if not book.sheetnames or book.properties.creator != "OIF Foundations":
                    raise RuntimeError("The Excel report could not be read back")
            finally:
                book.close()
            if not pdf_path.read_bytes().startswith(b"%PDF-"):
                raise RuntimeError("The catalog PDF was not created")
            checks.append("reports")
        finally:
            if window is not None:
                window.close()
                app.processEvents()
            if previous_data_dir is None:
                os.environ.pop("OIF_DATA_DIR", None)
            else:
                os.environ["OIF_DATA_DIR"] = previous_data_dir
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke-test", action="store_true", help="check Qt, catalog and report exports, then exit")
    parser.add_argument("--smoke-result", type=Path, help="write smoke-test status as JSON")
    args = parser.parse_args(argv)
    if args.smoke_result is not None and not args.smoke_test:
        parser.error("--smoke-result requires --smoke-test")
    if not args.smoke_test:
        from oif.ui.main_window import main as launch_desktop
        launch_desktop()
        return 0

    result = {"status": "error", "frozen": bool(getattr(sys, "frozen", False))}
    try:
        result["checks"] = smoke_test()
        result["status"] = "ok"
    except Exception:
        # A windowed Windows executable has no usable stdout/stderr. Always
        # return errors through the JSON result instead of a GUI error dialog.
        result["error"] = traceback.format_exc()
    if args.smoke_result is not None:
        args.smoke_result.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if sys.stdout is not None:
        print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
